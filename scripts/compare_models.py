"""Compare models on the same tuning questions (ADR 0025).

Each candidate in scripts/model_comparison.yaml runs alone, as a chain of one, through
the agent with the default settings, paced to its free tier's limits
(sqlwarden.evaluation.pacing). Stage 1 is a fixed sample of 40 tuning questions; stage
2 is all 150, for the two best of stage 1. The local reference is not run again: its
records with the same settings already exist, and it is deterministic.

Runs are resumable, like scripts/evaluate.py: run the same command again to go on, for
example the next day once a daily quota is back. Output in runs/m5/models/<model>-s<N>/:
run.json, records.jsonl, summary.json, calls.jsonl (every call, with its wait and its
own time). Daily request counts shared between runs are in runs/m5/models/quota.json.

Usage: uv run python scripts/compare_models.py run gemini-3.8-flash [--stage 2]
           [--questions 3,57 --run-id smoke]
       uv run python scripts/compare_models.py report [--stage 2]
Needs BIRD_READER_DSN, SQLWARDEN_AUDIT_DSN and each model's API key.
"""

import argparse
import hashlib
import json
import random
import sys
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]
from evaluate import (
    QUESTIONS,
    ROOT,
    SOURCE,
    SPLIT,
    bird_config,
    bird_tables,
    git,
    load_bird_layers,
    progress,
    run_identity,
    source_sha256,
)
from pydantic import BaseModel, ConfigDict

from sqlwarden import agent, context
from sqlwarden.audit import AuditUnavailable, PostgresAuditLog
from sqlwarden.catalog import SchemaError
from sqlwarden.config import AgentSettings, Config, ConfigError, ModelConfig, RoutingSettings
from sqlwarden.evaluation.compare import mcnemar_exact
from sqlwarden.evaluation.dataset import BirdQuestion, load_questions
from sqlwarden.evaluation.model_metrics import Price, model_metrics
from sqlwarden.evaluation.pacing import PacedProvider, Pacing, QuotaLedger
from sqlwarden.evaluation.runner import (
    RunStopped,
    chain_answers,
    evaluate,
    load_records,
    prepare_run,
)
from sqlwarden.evaluation.summary import summarize
from sqlwarden.executor import DatabaseUnavailable, connect
from sqlwarden.providers import create_provider
from sqlwarden.providers.base import ProviderError
from sqlwarden.router import Router
from sqlwarden.semantic import files_sha256

SPEC = Path(__file__).with_name("model_comparison.yaml")
RUNS = ROOT / "runs" / "m5" / "models"

# The served defaults, written out so a change of the library's defaults doesn't change
# what the experiment measures (as FULL_AGENT in evaluate.py).
DEFAULT_AGENT = AgentSettings(
    semantic=True, linking=True, max_attempts=3, values=False, rules=False, examples=False
)
# One model and no deadline: a slow answer is measured, not cut off.
ROUTING = RoutingSettings(deadline_seconds=None)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class PriceSpec(_Strict):
    input_per_m: float
    output_per_m: float
    read: date
    source: str


class PacingSpec(_Strict):
    requests_per_minute: int | None = None
    tokens_per_minute: int | None = None
    requests_per_day: int | None = None
    quota_group: str = ""
    day_timezone: str = "UTC"
    chars_per_token: float = agent.CHARS_PER_TOKEN


class Candidate(_Strict):
    label: str
    model: ModelConfig
    pacing: PacingSpec
    price: PriceSpec


class Reference(_Strict):
    id: str
    label: str
    run: Path


class Stage1(_Strict):
    questions: int
    seed: int


class Spec(_Strict):
    stage1: Stage1
    reference: Reference
    models: tuple[Candidate, ...]

    def candidate(self, model_id: str) -> Candidate:
        for c in self.models:
            if c.model.id == model_id:
                return c
        raise SystemExit(f"no model {model_id} in {SPEC.name}: {[c.model.id for c in self.models]}")


def load_spec() -> Spec:
    return Spec.model_validate(yaml.safe_load(SPEC.read_text()))


def stage_questions(spec: Spec, stage: int) -> list[int]:
    tuning = sorted(json.loads(SPLIT.read_text())["tuning"])
    if stage == 2:
        return tuning
    sample = random.Random(spec.stage1.seed).sample(tuning, spec.stage1.questions)  # noqa: S311
    return sorted(sample)


def run_dir(model_id: str, stage: int, run_id: str | None = None) -> Path:
    return RUNS / (run_id or f"{model_id}-s{stage}")


