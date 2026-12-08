"""Run the baseline on BIRD Mini-Dev questions through the evaluation harness (plan M3).

The baseline (ADR 0013): the plain schema (column names and types), the question and
BIRD's evidence hint in one prompt, one model call, no repair. Every question goes
through ask() and the full safety pipeline, with the evaluation limits for predictions
(sqlwarden.evaluation.scorer), and is recorded in the audit log.

Only tuning questions can be run in M3. Held-out questions are for reported results
and are run once the agent exists (ADR 0013).

Output, in runs/m3/<run-id>/:
- run.json: the run's identity (dataset and split hashes, model digest and settings,
  prompt template hash, limits, a hash of the source code) and one entry per session;
- records.jsonl: one line per question, written as it finishes;
- summary.json: written by this script from the records, at the end of every session.

Run it again with the same run ID to resume; finished questions are skipped. A resumed
run must have the same identity, so changing code or settings needs a new run ID.

Usage: uv run python scripts/evaluate.py [--run-id baseline-tuning] [--questions 3,105]
Needs BIRD_READER_DSN and SQLWARDEN_AUDIT_DSN (see sqlwarden.example.yaml), and Ollama
serving the pinned model.
"""

import argparse
import hashlib
import json
import platform
import subprocess
import sys
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from typing import Any

from bird_fetch import HF_REVISION, sha256_of

from sqlwarden import prompt
from sqlwarden.audit import AuditUnavailable, PostgresAuditLog
from sqlwarden.config import Config, ConfigError, DataSourceConfig, ModelConfig
from sqlwarden.evaluation.dataset import load_questions, tables_from_schema_map
from sqlwarden.evaluation.runner import (
    QuestionRecord,
    RunStopped,
    evaluate,
    load_records,
    prepare_run,
)
from sqlwarden.evaluation.scorer import GOLD_LIMITS, PREDICTION_LIMITS
from sqlwarden.evaluation.summary import summarize
from sqlwarden.executor import DatabaseUnavailable, connect
from sqlwarden.providers.base import ProviderError
from sqlwarden.providers.ollama import OllamaProvider

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data" / "bird"
QUESTIONS = DATA / "mini_dev_postgresql.jsonl"
SCHEMA_MAP = DATA / "baseline_schema_postgresql.json"
SPLIT = ROOT / "data" / "splits" / "bird_mini_dev_postgresql.json"
SOURCE = ROOT / "src" / "sqlwarden"

# The pinned evaluation model (docs/verification.md, "Local model"). The output limit is
# raised from 1,024: in M0 one reply reached 1,008 tokens.
MODEL = ModelConfig(
    id="eval",
    provider="ollama",
    model="qwen2.5-coder:7b",
    data_use="local",
    context_tokens=8192,
    max_output_tokens=2048,
    temperature=0.0,
    seed=0,
    timeout_seconds=600.0,
)
PINNED_DIGEST = "dae161e27b0e90dd1856c8bb3209201fd6736d8eb66298e75ed87571486f4364"


def bird_config(tables: dict[str, tuple[str, ...]]) -> Config:
    """One public data source per BIRD database, all read through bird_reader."""
    sources = tuple(
        DataSourceConfig.model_validate(
            {
                "name": db_id,
                "dsn_env": "BIRD_READER_DSN",
                "schema": "public",
                "tables": db_tables,
                "data_policy": "public",
                "limits": PREDICTION_LIMITS.model_dump(),
            }
        )
        for db_id, db_tables in sorted(tables.items())
    )
    return Config(models=(MODEL,), chain=(MODEL.id,), data_sources=sources)


def source_sha256() -> str:
    """One hash over the package's code, so a resumed run cannot mix code versions."""
    digest = hashlib.sha256()
    for path in sorted(SOURCE.rglob("*")):
        if path.suffix in {".py", ".sql"}:
            digest.update(str(path.relative_to(SOURCE)).encode() + b"\0" + path.read_bytes())
    return digest.hexdigest()


