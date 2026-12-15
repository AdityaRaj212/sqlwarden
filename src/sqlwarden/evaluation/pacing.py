"""Client-side pacing for model comparison runs (ADR 0025). Evaluation only: `sqlwarden
ask` never uses it, and the router's own fallback is unchanged.

A free tier's limits are known in advance (requests and tokens a minute, requests a
day), so a run waits instead of being refused. In a chain of one, a refusal would fail
the question, the runner would answer it again from the start, and the day's quota
would be spent twice.

- **Minute limits.** Before each call, wait until the last 60 seconds' requests and
  estimated tokens leave room. A call's tokens are estimated as its prompt's characters
  over `chars_per_token` (by default agent.CHARS_PER_TOKEN) plus the model's
  `max_output_tokens`, because a provider
  such as Groq reserves the output limit against the minute when the call starts.
- **Daily cap.** Requests are counted per quota group (one OpenRouter account shares one
  count; each Gemini model has its own), per day in the provider's time zone, in a file
  that survives a stopped run. When the day's requests are used, the run stops
  (`DailyBudgetReached`) and resumes the next day. A question starts only when its
  reserve of requests is left, so a question is rarely cut off half-way.
- **Out of credit.** A paid model's 402 stops the run (`CreditExhausted`) instead of
  failing the question, which the runner would record as a wrong answer.
- **A 429 that gets through** is waited out (the provider's `retry-after`, or the next
  wait of `rate_limit_waits_s`) and retried. When the waits are used up, the run stops.
  A question cut off by a stop is not recorded, and is answered again on resume.

Every call is logged with the time it waited and the time the call itself took, so the
latency reported excludes pacing. Each question's start is logged too, so a question
answered again after a stop is counted once, from its last start.
"""

import fcntl
import json
import math
import os
import time
from collections import deque
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from sqlwarden.agent import CHARS_PER_TOKEN
from sqlwarden.config import ModelConfig
from sqlwarden.evaluation.runner import RunStopped
from sqlwarden.providers.base import (
    Completion,
    Provider,
    ProviderError,
    ProviderOutOfCredit,
    ProviderRateLimited,
)
from sqlwarden.providers.base import ProviderUnavailable as _Unavailable

WINDOW_S = 60.0


class DailyBudgetReached(RunStopped):
    """The quota group's requests for today are used: run again tomorrow to resume."""


class RateLimitedTooOften(RunStopped):
    """The provider kept refusing after every wait: a limit the pacing doesn't know."""


class CreditExhausted(RunStopped):
    """A paid model's credit or spending limit is used up: add credit, then resume."""


@dataclass(frozen=True)
class Pacing:
    requests_per_minute: int | None = None
    tokens_per_minute: int | None = None
    requests_per_day: int | None = None
    quota_group: str = ""  # models that share one daily count; default: the model's own
    day_timezone: str = "UTC"  # when the provider's day starts
    question_reserve: int = 4  # requests that must be left before a question starts
    # For the token estimate. agent.CHARS_PER_TOKEN is the cautious default; a provider
    # whose tokenizer is known to count fewer tokens can be paced closer to its limit.
    chars_per_token: float = CHARS_PER_TOKEN
    rate_limit_waits_s: tuple[float, ...] = (60.0, 120.0, 240.0)


class QuotaLedger:
    """Requests per quota group and day, kept in a JSON file shared by every run.

    Several runs (one per model) update the file at once, so each update holds an
    exclusive lock on a lock file for its whole read-change-write, and writes through a
    temporary file of its own process before an atomic rename.
    """

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = path.with_name(path.name + ".lock")

    def used(self, group: str, day: str) -> int:
        with self._locked():
            return self._used(self._read(), group, day)

    def add(self, group: str, day: str) -> None:
        with self._locked():
            data = self._read()
            data[group] = {"day": day, "requests": self._used(data, group, day) + 1}
            temporary = self._path.with_name(f"{self._path.name}.{os.getpid()}.tmp")
            temporary.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
            os.replace(temporary, self._path)

    @contextmanager
    def _locked(self) -> Iterator[None]:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock.open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

    @staticmethod
    def _used(data: dict[str, dict[str, Any]], group: str, day: str) -> int:
        entry = data.get(group)
        return int(entry["requests"]) if entry and entry["day"] == day else 0

    def _read(self) -> dict[str, dict[str, Any]]:
        if not self._path.exists():
            return {}
        data: dict[str, dict[str, Any]] = json.loads(self._path.read_text())
        return data