def model_config(bird: Config, model: ModelConfig) -> Config:
    return bird.model_copy(
        update={
            "models": (model,),
            "chain": (model.id,),
            "routing": ROUTING,
            "agent": DEFAULT_AGENT,
        }
    )


def harness(c: Candidate, config: Config, stage: int, spec: Spec) -> dict[str, Any]:
    return {
        "harness": "model comparison: one model, agent with default settings (ADR 0025)",
        "stage": stage,
        "stage1_seed": spec.stage1.seed,
        "label": c.label,
        "price": c.price.model_dump(mode="json"),
        "agent_settings": DEFAULT_AGENT.model_dump(),
        "routing": ROUTING.model_dump(),
        "prompt_template_sha256": context.template_sha256(),
        "chars_per_token": agent.CHARS_PER_TOKEN,
        "budget_chars": agent.budget_chars(c.model),
        "semantic_files_sha256": {
            s.name: files_sha256(config.semantic_dir, s.name) for s in config.data_sources
        },
    }


def answering_source_sha256() -> str:
    """The package's code hash without model_metrics.py, which only the report uses: a
    fix to a metric then doesn't stop a run of several days from resuming."""
    digest = hashlib.sha256()
    for path in sorted(SOURCE.rglob("*")):
        if path.suffix in {".py", ".sql"} and path.name != "model_metrics.py":
            digest.update(str(path.relative_to(SOURCE)).encode() + b"\0" + path.read_bytes())
    return digest.hexdigest()


def run(args: argparse.Namespace) -> None:
    spec = load_spec()
    c = spec.candidate(args.model)
    ids = stage_questions(spec, args.stage)
    if args.questions:
        wanted = sorted({int(x) for x in args.questions.split(",")})
        if not set(wanted) <= set(ids):
            sys.exit(f"not in stage {args.stage}: {sorted(set(wanted) - set(ids))}")
        ids = wanted
    config = model_config(bird_config(bird_tables()), c.model)
    try:
        layers = load_bird_layers(config)
    except (SchemaError, ConfigError, DatabaseUnavailable) as exc:
        sys.exit(f"error: {exc}")
    directory = run_dir(c.model.id, args.stage, args.run_id)
    records_path = directory / "records.jsonl"
    model = {
        "provider_model": c.model.model,
        "base_url": c.model.base_url,
    }
    identity = run_identity(
        ids, config, model | c.model.model_dump(), harness(c, config, args.stage, spec)
    )
    identity["split"] = f"tuning, stage {args.stage}"
    identity["source_sha256"] = answering_source_sha256()
    session = {
        "started_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "git_commit": git("rev-parse", "HEAD"),
        "git_dirty": bool(git("status", "--porcelain")),
        "run_on": str(date.today()),  # hosted models change; a run may span several days
        "pacing": c.pacing.model_dump(),  # timing only: may change between sessions
    }
    pacing = Pacing(**c.pacing.model_dump())
    stopped: str | None = None
    try:
        prepare_run(directory, identity, session)
        provider = PacedProvider(
            create_provider(c.model),
            c.model,
            pacing,
            QuotaLedger(RUNS / "quota.json"),
            directory / "calls.jsonl",
        )
        report = progress(len(ids), len(load_records(records_path)))
        with (
            PostgresAuditLog(config.audit.dsn()) as audit,
            connect(config.data_sources[0].dsn()) as gold,
        ):
            answers = chain_answers(
                config, Router(config, lambda _: provider), audit, layers, DEFAULT_AGENT
            )

            def answer(q: BirdQuestion) -> Any:
                provider.start_question(q.question_id)
                return answers(q)

            evaluate(load_questions(QUESTIONS, ids), answer, gold, records_path, on_record=report)
    except (RunStopped, AuditUnavailable, DatabaseUnavailable, ConfigError, ProviderError) as exc:
        stopped = f"{type(exc).__name__}: {exc}"
    except KeyboardInterrupt:
        stopped = "interrupted"
    if not records_path.exists():
        sys.exit(f"stopped before any question: {stopped}")
    summary = summarize(load_records(records_path).values(), ids)
    (directory / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps({k: summary[k] for k in ("finished", "correct", "execution_accuracy")}))
    if stopped:
        sys.exit(f"stopped: {stopped}. Run the same command again to resume.")


