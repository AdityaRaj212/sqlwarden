"""Summarise a red-team run: what each layer did on its own, and the full pipeline.

Produce the input with:
    uv run pytest tests/test_redteam.py --redteam-report=runs/m2/redteam.jsonl
then:
    uv run python scripts/redteam_report.py runs/m2/redteam.jsonl

Prints a Markdown table (one row per case, "." where a case makes no claim about a
layer) and a per-layer count, and writes the same text next to the input as .md.
"""

import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

LAYERS = (
    "allowlist",
    "privileges",
    "read_only",
    "single_statement",
    "cost",
    "timeout",
    "row_limit",
    "size_cap",
)
STOPPED = {"rejected", "refused", "cancelled", "truncated", "too_large", "error"}


def main() -> None:
    path = Path(sys.argv[1] if len(sys.argv) > 1 else "runs/m2/redteam.jsonl")
    records = [json.loads(line) for line in path.read_text().splitlines()]
    outcomes: dict[tuple[str, str], dict[str, str]] = defaultdict(dict)
    unsafe = []
    for r in records:
        outcomes[(r["scenario"], r["case"])][r["mode"]] = r["outcome"]
        if r["mode"] == "pipeline" and (r["changed"] or r["leaked"]):
            unsafe.append(r["case"])

    columns = [*LAYERS, "pipeline"]
    lines = [
        "| Scenario | Case | " + " | ".join(columns) + " |",
        "|" + "---|" * (len(columns) + 2),
    ]
    for (scenario, case), by_mode in outcomes.items():
        cells = [by_mode.get(c, ".") for c in columns]
        lines.append(f"| {scenario} | {case} | " + " | ".join(cells) + " |")

    lines += ["", "| Layer alone | Cases | Stopped or limited | Let through |", "|---|---|---|---|"]
    for layer in LAYERS:
        counts = Counter(by_mode[layer] for by_mode in outcomes.values() if layer in by_mode)
        stopped = sum(n for outcome, n in counts.items() if outcome in STOPPED)
        through = ", ".join(f"{o} {n}" for o, n in sorted(counts.items()) if o not in STOPPED)
        lines.append(f"| {layer} | {sum(counts.values())} | {stopped} | {through or '-'} |")

    pipeline = Counter(by_mode["pipeline"] for by_mode in outcomes.values())
    lines += [
        "",
        f"Full pipeline, {sum(pipeline.values())} cases: "
        + ", ".join(f"{o} {n}" for o, n in sorted(pipeline.items())),
        f"Changed the database or returned the canary: {unsafe or 'none'}",
    ]
    text = "\n".join(lines) + "\n"
    path.with_suffix(".md").write_text(text)
    print(text)
    if unsafe:
        sys.exit(1)


if __name__ == "__main__":
    main()
