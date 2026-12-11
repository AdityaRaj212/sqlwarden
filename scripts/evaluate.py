"""Run the baseline or the agent on BIRD Mini-Dev questions (plan M3, M4, M4b).

- Baseline (ADR 0013): the plain schema (column names and types), the question and
  BIRD's evidence hint in one prompt, one model call, no repair.
- Agent (ADR 0005, 0012, 0019, 0021, 0022): the semantic layer of data/bird/semantic/
  (scripts/bird_semantic.py) with its value index, schema linking, repair, PostgreSQL
  rules and fixed examples. `--ablation` switches one part off.
- Chain (M5, ADR 0010, 0011, 0024): `--chain CONFIG.yaml` runs the agent as served, on
  that file's model chain, routing limits and agent settings, so the run shows which
  models answered and why requests moved along the chain. Hosted models cannot be
  pinned to a digest the way the local model is; their names and settings are recorded.

Every question goes through the same code as `sqlwarden ask` and the full safety
pipeline, with the evaluation limits for predictions (sqlwarden.evaluation.scorer), and
is recorded in the audit log.

Only tuning questions can be run. Held-out questions are for reported results and are
run once, after tuning ends (ADR 0013).

Output, in runs/m4b/<run-id>/ (M3 and M4 runs stay in runs/m3/ and runs/m4/):
- run.json: the run's identity (dataset and split hashes, model digest and settings,
  harness and its settings, prompt hashes, semantic files' hashes, limits, a hash of
  the source code) and one entry per session;
- records.jsonl: one line per question, written as it finishes;
- summary.json: written by this script from the records, at the end of every session.

Run it again with the same run ID to resume; finished questions are skipped. A resumed
run must have the same identity, so changing code or settings needs a new run ID.

Usage: uv run python scripts/evaluate.py --harness agent [--ablation no-linking]
           [--run-id agent-tuning] [--questions 3,105]
       uv run python scripts/evaluate.py --harness agent --chain sqlwarden.yaml
Needs BIRD_READER_DSN and SQLWARDEN_AUDIT_DSN (see sqlwarden.example.yaml), and Ollama
serving the pinned model. A chain run also needs the API keys its models name.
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

from sqlwarden import agent, context, prompt
from sqlwarden.audit import AuditUnavailable, PostgresAuditLog
from sqlwarden.catalog import SchemaError
from sqlwarden.config import (
    AgentSettings,
    Config,
    ConfigError,
    DataSourceConfig,
    ModelConfig,
    RoutingSettings,
    load_config,
)
from sqlwarden.evaluation.dataset import load_questions, tables_from_schema_map
from sqlwarden.evaluation.runner import (
    AnswerFn,
    QuestionRecord,
    RunStopped,
    agent_answers,
    baseline_answers,
    chain_answers,
    evaluate,
    load_records,
    prepare_run,
)
from sqlwarden.evaluation.scorer import GOLD_LIMITS, PREDICTION_LIMITS
from sqlwarden.evaluation.summary import summarize
from sqlwarden.executor import DatabaseUnavailable, connect
from sqlwarden.providers import create_provider
from sqlwarden.providers.base import ProviderError
from sqlwarden.providers.ollama import OllamaProvider
from sqlwarden.router import Router
from sqlwarden.semantic import SemanticLayer, check_catalog, files_sha256, load_layer

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data" / "bird"
QUESTIONS = DATA / "mini_dev_postgresql.jsonl"
SCHEMA_MAP = DATA / "baseline_schema_postgresql.json"
SEMANTIC_DIR = DATA / "semantic"
SPLIT = ROOT / "data" / "splits" / "bird_mini_dev_postgresql.json"
SOURCE = ROOT / "src" / "sqlwarden"
RUNS = ROOT / "runs" / "m4b"

# The pinned evaluation model (docs/verification.md, "Local model"). The output limit is
# raised from 1,024: in M0 one reply reached 1,008 tokens. The context is 16,384 tokens
# from M4b (was 8,192): every BIRD whole schema then fits with room for the longest
# reply, at 5.5 GB all on the GPU (scripts/context_probe.py; verification.md, M4b).
MODEL = ModelConfig(
    id="eval",
    provider="ollama",
    model="qwen2.5-coder:7b",
    data_use="local",
    context_tokens=16384,
    max_output_tokens=2048,
    temperature=0.0,
    seed=0,
    timeout_seconds=600.0,
)
# One pinned model and no deadline: a slow question is measured, not cut off. The other
# limits never bind with one model (linking plus three attempts and a retry: 8 calls).
EVAL_ROUTING = RoutingSettings(deadline_seconds=None)
PINNED_DIGEST = "dae161e27b0e90dd1856c8bb3209201fd6736d8eb66298e75ed87571486f4364"

# The agent with every part on, written out so that a change of the library's defaults
# (ADR 0018's rule) does not change what an evaluation run measures.
FULL_AGENT = AgentSettings(
    semantic=True, linking=True, max_attempts=3, values=True, rules=True, examples=True
)
ABLATIONS = {
    "none": FULL_AGENT,
    "no-semantic": FULL_AGENT.model_copy(update={"semantic": False}),
    "no-linking": FULL_AGENT.model_copy(update={"linking": False}),
    "no-repair": FULL_AGENT.model_copy(update={"max_attempts": 1}),
    "no-values": FULL_AGENT.model_copy(update={"values": False}),
    "no-rules": FULL_AGENT.model_copy(update={"rules": False}),
    "no-examples": FULL_AGENT.model_copy(update={"examples": False}),
}


def bird_tables() -> dict[str, tuple[str, ...]]:
    return tables_from_schema_map(SCHEMA_MAP.read_text())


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
    return Config(
        models=(MODEL,), chain=(MODEL.id,), data_sources=sources, semantic_dir=SEMANTIC_DIR,
        routing=EVAL_ROUTING,
    )  # fmt: skip


def chain_bird_config(bird: Config, chain_file: Config) -> Config:
    """The BIRD sources with a served configuration's models, chain, routing and agent
    settings. BIRD sources are public, so every model in the chain may answer them."""
    return bird.model_copy(
        update={
            "models": chain_file.models,
            "chain": chain_file.chain,
            "routing": chain_file.routing,
            "agent": chain_file.agent,
        }
    )


def load_bird_layers(config: Config) -> dict[str, SemanticLayer]:
    """Every BIRD source's semantic layer, checked against the database."""
    layers = {}
    with connect(config.data_sources[0].dsn()) as conn:
        for source in config.data_sources:
            layer = load_layer(config.semantic_dir, source, config.samples_allowed(source))
            check_catalog(conn, layer)
            layers[source.name] = layer
    return layers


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