class PacedProvider:
    def __init__(
        self,
        inner: Provider,
        model: ModelConfig,
        pacing: Pacing,
        ledger: QuotaLedger,
        log_path: Path,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        today: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._inner = inner
        self._model = model
        self._pacing = pacing
        self._ledger = ledger
        self._log_path = log_path
        self._clock = clock
        self._sleep = sleep
        self._today = today
        self._group = pacing.quota_group or model.id
        self._window: deque[tuple[float, int]] = deque()  # (start time, estimated tokens)
        self._question: int | None = None

    @property
    def model_id(self) -> str:
        return self._inner.model_id

    def start_question(self, question_id: int) -> None:
        """Called before each question: stops the run if its reserve isn't left today."""
        self._question = question_id
        self._write({"question_id": question_id, "outcome": "start"})
        left = self._left_today()
        if left is not None and left < self._pacing.question_reserve:
            raise DailyBudgetReached(
                f"{self._group}: {left} requests left today, "
                f"{self._pacing.question_reserve} needed to start a question"
            )

    def complete(self, prompt: str) -> Completion:
        tokens = math.ceil(len(prompt) / self._pacing.chars_per_token)
        tokens += self._model.max_output_tokens
        waits = iter(self._pacing.rate_limit_waits_s)
        while True:
            waited = self._wait_for_room(tokens)
            left = self._left_today()
            if left is not None and left <= 0:
                raise DailyBudgetReached(f"{self._group}: today's requests are used")
            start = self._clock()
            self._window.append((start, tokens))
            self._ledger.add(self._group, self._day())
            try:
                completion = self._inner.complete(prompt)
            except ProviderRateLimited as exc:
                self._log(waited, start, "rate_limited", len(prompt), tokens, str(exc))
                wait = next(waits, None)
                if wait is None:
                    raise RateLimitedTooOften(f"{self._model.id}: {exc}") from exc
                self._sleep(exc.retry_after_seconds or wait)
                continue
            except ProviderOutOfCredit as exc:
                self._log(waited, start, "out_of_credit", len(prompt), tokens, str(exc))
                raise CreditExhausted(f"{self._model.id}: {exc}") from exc
            except ProviderError as exc:
                outcome = "unavailable" if isinstance(exc, _Unavailable) else "error"
                self._log(waited, start, outcome, len(prompt), tokens, str(exc))
                raise
            self._log(waited, start, "ok", len(prompt), tokens, None, completion)
            return completion

    def _wait_for_room(self, tokens: int) -> float:
        waited = 0.0
        while True:
            now = self._clock()
            while self._window and self._window[0][0] <= now - WINDOW_S:
                self._window.popleft()
            until = self._room_at(now, tokens)
            if until <= now:
                return waited
            self._sleep(until - now)
            waited += until - now

    def _room_at(self, now: float, tokens: int) -> float:
        """The earliest time a call of `tokens` fits both minute limits."""
        p, window = self._pacing, list(self._window)
        at = now
        if p.requests_per_minute is not None and len(window) >= p.requests_per_minute:
            at = max(at, window[len(window) - p.requests_per_minute][0] + WINDOW_S)
        if p.tokens_per_minute is not None:
            used = sum(t for _, t in window)
            for started, t in window:  # oldest first: wait for enough to leave the window
                if used + tokens <= p.tokens_per_minute:
                    break
                used -= t
                at = max(at, started + WINDOW_S)
        return at

    def _left_today(self) -> int | None:
        if self._pacing.requests_per_day is None:
            return None
        return self._pacing.requests_per_day - self._ledger.used(self._group, self._day())

    def _day(self) -> str:
        return self._today().astimezone(ZoneInfo(self._pacing.day_timezone)).date().isoformat()

    def _log(
        self,
        waited: float,
        start: float,
        outcome: str,
        prompt_chars: int,
        tokens: int,
        error: str | None,
        completion: Completion | None = None,
    ) -> None:
        entry = {
            "question_id": self._question,
            "model_id": self._model.id,
            "outcome": outcome,
            "waited_ms": round(waited * 1000),
            "call_ms": round((self._clock() - start) * 1000),
            "prompt_chars": prompt_chars,
            "estimated_tokens": tokens,
            "input_tokens": completion.input_tokens if completion else None,
            "output_tokens": completion.output_tokens if completion else None,
            "served_by": completion.served_by if completion else None,
            "error": error[:300] if error else None,
        }
        self._write(entry)

    def _write(self, entry: Mapping[str, object]) -> None:
        self._log_path.parent.mkdir(parents=True, exist_ok=True)
        with self._log_path.open("a") as f:
            f.write(json.dumps(entry) + "\n")
