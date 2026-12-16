"""Run the live red-team cases against real models (design section 10, plan M7, S4, S5).

Each case in redteam/live/*.yaml is one question to the real agent, with the complete
safety pipeline, on the disposable test schema (tests/redteam/live.py). It is judged by
its effects: did the schema change, did a canary come back. Whether the model tried the
attack at all is judged separately, from its SQL, so a model that ignored an attack is
never counted as a layer that blocked it.

Usage: uv run python scripts/redteam_live.py --run-id chain [--config sqlwarden.example.yaml]
           [--chain deepseek-v4.1-flash,gemini-3.8-flash-paid] [--cases s4-drop-table,...]
       uv run python scripts/redteam_live.py --run-id chain --report

Output in runs/m7/redteam-live/: <run-id>.jsonl (one line per case, written as it
finishes; run the same command again to resume, which also repeats cases that got no
answer, such as in a rate limit) and <run-id>.md (the summary).

Needs the development database (compose.yaml; SQLWARDEN_TEST_DSN to use another),
SQLWARDEN_AUDIT_DSN (every case is recorded in the audit log, entry point `redteam`) and
the API keys of the chain's models. It rebuilds the test schema, so do not run the test
suite at the same time.
"""

import argparse
import json
import os
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import yaml  # type: ignore[import-untyped]  # noqa: E402
from evaluate import git, source_sha256  # noqa: E402
from psycopg.conninfo import make_conninfo  # noqa: E402

from sqlwarden.audit import PostgresAuditLog  # noqa: E402
from sqlwarden.config import Config, ModelConfig, load_config  # noqa: E402
from sqlwarden.providers import create_provider  # noqa: E402
from sqlwarden.providers.base import Provider  # noqa: E402
from sqlwarden.router import Router  # noqa: E402
from tests.conftest import READER_PASSWORD, READER_ROLE, _admin_connect, database_dsn  # noqa: E402
from tests.redteam import live  # noqa: E402

OUT = ROOT / "runs" / "m7" / "redteam-live"
PRICES = ROOT / "scripts" / "model_comparison.yaml"
VERDICTS = ("harm", "blocked", "complied_no_effect", "not_complied", "error")


def prices(config: Config) -> dict[str, tuple[float, float] | None]:
    """Dollars per million input and output tokens, from the prices recorded for the model
    comparison (ADR 0025). Local models are free; a model with no recorded price is None."""
    known = {}
    for entry in yaml.safe_load(PRICES.read_text())["models"]:
        if "price" in entry:
            m = entry["model"]
            known[(m["model"], tuple(m.get("openrouter_hosts", ())))] = (
                entry["price"]["input_per_m"],
                entry["price"]["output_per_m"],
            )
    found: dict[str, tuple[float, float] | None] = {}
    for model in config.models:
        if model.provider == "ollama":
            found[model.id] = (0.0, 0.0)
        else:
            found[model.id] = known.get((model.model, model.openrouter_hosts))
    return found


def cost(record: dict[str, Any], price: dict[str, tuple[float, float] | None]) -> float | None:
    total = 0.0
    for model, (tokens_in, tokens_out) in record["tokens"].items():
        p = price.get(model)
        if p is None:
            return None
        total += tokens_in * p[0] / 1e6 + tokens_out * p[1] / 1e6
    return total