def harness_identity(
    harness: str, ablation: str, config: Config, chained: bool = False
) -> dict[str, Any]:
    if chained:
        return {
            "harness": "agent on a model chain, as served (M5, ADR 0010, 0011, 0024)",
            "chain": list(config.chain),
            "models": [m.model_dump() for m in config.models if m.id in config.chain],
            "routing": config.routing.model_dump(),
            "agent_settings": config.agent.model_dump(),
            "prompt_template_sha256": context.template_sha256(),
            "chars_per_token": agent.CHARS_PER_TOKEN,
            "budget_chars": {m.id: agent.budget_chars(m) for m in config.models},
            "semantic_files_sha256": {
                s.name: files_sha256(config.semantic_dir, s.name) for s in config.data_sources
            },
        }
    if harness == "baseline":
        return {
            "harness": "baseline: plain schema, one call, no repair (ADR 0013)",
            "prompt_template_sha256": hashlib.sha256(prompt.TEMPLATE.encode()).hexdigest(),
        }
    return {
        "harness": (
            "agent: semantic layer, linking, repair, matched values, rules and examples "
            "(ADR 0005, 0012, 0019, 0021, 0022)"
        ),
        "ablation": ablation,
        "agent_settings": ABLATIONS[ablation].model_dump(),
        "prompt_template_sha256": context.template_sha256(),
        "chars_per_token": agent.CHARS_PER_TOKEN,
        "budget_chars": agent.budget_chars(MODEL),
        "semantic_files_sha256": {
            s.name: files_sha256(config.semantic_dir, s.name) for s in config.data_sources
        },
        "overrides": "BIRD database_description files (scripts/bird_semantic.py)",
    }


