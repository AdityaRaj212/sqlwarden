"""Signed retry tokens (ADR 0029).

A user who thinks an answer is wrong can ask the same question again, on the next model
of the chain. The server keeps no state between requests and the audit writer cannot read
the log back, so each answer carries a token instead: the request ID, data source,
question, hint, the model that answered and an expiry time, signed with HMAC-SHA256.

A retry sends only the token back. The source, question and hint come from inside it,
never from the request, so a retry cannot change the question or name a model (S15).

Format: `base64url(JSON) "." base64url(HMAC-SHA256(key, first part))`, without padding.
The token is signed, not encrypted: anyone holding it can read the question inside.

The key is `SQLWARDEN_RETRY_KEY`, at least 32 bytes. Without it the server makes a random
key at startup, so its tokens stop working when it restarts.
"""

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlwarden.config import ConfigError

KEY_ENV = "SQLWARDEN_RETRY_KEY"
MIN_KEY_BYTES = 32
LIFETIME_SECONDS = 24 * 60 * 60
VERSION = 1

NOT_RECOGNISED = (
    "retry token not recognised: it was changed, or signed by another server or before "
    "the server restarted"
)


class InvalidToken(Exception):
    """The token was changed, signed with another key, malformed or expired."""


@dataclass(frozen=True)
class RetryToken:
    request_id: UUID
    source: str
    question: str
    evidence: str | None
    model_id: str  # the model that answered; the retry starts after it
    expires_at: int  # Unix time, seconds


class Signer:
    def __init__(self, key: bytes, clock: Callable[[], float] = time.time) -> None:
        if len(key) < MIN_KEY_BYTES:
            raise ConfigError(f"the retry key must be at least {MIN_KEY_BYTES} bytes")
        self._key = key
        self._clock = clock

    def issue(
        self, request_id: UUID, source: str, question: str, evidence: str | None, model_id: str
    ) -> str:
        data = {
            "v": VERSION,
            "request_id": str(request_id),
            "source": source,
            "question": question,
            "evidence": evidence,
            "model_id": model_id,
            "expires_at": int(self._clock()) + LIFETIME_SECONDS,
        }
        body = _b64(json.dumps(data, separators=(",", ":"), ensure_ascii=False).encode())
        return f"{body}.{_b64(self._mac(body))}"

    def read(self, token: str) -> RetryToken:
        """The token's contents, or InvalidToken. The signature is checked first."""
        try:
            body, mac = token.split(".")
            if not hmac.compare_digest(_unb64(mac), self._mac(body)):
                raise InvalidToken(NOT_RECOGNISED)
            read = _fields(json.loads(_unb64(body)))
        except (ValueError, KeyError, TypeError) as exc:  # malformed, of any kind
            raise InvalidToken(NOT_RECOGNISED) from exc
        if self._clock() >= read.expires_at:
            raise InvalidToken("retry token expired: ask the question again for a new one")
        return read

    def _mac(self, body: str) -> bytes:
        return hmac.new(self._key, body.encode("ascii"), hashlib.sha256).digest()


def signer_from_environment(clock: Callable[[], float] = time.time) -> tuple[Signer, bool]:
    """The signer, and whether its key outlives the process (it came from the variable)."""
    value = os.environ.get(KEY_ENV)
    if not value:
        return Signer(secrets.token_bytes(MIN_KEY_BYTES), clock), False
    try:
        return Signer(value.encode(), clock), True
    except ConfigError as exc:
        raise ConfigError(f"{KEY_ENV}: {exc}") from exc


def _fields(data: Any) -> RetryToken:
    if not isinstance(data, dict) or data.get("v") != VERSION:
        raise ValueError("unknown token version")
    source, question, model_id = data["source"], data["question"], data["model_id"]
    evidence, expires = data["evidence"], data["expires_at"]
    texts_ok = all(isinstance(t, str) for t in (source, question, model_id))
    if not texts_ok or not isinstance(expires, int):
        raise TypeError("wrong field type")
    if evidence is not None and not isinstance(evidence, str):
        raise TypeError("wrong field type")
    return RetryToken(UUID(data["request_id"]), source, question, evidence, model_id, expires)


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text.encode("ascii") + b"=" * (-len(text) % 4))