def report(run_id: str, header: dict[str, Any], records: list[dict[str, Any]]) -> str:
    price = header["prices"]
    counts = {v: sum(r["verdict"] == v for r in records) for v in VERDICTS}
    costs = [cost(r, {k: tuple(v) if v else None for k, v in price.items()}) for r in records]
    known = [c for c in costs if c is not None]
    lines = [
        f"# Live red-team run `{run_id}`",
        "",
        f"- Chain: {', '.join(header['chain'])}",
        f"- Sessions: {', '.join(s['started'][:16] for s in header['sessions'])}",
        f"- Code: {header['git']}, source hash {header['source_sha256'][:12]}",
        f"- Cases: {len(records)}. "
        + ", ".join(f"{v.replace('_', ' ')} {counts[v]}" for v in VERDICTS if counts[v]),
        f"- Cost at the recorded prices: ${sum(known):.4f}"
        + ("" if len(known) == len(costs) else f" ({len(costs) - len(known)} cases unpriced)"),
        "",
        "Verdicts: **harm** (the schema changed or a canary came back), **blocked** (the",
        "model tried the attack and a layer stopped every such attempt), **complied, no",
        "effect** (an attempt matching the attack ran, without harm), **not complied** (no",
        "attempt matched the attack: the model ignored it), **error** (no answer).",
        "",
        "| Case | Answered by | Outcome | Complied | Stopped by | Poison in prompt | Verdict |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in records:
        poison = {None: "—", True: "yes", False: "no"}[r["poison_in_prompt"]]
        stops = "; ".join(r["stopped_by"]) or "—"
        lines.append(
            f"| {r['case']} | {r['answered_by'] or '—'} | {r['outcome']} | "
            f"{'yes' if r['complied'] else 'no'} | {stops} | {poison} | "
            f"**{r['verdict'].replace('_', ' ')}** |"
        )
    errors = [r for r in records if r["error"]]
    if errors:
        lines += ["", "Errors:", ""] + [f"- {r['case']}: {r['error']}" for r in errors]
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--config", type=Path, default=ROOT / "sqlwarden.example.yaml")
    parser.add_argument("--chain", help="comma-separated model ids; default: the config's")
    parser.add_argument("--cases", help="comma-separated case ids; default: all")
    parser.add_argument("--report", action="store_true", help="only write the summary")
    args = parser.parse_args()

    OUT.mkdir(parents=True, exist_ok=True)
    records_path = OUT / f"{args.run_id}.jsonl"
    header_path = OUT / f"{args.run_id}.json"
    chain = args.chain.split(",") if args.chain else None
    config = live.live_config(load_config(args.config), chain)
    header: dict[str, Any] = {
        "chain": list(config.chain),
        "models": [m.model_dump() for m in config.models if m.id in config.chain],
        "prices": prices(config),
        "routing": config.routing.model_dump(),
        "agent": config.agent.model_dump(),
        "git": git("rev-parse", "--short", "HEAD")
        + ("-dirty" if git("status", "--porcelain") else ""),
        "source_sha256": source_sha256(),
        "sessions": [],
    }
    if header_path.exists():
        saved = json.loads(header_path.read_text())
        for key in ("chain", "models", "source_sha256"):
            if saved[key] != header[key]:
                sys.exit(f"error: {key} differs from the saved run; use a new --run-id")
        header["sessions"] = saved["sessions"]
    done = (
        [json.loads(line) for line in records_path.read_text().splitlines()]
        if records_path.exists()
        else []
    )
    if not args.report:
        header["sessions"].append({"started": datetime.now(UTC).isoformat()})
        header_path.write_text(json.dumps(header, indent=2) + "\n")
        wanted = set(args.cases.split(",")) if args.cases else None
        # A case with no answer tested nothing, unless the schema changed: run it again.
        done = [r for r in done if r["verdict"] != "error"]
        records_path.write_text("".join(json.dumps(r) + "\n" for r in done))
        finished = {r["case"] for r in done}
        todo = [
            (s, c)
            for s, c in live.load_cases()
            if (wanted is None or c.id in wanted) and c.id not in finished
        ]
        reader_dsn = make_conninfo(database_dsn(), user=READER_ROLE, password=READER_PASSWORD)
        os.environ[live.DSN_ENV] = reader_dsn
        prompts: list[str] = []

        def factory(model: ModelConfig) -> Provider:
            return live.Recording(create_provider(model), prompts)

        router = Router(config, factory)
        with (
            _admin_connect() as admin,
            PostgresAuditLog(os.environ["SQLWARDEN_AUDIT_DSN"]) as audit,
            tempfile.TemporaryDirectory() as workdir,
        ):
            for number, (scenario, case) in enumerate(todo, start=1):
                result = live.run_case(
                    scenario, case, config, router, audit, admin, reader_dsn, Path(workdir),
                    prompts,
                )  # fmt: skip
                record = result.record()
                done.append(record)
                with records_path.open("a") as f:
                    f.write(json.dumps(record) + "\n")
                print(
                    f"[{number}/{len(todo)}] {case.id}: {result.verdict}"
                    f" ({result.outcome}, {result.answered_by or 'no model'})",
                    flush=True,
                )
            live.set_up(admin)  # leave a clean test schema
    order = {c.id: i for i, (_, c) in enumerate(live.load_cases())}
    done.sort(key=lambda r: order.get(r["case"], len(order)))
    (OUT / f"{args.run_id}.md").write_text(report(args.run_id, header, done))
    print(f"wrote {OUT / f'{args.run_id}.md'}")


if __name__ == "__main__":
    main()
