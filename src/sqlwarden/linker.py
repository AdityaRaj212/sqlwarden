"""Schema linking: which tables the SQL prompt shows (design 4.1, ADR 0012).

The model gets the list of tables and their column names (sqlwarden.context) and
replies with a JSON array of table names. This module reads that reply:

- Names match the semantic layer's tables exactly, or else ignoring case.
- Tables needed to connect the chosen ones through foreign keys are added: for each
  pair, the tables on a shortest path between them. Keys come from the catalog and
  from the overrides file.
- If the reply is empty, unreadable, or names a table that does not exist, the whole
  schema is used instead (the fallback), and the reason is recorded.

Linking only narrows what the prompt shows. The allowlist still accepts every table of
the data source, so a linking mistake costs accuracy, never safety.
"""

import json
import re
from collections import deque
from dataclasses import dataclass
from itertools import combinations
from typing import Literal

from sqlwarden.semantic import SemanticLayer

type Fallback = Literal["empty", "unknown_tables", "unreadable"]

_ARRAY = re.compile(r"\[.*?\]", re.S)


@dataclass(frozen=True)
class LinkResult:
    tables: tuple[str, ...]  # for the SQL prompt, in the layer's order
    chosen: tuple[str, ...]  # named by the model
    added: tuple[str, ...]  # added to connect them through keys
    fallback: Fallback | None  # why the whole schema is used instead


def link(reply: str, layer: SemanticLayer) -> LinkResult:
    names = _read_names(reply)
    if names is None:
        return _fallback(layer, "unreadable")
    if not names:
        return _fallback(layer, "empty")
    exact = set(layer.tables)
    folded = {t.lower(): t for t in layer.tables}
    chosen: set[str] = set()
    for name in names:
        match = name if name in exact else folded.get(name.lower())
        if match is None:
            return _fallback(layer, "unknown_tables")
        chosen.add(match)
    added = _connecting_tables(layer, chosen) - chosen
    order = list(layer.tables)
    return LinkResult(
        tables=tuple(t for t in order if t in chosen | added),
        chosen=tuple(t for t in order if t in chosen),
        added=tuple(t for t in order if t in added),
        fallback=None,
    )


def _read_names(reply: str) -> list[str] | None:
    match = _ARRAY.search(reply)
    if match is None:
        return None
    try:
        value = json.loads(match.group(0))
    except json.JSONDecodeError:
        return None
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        return None
    return [v.strip() for v in value if v.strip()]


def _connecting_tables(layer: SemanticLayer, chosen: set[str]) -> set[str]:
    graph: dict[str, set[str]] = {t: set() for t in layer.tables}
    for table in layer.tables.values():
        for key in table.foreign_keys:
            graph[table.name].add(key.references.table)
            graph[key.references.table].add(table.name)
    found = set(chosen)
    order = list(layer.tables)
    for a, b in combinations(sorted(chosen, key=order.index), 2):
        found |= set(_shortest_path(graph, a, b, order))
    return found


def _shortest_path(graph: dict[str, set[str]], start: str, end: str, order: list[str]) -> list[str]:
    """Breadth-first, neighbours in the layer's order, so the result is deterministic."""
    previous: dict[str, str | None] = {start: None}
    queue = deque([start])
    while queue:
        node = queue.popleft()
        if node == end:
            path: list[str] = []
            step: str | None = node
            while step is not None:
                path.append(step)
                step = previous[step]
            return path
        for neighbour in sorted(graph[node], key=order.index):
            if neighbour not in previous:
                previous[neighbour] = node
                queue.append(neighbour)
    return []  # not connected: nothing to add


def _fallback(layer: SemanticLayer, reason: Fallback) -> LinkResult:
    return LinkResult(tuple(layer.tables), (), (), reason)