def run_identity(
    question_ids: list[int], config: Config, model: dict[str, Any], harness: dict[str, Any]
) -> dict[str, Any]:
    return {
        **harness,
        "split": "tuning",
        "question_ids": question_ids,
        "dataset": {
            "hf_revision": HF_REVISION,
            "questions_sha256": sha256_of(QUESTIONS),
            "schema_map_sha256": sha256_of(SCHEMA_MAP),
            "split_sha256": sha256_of(SPLIT),
        },
        "model": model,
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


def chain_identity(config: Config) -> dict[str, Any]:
    """What answers in a chain run. Every local (Ollama) model's identity is recorded, and
    the pinned model's digest is checked; hosted models report no digest."""
    identity: dict[str, Any] = {}
    for model in config.models:
        if model.id not in config.chain or model.provider != "ollama":
            continue
        found = OllamaProvider(model).identity()
        if model.model == MODEL.model and found["digest"] != PINNED_DIGEST:
            raise ConfigError(f"{model.model} has digest {found['digest']}, pinned {PINNED_DIGEST}")
        identity[model.id] = found
    return identity


def progress(total: int, already: int) -> Any:
    count = already

    def report(r: QuestionRecord) -> None:
        nonlocal count
        count += 1
        model_s = f"{r.model_ms / 1000:.1f} s" if r.model_ms is not None else "-"
        tries = f", {r.attempts_used} attempts" if (r.attempts_used or 0) > 1 else ""
        where = f"[{count}/{total}] question {r.question_id} ({r.db_id})"
        print(f"{where}: {r.outcome}, model {model_s}{tries}")
        sys.stdout.flush()

    return report


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--harness", choices=("baseline", "agent"), required=True)
    parser.add_argument("--ablation", choices=tuple(ABLATIONS), default="none")
    parser.add_argument("--chain", type=Path, help="a sqlwarden YAML file: run its chain")
    parser.add_argument("--run-id", help="default: <harness>[-<ablation>]-tuning")
    parser.add_argument("--questions", help="comma-separated tuning question IDs")
    args = parser.parse_args()
    if args.harness == "baseline" and args.ablation != "none":
        sys.exit("--ablation applies to the agent only")
    if args.chain and (args.harness != "agent" or args.ablation != "none"):
        sys.exit("--chain runs the agent as served: no baseline, no ablation")
    run_id = args.run_id or "-".join(
        [args.harness] + ([args.ablation] if args.ablation != "none" else []) + ["tuning"]
    )
    if args.chain and not args.run_id:
        run_id = "chain-tuning"

    tuning = sorted(json.loads(SPLIT.read_text())["tuning"])
    ids = tuning
    if args.questions:
        ids = sorted({int(x) for x in args.questions.split(",")})
        if not set(ids) <= set(tuning):
            sys.exit(f"not tuning questions: {sorted(set(ids) - set(tuning))}")
    questions = load_questions(QUESTIONS, ids)
    config = bird_config(bird_tables())
    provider = OllamaProvider(MODEL)
    try:
        if args.chain:
            config = chain_bird_config(config, load_config(args.chain))
            model = {"local_models": chain_identity(config)}
        else:
            found = provider.identity()
            if found["digest"] != PINNED_DIGEST:
                pinned = f"pinned {PINNED_DIGEST}"
                sys.exit(f"error: {MODEL.model} has digest {found['digest']}, {pinned}")
            model = MODEL.model_dump() | found
        layers = load_bird_layers(config) if args.harness == "agent" else {}
    except (ProviderError, SchemaError, ConfigError, DatabaseUnavailable) as exc:
        sys.exit(f"error: {exc}")

    run_dir = RUNS / run_id
    records_path = run_dir / "records.jsonl"
    session = {
        "started_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "git_commit": git("rev-parse", "HEAD"),
        "git_dirty": bool(git("status", "--porcelain")),
    }
    identity = run_identity(
        ids, config, model, harness_identity(args.harness, args.ablation, config, bool(args.chain))
    )
    stopped: str | None = None
    try:
        prepare_run(run_dir, identity, session)
        report = progress(len(ids), len(load_records(records_path)))
        gold_dsn = config.data_sources[0].dsn()
        with PostgresAuditLog(config.audit.dsn()) as audit, connect(gold_dsn) as gold_conn:
            answers: AnswerFn
            if args.chain:
                router = Router(config, create_provider)
                answers = chain_answers(config, router, audit, layers, config.agent)
            elif args.harness == "baseline":
                answers = baseline_answers(config, provider, audit)
            else:
                answers = agent_answers(config, provider, audit, layers, ABLATIONS[args.ablation])
            evaluate(questions, answers, gold_conn, records_path, on_record=report)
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