def git(*args: str) -> str:
    return subprocess.run(  # noqa: S603 (fixed arguments)
        ["git", *args],  # noqa: S607
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def run_identity(question_ids: list[int], config: Config, model: dict[str, str]) -> dict[str, Any]:
    return {
        "harness": "baseline: plain schema, one call, no repair (ADR 0013)",
        "split": "tuning",
        "question_ids": question_ids,
        "dataset": {
            "hf_revision": HF_REVISION,
            "questions_sha256": sha256_of(QUESTIONS),
            "schema_map_sha256": sha256_of(SCHEMA_MAP),
            "split_sha256": sha256_of(SPLIT),
        },
        "model": MODEL.model_dump() | model,
        "prompt_template_sha256": hashlib.sha256(prompt.TEMPLATE.encode()).hexdigest(),
        "prediction_limits": PREDICTION_LIMITS.model_dump(),
        "gold_limits": GOLD_LIMITS.model_dump(),
        "config_hash": config.config_hash(),
        "source_sha256": source_sha256(),
        "versions": {
            "python": platform.python_version(),
            "sqlglot": version("sqlglot"),
            "psycopg": version("psycopg"),
        },
    }


def progress(total: int, already: int) -> Any:
    count = already

    def report(r: QuestionRecord) -> None:
        nonlocal count
        count += 1
        model_s = f"{r.model_ms / 1000:.1f} s" if r.model_ms is not None else "-"
        where = f"[{count}/{total}] question {r.question_id} ({r.db_id})"
        print(f"{where}: {r.outcome}, model {model_s}")
        sys.stdout.flush()

    return report


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-id", default="baseline-tuning")
    parser.add_argument("--questions", help="comma-separated tuning question IDs")
    args = parser.parse_args()

    tuning = sorted(json.loads(SPLIT.read_text())["tuning"])
    ids = tuning
    if args.questions:
        ids = sorted({int(x) for x in args.questions.split(",")})
        if not set(ids) <= set(tuning):
            sys.exit(f"not tuning questions: {sorted(set(ids) - set(tuning))}")
    questions = load_questions(QUESTIONS, ids)
    config = bird_config(tables_from_schema_map(SCHEMA_MAP.read_text()))
    provider = OllamaProvider(MODEL)
    try:
        model = provider.identity()
    except ProviderError as exc:
        sys.exit(f"error: {exc}")
    if model["digest"] != PINNED_DIGEST:
        sys.exit(f"error: {MODEL.model} has digest {model['digest']}, pinned {PINNED_DIGEST}")

    run_dir = ROOT / "runs" / "m3" / args.run_id
    records_path = run_dir / "records.jsonl"
    session = {
        "started_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "git_commit": git("rev-parse", "HEAD"),
        "git_dirty": bool(git("status", "--porcelain")),
    }
    stopped: str | None = None
    try:
        prepare_run(run_dir, run_identity(ids, config, model), session)
        report = progress(len(ids), len(load_records(records_path)))
        gold_dsn = config.data_sources[0].dsn()
        with PostgresAuditLog(config.audit.dsn()) as audit, connect(gold_dsn) as gold_conn:
            evaluate(questions, config, provider, audit, gold_conn, records_path, on_record=report)
    except (RunStopped, AuditUnavailable, DatabaseUnavailable, ConfigError) as exc:
        stopped = f"{type(exc).__name__}: {exc}"
    except KeyboardInterrupt:
        stopped = "interrupted"

    if not records_path.exists():
        sys.exit(f"stopped before any question: {stopped}")
    summary = summarize(load_records(records_path).values(), ids)
    (run_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps({k: summary[k] for k in ("finished", "correct", "execution_accuracy")}))
    print(f"outcomes: {summary['outcomes']}")
    print(f"details: {run_dir.relative_to(ROOT)}")
    if stopped:
        sys.exit(f"stopped: {stopped}. Run the same command again to resume.")


if __name__ == "__main__":
    main()