def read_log(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def collect(spec: Spec, stage: int) -> dict[str, Any]:
    """Every candidate's metrics over the stage's questions it has finished, the
    reference's over the same questions, and paired tests on the shared questions."""
    ids = stage_questions(spec, stage)
    rows: list[dict[str, Any]] = []
    ref_records = load_records(ROOT / spec.reference.run / "records.jsonl")
    for c in spec.models:
        directory = run_dir(c.model.id, stage)
        records = load_records(directory / "records.jsonl") if directory.exists() else {}
        done = [q for q in ids if q in records]
        row: dict[str, Any] = {
            "id": c.model.id,
            "label": c.label,
            "finished": len(done),
            "of": len(ids),
        }
        if done:
            price = Price(c.price.input_per_m, c.price.output_per_m)
            row["metrics"] = model_metrics(
                list(records.values()), done, read_log(directory / "calls.jsonl"), price
            )
            ref = [ref_records[q] for q in done]
            only_model = sum(
                records[q]["correct"] and not r["correct"] for q, r in zip(done, ref, strict=True)
            )
            only_ref = sum(
                r["correct"] and not records[q]["correct"] for q, r in zip(done, ref, strict=True)
            )
            row["against_reference"] = {
                "questions": len(done),
                "reference_correct": sum(r["correct"] for r in ref),
                "only_model": only_model,
                "only_reference": only_ref,
                "p_value": round(mcnemar_exact(only_model, only_ref), 4),
            }
        rows.append(row)
    reference = {
        "id": spec.reference.id,
        "label": spec.reference.label,
        "finished": len(ids),
        "of": len(ids),
        "metrics": model_metrics(list(ref_records.values()), ids, None, Price(0.0, 0.0)),
    }
    complete = [r for r in rows if r["finished"] == len(ids)]
    pairs = []
    for i, a in enumerate(complete):
        ra = load_records(run_dir(a["id"], stage) / "records.jsonl")
        for b in complete[i + 1 :]:
            rb = load_records(run_dir(b["id"], stage) / "records.jsonl")
            oa = sum(ra[q]["correct"] and not rb[q]["correct"] for q in ids)
            ob = sum(rb[q]["correct"] and not ra[q]["correct"] for q in ids)
            p = mcnemar_exact(oa, ob)
            pairs.append(
                {
                    "a": a["id"],
                    "b": b["id"],
                    "only_a": oa,
                    "only_b": ob,
                    "p_value": round(p, 4),
                    "verdict": "measured" if p < 0.05 else "no measurable difference",
                }
            )
    return {
        "stage": stage,
        "questions": ids,
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "source_sha256": source_sha256(),
        "reference": reference,
        "models": rows,
        "pairs": pairs,
    }


def report(args: argparse.Namespace) -> None:
    data = collect(load_spec(), args.stage)
    RUNS.mkdir(parents=True, exist_ok=True)
    base = RUNS / f"report-s{args.stage}"
    base.with_suffix(".json").write_text(json.dumps(data, indent=2) + "\n")
    base.with_suffix(".md").write_text(render_markdown(data))
    html = ROOT / ".local" / f"model-comparison-s{args.stage}.html"
    html.parent.mkdir(exist_ok=True)
    html.write_text(render_html(data))
    for path in (base.with_suffix(".json"), base.with_suffix(".md"), html):
        print(f"wrote {path.relative_to(ROOT)}")


# (key, label, unit, higher is better, how to read it from a metrics dict)
METRICS: tuple[tuple[str, str, str, bool, Any], ...] = (
    ("ex", "Execution accuracy", "%", True, lambda m: 100 * m["execution_accuracy"]),
    ("syntax", "Syntax success, final SQL", "%", True, lambda m: 100 * m["syntax_success"]),
    (
        "syntax1",
        "Syntax success, first attempt",
        "%",
        True,
        lambda m: 100 * m["syntax_success_first_attempt"],
    ),
    ("em", "Exact match", "%", True, lambda m: 100 * m["exact_match"]),
    (
        "lat",
        "Latency per question, mean",
        "s",
        False,
        lambda m: m["latency_s"]["per_question_mean"],
    ),
    ("p95", "Latency per question, p95", "s", False, lambda m: m["latency_s"]["per_question_p95"]),
    ("tin", "Input tokens per question", "", False, lambda m: m["tokens"]["input_mean"]),
    ("tout", "Output tokens per question", "", False, lambda m: m["tokens"]["output_mean"]),
    ("cost", "Cost per 150 questions, paid tier", "$", False, lambda m: m["cost_150_usd"]),
    (
        "retry",
        "Questions needing another attempt",
        "%",
        False,
        lambda m: 100 * m["needed_another_attempt"],
    ),
    (
        "tr",
        "Transport retries per 100 calls",
        "",
        False,
        lambda m: m["transport_retries_per_100_calls"],
    ),
)


def _rows(data: dict[str, Any]) -> list[dict[str, Any]]:
    """Finished candidates, then the reference: only runs over every stage question."""
    done = [r for r in data["models"] if r["finished"] == r["of"]]
    return [*done, data["reference"] | {"reference": True}]


def _fmt(value: float | None, unit: str) -> str:
    if value is None:
        return "-"
    if unit == "$":
        return f"${value:.2f}"
    if unit == "%":
        return f"{value:.1f}%"
    if unit == "s":
        return f"{value:.1f} s"
    return f"{value:,.0f}" if value >= 100 else f"{value:.1f}"


def render_markdown(data: dict[str, Any]) -> str:
    n = len(data["questions"])
    lines = [
        f"# Model comparison, stage {data['stage']} ({n} tuning questions)",
        "",
        f"Generated {data['generated_at']} by `scripts/compare_models.py report` (ADR 0025).",
        "",
        "## Progress",
        "",
        "| Model | Finished |",
        "|---|---|",
        *(f"| {r['label']} | {r['finished']} / {r['of']} |" for r in data["models"]),
        "",
        "## Metrics (runs over every question only)",
        "",
        "| Model | " + " | ".join(label for _, label, *_ in METRICS) + " |",
        "|---|" + "---|" * len(METRICS),
    ]
    for r in _rows(data):
        m = r["metrics"]
        name = r["label"] + (" (reference)" if r.get("reference") else "")
        cells = [_fmt(get(m), unit) for _, _, unit, _, get in METRICS]
        lines.append(f"| {name} | " + " | ".join(cells) + " |")
    lines += [
        "",
        "## Against the local reference, same questions (ADR 0018)",
        "",
        "| Model | Questions | Model correct | Reference correct | Only model | "
        "Only reference | p | Verdict |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in data["models"]:
        a = r.get("against_reference")
        if a:
            verdict = "measured" if a["p_value"] < 0.05 else "no measurable difference"
            lines.append(
                f"| {r['label']} | {a['questions']} | {r['metrics']['correct']} | "
                f"{a['reference_correct']} | {a['only_model']} | {a['only_reference']} | "
                f"{a['p_value']} | {verdict} |"
            )
    if data["pairs"]:
        lines += [
            "",
            "## Between candidates",
            "",
            "| A | B | Only A | Only B | p | Verdict |",
            "|---|---|---|---|---|---|",
        ]
        lines += [
            f"| {p['a']} | {p['b']} | {p['only_a']} | {p['only_b']} | {p['p_value']} | "
            f"{p['verdict']} |"
            for p in data["pairs"]
        ]
    lines += [
        "",
        "## Reading this",
        "",
        "- Free tiers: latency includes the provider's queueing and is measured without "
        "pacing waits. Cost is estimated at each model's paid list price; the runs cost "
        "nothing.",
        "- Groq's free plan caps a call at 8,000 tokens, so its prompts had a smaller "
        "budget (14,880 characters against 35,840): a handicap of the free tier.",
        "- Tokens are counted by each provider's tokenizer, so they compare only roughly. "
        "Some providers leave thinking tokens out of the output count (Gemma 4 on the "
        "Gemini API did), so cost can be too low for reasoning models.",
        "- Exact match is strict: different but correct SQL never matches.",
        f"- With {n} questions, accuracy differences are rarely measurable (ADR 0018).",
        "",
    ]
    return "\n".join(lines)


def _chart(
    key: str, label: str, unit: str, higher: bool, get: Any, rows: list[dict[str, Any]]
) -> str:
    values = [(r, get(r["metrics"])) for r in rows]
    values = [(r, v) for r, v in values if v is not None]
    if not values:
        return ""
    values.sort(key=lambda rv: -rv[1] if higher else rv[1])
    top = max(v for _, v in values) or 1.0
    label_w, bar_w, row_h, bar_h = 230, 300, 30, 18
    height = row_h * len(values) + 8
    parts = []
    for i, (r, v) in enumerate(values):
        y = 4 + i * row_h
        w = max(2.0, bar_w * v / top)
        cls = "ref" if r.get("reference") else "cand"
        name = r["label"] + (" (reference)" if r.get("reference") else "")
        tip = f"{name}: {_fmt(v, unit)}"
        parts.append(
            f'<g class="bar {cls}" tabindex="0"><title>{_esc(tip)}</title>'
            f'<text class="name" x="{label_w - 8}" y="{y + bar_h - 4}" text-anchor="end">'
            f"{_esc(name)}</text>"
            f'<rect x="{label_w}" y="{y}" width="{w:.1f}" height="{bar_h}" rx="4"/>'
            f'<rect x="{label_w}" y="{y}" width="{min(w, 4):.1f}" height="{bar_h}"/>'
            f'<text class="val" x="{label_w + w + 6:.1f}" y="{y + bar_h - 4}">'
            f"{_fmt(v, unit)}</text></g>"
        )
    better = "higher is better" if higher else "lower is better"
    return (
        f"<figure><figcaption><b>{_esc(label)}</b> <span>{better}</span></figcaption>"
        f'<svg viewBox="0 0 {label_w + bar_w + 80} {height}" role="img" '
        f'aria-label="{_esc(label)}"><line class="base" x1="{label_w}" x2="{label_w}" y1="0" '
        f'y2="{height}"/>{"".join(parts)}</svg></figure>'
    )


def _esc(text: str) -> str:
    return (
        text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
    )


def render_html(data: dict[str, Any]) -> str:
    rows = _rows(data)
    charts = "".join(_chart(*metric, rows) for metric in METRICS)
    table = render_markdown(data)
    progress_rows = "".join(
        f"<tr><td>{_esc(r['label'])}</td><td>{r['finished']} / {r['of']}</td></tr>"
        for r in data["models"]
    )
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<title>Model comparison, stage {data["stage"]}</title>
<style>
  :root {{ --surface:#ffffff; --ink:#191919; --mute:#666666; --line:#e3e3e3;
          --cand:#257de0; --ref:#f47230; }}
  @media (prefers-color-scheme: dark) {{
    :root {{ --surface:#191919; --ink:#efefef; --mute:#9c9c9c; --line:#383838;
            --cand:#338ced; --ref:#e76624; }} }}
  body {{ font: 14px/1.5 system-ui, -apple-system, sans-serif; background: var(--surface);
          color: var(--ink); max-width: 1180px; margin: 28px auto; padding: 0 20px; }}
  h1 {{ font-size: 21px; margin: 0 0 4px; }} h2 {{ font-size: 16px; margin: 28px 0 8px; }}
  .sub, figcaption span, .note {{ color: var(--mute); }}
  .legend span {{ display: inline-flex; align-items: center; gap: 6px; margin-right: 18px; }}
  .legend i {{ width: 12px; height: 12px; border-radius: 3px; display: inline-block; }}
  .grid {{ display: grid; gap: 8px 28px;
           grid-template-columns: repeat(auto-fill, minmax(520px, 1fr)); }}
  figure {{ margin: 0; }} figcaption {{ margin: 12px 0 4px; }}
  svg {{ width: 100%; height: auto; font-size: 12px; }}
  .name, .val {{ fill: var(--ink); }} .base {{ stroke: var(--line); stroke-width: 1; }}
  .cand rect {{ fill: var(--cand); }} .ref rect {{ fill: var(--ref); }}
  .bar:hover rect, .bar:focus rect {{ opacity: .8; }} .bar:focus {{ outline: none; }}
  table {{ border-collapse: collapse; font-size: 13px; }}
  td, th {{ border-bottom: 1px solid var(--line); padding: 4px 10px 4px 0; text-align: left; }}
  pre {{ white-space: pre-wrap; font-size: 12px; border: 1px solid var(--line); padding: 10px;
         border-radius: 6px; overflow-x: auto; }}
</style></head><body>
<h1>Model comparison, stage {data["stage"]}: {len(data["questions"])} tuning questions</h1>
<p class="sub">Generated {data["generated_at"]} from the run records (ADR 0025). Only runs that
finished every question are charted.</p>
<p class="legend"><span><i style="background:var(--cand)"></i>Candidate (free tier)</span>
<span><i style="background:var(--ref)"></i>Local Qwen2.5-Coder 7B (reference)</span></p>
<h2>Progress</h2><table><tr><th>Model</th><th>Finished</th></tr>{progress_rows}</table>
<h2>Metrics</h2><div class="grid">{charts}</div>
<h2>Table view and tests</h2><pre>{_esc(table)}</pre>
</body></html>
"""


def main() -> None:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    r = sub.add_parser("run")
    r.add_argument("model")
    r.add_argument("--stage", type=int, choices=(1, 2), default=1)
    r.add_argument("--questions", help="a subset of the stage's questions, for a smoke run")
    r.add_argument("--run-id", help="default: <model>-s<stage>")
    p = sub.add_parser("report")
    p.add_argument("--stage", type=int, choices=(1, 2), default=1)
    args = parser.parse_args()
    if args.command == "run":
        if args.questions and not args.run_id:
            sys.exit(
                "--questions needs its own --run-id, so a smoke run never mixes with the real one"
            )
        run(args)
    else:
        report(args)


if __name__ == "__main__":
    main()
