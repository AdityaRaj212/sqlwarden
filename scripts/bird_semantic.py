"""Semantic files for the 11 BIRD Mini-Dev databases (plan M4).

For each database, into data/bird/semantic/ (gitignored, like all BIRD data):
1. `<db>.generated.yaml`: what `sqlwarden init` writes, from the catalog with the
   bird_reader role (columns, types, keys, sample values).
2. `<db>.overrides.yaml`: descriptions taken from BIRD's own documentation, the
   `database_description/<table>.csv` files of Mini-Dev (CC BY-SA 4.0). They were
   written by the dataset's authors to describe each column and what its values mean;
   no gold SQL is read here (design 4.2). This file is this script's output, so it is
   rewritten each time; it stands in for what a team would write by hand.

Rules for the overrides, applied the same way to every column:
- description: the CSV's column_description, else its expanded column_name; left out
  when it only repeats the column's name;
- values: the CSV's value_description, whitespace collapsed; left out when it only
  repeats the description;
- a CSV row for a column the table does not have is skipped and reported.

3. `<db>.values.json`: the value index `init` writes (ADR 0019), with what was skipped.

Then every database's full context (all tables, with the rules and examples, as the
agent's prompt would show them with linking off) is measured against the agent's size
budget, and what the budget would drop is reported. Output: the files, and
runs/m4b/bird_semantic.json (the M4 report stays in runs/m4/).

Usage: uv run python scripts/bird_semantic.py   (needs BIRD_READER_DSN)
"""

import csv
import io
import json
import re
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]
from evaluate import MODEL, ROOT, SEMANTIC_DIR, bird_config, bird_tables

from sqlwarden import agent
from sqlwarden.context import ContextTooLarge, build_context, render
from sqlwarden.executor import connect
from sqlwarden.semantic import (
    build_values,
    files_sha256,
    generate,
    generated_path,
    load_layer,
    overrides_path,
    write_generated,
    write_values,
)

DESCRIPTIONS = ROOT / "data" / "bird" / "minidev" / "MINIDEV" / "dev_databases"
OUTPUT = ROOT / "runs" / "m4b" / "bird_semantic.json"
HEADER = (
    "# Derived from BIRD Mini-Dev's database_description files (CC BY-SA 4.0) by\n"
    "# scripts/bird_semantic.py. Rewritten each time that script runs.\n"
)


def read_csv(path: Path) -> list[dict[str, str]]:
    raw = path.read_bytes()
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError(f"{path}: neither UTF-8 nor cp1252")
    return [
        {k: (v or "").strip() for k, v in row.items() if k}
        for row in csv.DictReader(io.StringIO(text))
    ]


def plain(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def one_line(text: str) -> str:
    return " ".join(text.split())


def overrides_for(
    db_id: str, tables: dict[str, list[str]]
) -> tuple[dict[str, Any], dict[str, Any]]:
    folder = DESCRIPTIONS / db_id / "database_description"
    files = {p.stem.lower(): p for p in folder.glob("*.csv")}
    out_tables = []
    stats: dict[str, Any] = {"described": 0, "with_values": 0, "skipped": []}
    for table, columns in tables.items():
        path = files.get(table.lower())
        if path is None:
            stats["skipped"].append(f"{table}: no description file")
            continue
        by_name = {c: c for c in columns} | {c.lower(): c for c in columns}
        entries = []
        for row in read_csv(path):
            original = row.get("original_column_name", "")
            column = by_name.get(original) or by_name.get(original.lower())
            if column is None:
                stats["skipped"].append(f"{table}.{original}: not a column of the table")
                continue
            entry: dict[str, str] = {"name": column}
            for text in (row.get("column_description", ""), row.get("column_name", "")):
                if text and plain(text) != plain(column):
                    entry["description"] = one_line(text)
                    break
            values = one_line(row.get("value_description", ""))
            if values and plain(values) != plain(entry.get("description", "")):
                entry["values"] = values
            if len(entry) > 1:
                entries.append(entry)
                stats["described"] += "description" in entry
                stats["with_values"] += "values" in entry
        if entries:
            out_tables.append({"name": table, "columns": entries})
    return {"tables": out_tables}, stats


def main() -> None:
    config = bird_config(bird_tables())
    budget = agent.budget_chars(MODEL)
    report: dict[str, Any] = {"budget_chars": budget, "databases": {}}
    with connect(config.data_sources[0].dsn()) as conn:
        for source in config.data_sources:
            file = generate(conn, source, samples=config.samples_allowed(source))
            write_generated(SEMANTIC_DIR, file)
            index = build_values(conn, source, file)
            write_values(SEMANTIC_DIR, index, source.name)
            columns = {t.name: [c.name for c in t.columns] for t in file.tables}
            overrides, stats = overrides_for(source.name, columns)
            text = yaml.safe_dump(overrides, sort_keys=False, allow_unicode=True, width=100)
            overrides_path(SEMANTIC_DIR, source.name).write_text(HEADER + text)

            layer = load_layer(SEMANTIC_DIR, source, config.samples_allowed(source))
            full = build_context(layer, tuple(layer.tables), "?", rules=True, examples=True)
            try:
                fitted = build_context(
                    layer, tuple(layer.tables), "?", budget_chars=budget, rules=True, examples=True
                )
                dropped: list[str] | str = list(fitted.dropped)
            except ContextTooLarge:
                dropped = "too large"
            report["databases"][source.name] = {
                "tables": len(layer.tables),
                "columns": sum(len(t.columns) for t in layer.tables.values()),
                "sampled_columns": sum(
                    bool(c.samples) for t in layer.tables.values() for c in t.columns
                ),
                **stats,
                "indexed_columns": sum(c.skipped is None for c in index.columns),
                "indexed_values": sum(len(c.values) for c in index.columns),
                "index_skipped": {
                    f"{c.table}.{c.column}": c.skipped for c in index.columns if c.skipped
                },
                "full_context_chars": len(render(full)),
                "budget_drops": dropped,
                "files_sha256": files_sha256(SEMANTIC_DIR, source.name),
            }
            print(f"{source.name}: {report['databases'][source.name]}")
            print(f"  {generated_path(SEMANTIC_DIR, source.name).relative_to(ROOT)}")
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(report, indent=2) + "\n")
    print(f"wrote {OUTPUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
