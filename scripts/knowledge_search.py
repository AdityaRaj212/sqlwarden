"""The M10 search test: keyword search against embeddings and hybrid search (ADR 0032).

For each tuning question with a hint, does the search return that hint from its database's
knowledge file (scripts/bird_knowledge.py)? Rules: sqlwarden.evaluation.knowledge_search.
No SQL model is called. Embeddings come from OpenAI-compatible endpoints (ADR 0036, 0039):
Gemini's own with the free key, or OpenRouter's with the paid key. BIRD is public, so its
policy allows `may_train` models. Each model brings two challengers, embeddings and hybrid.
Vectors are cached in data/bird/semantic/knowledge.vectors.json, keyed by model and text,
so a rerun makes no calls.

Output: runs/m10/knowledge-search.json (or --out), with every question's rank of its hint
under each method, and a summary printed.

Usage: uv run python scripts/knowledge_search.py [--model ID ...] [--out PATH]
Needs the key of each model's endpoint (see MODELS).
"""

import argparse
import json
import os
import sys
import time
from pathlib import Path

from sqlwarden.embeddings import Embedder, EmbeddingError, VectorCache
from sqlwarden.evaluation.dataset import load_questions
from sqlwarden.evaluation.hints import hint_of
from sqlwarden.evaluation.knowledge_search import (
    FALSE_WIN,
    K_CHOICES,
    choose_k,
    decide,
    embedding_ranking,
    hit_rates,
    hits_at,
    keyword_ranking,
    rrf,
)
from sqlwarden.knowledge import KeywordIndex, load_knowledge

ROOT = Path(__file__).resolve().parent.parent
QUESTIONS = ROOT / "data" / "bird" / "mini_dev_postgresql.jsonl"
SEMANTIC_DIR = ROOT / "data" / "bird" / "semantic"
SPLIT = ROOT / "data" / "splits" / "bird_mini_dev_postgresql.json"
CACHE = SEMANTIC_DIR / "knowledge.vectors.json"
OUT = ROOT / "runs" / "m10" / "knowledge-search.json"

GEMINI = "https://generativelanguage.googleapis.com/v1beta/openai"
OPENROUTER = "https://openrouter.ai/api/v1"
# model -> (base URL, environment variable with the key). ADR 0039: Google refuses
# gemini-embedding-2 on both Gemini keys, so it is tried through OpenRouter.
MODELS = {
    "gemini-embedding-001": (GEMINI, "GEMINI_API_KEY_FREE"),
    "qwen/qwen3-embedding-8b": (OPENROUTER, "OPEN_ROUTER_API_KEY_PAID"),
    "google/gemini-embedding-2": (OPENROUTER, "OPEN_ROUTER_API_KEY_PAID"),
}


def embed_patiently(embedder: Embedder, texts: list[str], tries: int = 10) -> list[list[float]]:
    """The free tier allows about 100 texts a minute: on a rate limit, wait and go on.
    Finished batches are cached, so each retry sends only what is left."""
    for _ in range(tries - 1):
        try:
            return embedder.embed(texts)
        except EmbeddingError as exc:
            if "HTTP 429" not in str(exc):
                raise
            print("rate limited; waiting 65 s", file=sys.stderr)
            time.sleep(65)
    return embedder.embed(texts)


def rank_of(target: int, ranking: list[int]) -> int | None:
    return ranking.index(target) + 1 if target in ranking else None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--model", action="append", choices=sorted(MODELS), help="repeat for several models"
    )
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args()
    models: list[str] = args.model or ["gemini-embedding-001"]
    out: Path = args.out.resolve()

    tuning = set(json.loads(SPLIT.read_text())["tuning"])
    cases = [q for q in load_questions(QUESTIONS, sorted(tuning)) if hint_of(q) is not None]
    entries = {db: load_knowledge(SEMANTIC_DIR, db) for db in sorted({q.db_id for q in cases})}
    if not all(entries.values()):
        sys.exit("no knowledge files: run scripts/bird_knowledge.py first")
    targets: dict[int, int] = {}
    for q in cases:
        texts = [e.text for e in entries[q.db_id]]
        hint = hint_of(q) or ""  # every case has one: see `cases`
        targets[q.question_id] = texts.index(hint)  # every hint is in its file

    indexes = {db: KeywordIndex(e) for db, e in entries.items()}
    keyword = {q.question_id: keyword_ranking(indexes[q.db_id], q.question) for q in cases}

    cache = VectorCache(CACHE)
    methods: dict[str, dict[int, list[int]]] = {"keyword": keyword}
    for model in models:
        url, key_env = MODELS[model]
        key = os.environ.get(key_env)
        if not key:
            sys.exit(f"{key_env} is not set")
        embedder = Embedder(url, model, key, cache, batch_size=20)
        try:
            entry_vectors = {
                db: embed_patiently(embedder, [f"{x.heading}\n{x.text}" for x in e])
                for db, e in entries.items()
            }
            question_vectors = dict(
                zip(
                    [q.question_id for q in cases],
                    embed_patiently(embedder, [q.question for q in cases]),
                    strict=True,
                )
            )
        except EmbeddingError as exc:
            sys.exit(f"embedding failed: {exc}")
        meaning = {
            q.question_id: embedding_ranking(
                question_vectors[q.question_id], entry_vectors[q.db_id]
            )
            for q in cases
        }
        # One model keeps the first round's names; several are told apart by model.
        suffix = f":{model}" if len(models) > 1 else ""
        methods[f"embeddings{suffix}"] = meaning
        methods[f"hybrid{suffix}"] = {
            q.question_id: rrf(keyword[q.question_id], meaning[q.question_id]) for q in cases
        }

    rates = {name: hit_rates(r, targets) for name, r in methods.items()}
    k = choose_k(rates["keyword"])
    at_k = {name: hits_at(r, targets, k) for name, r in methods.items()}
    decision = decide(at_k["keyword"], {n: f for n, f in at_k.items() if n != "keyword"})

    result = {
        "questions": len(cases),
        "embedding_models": models,
        "alpha": FALSE_WIN / (len(methods) - 1),
        "hit_rate": {name: {str(kk): r for kk, r in v.items()} for name, v in rates.items()},
        "k": k,
        "hits_at_k": {"keyword": decision.keyword_hits}
        | {n: c.hits for n, c in decision.challengers.items()},
        "against_keyword": {
            n: {
                "only_keyword": c.only_keyword,
                "only_challenger": c.only_challenger,
                "p": c.p,
                "wins": c.wins,
            }
            for n, c in decision.challengers.items()
        },
        "winner": decision.winner,
        "cases": [
            {
                "question_id": q.question_id,
                "db_id": q.db_id,
                "entries": len(entries[q.db_id]),
                "rank": {
                    n: rank_of(targets[q.question_id], r[q.question_id]) for n, r in methods.items()
                },
            }
            for q in cases
        ],
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=2) + "\n")

    width = max(map(len, methods))
    print(f"{len(cases)} tuning questions with a hint\n")
    print("hit rate".ljust(width) + "  " + "  ".join(f"k={kk} " for kk in K_CHOICES))
    for name, v in rates.items():
        print(f"{name:<{width}}  " + "  ".join(f"{v[kk]:.3f}" for kk in K_CHOICES))
    print(f"\nk = {k}; hits at k: {result['hits_at_k']}")
    for n, c in decision.challengers.items():
        counts = f"{c.only_challenger} only {n}, {c.only_keyword} only keyword"
        print(f"{n} vs keyword: {counts}, p = {c.p:.4f}")
    print(f"threshold: p < {result['alpha']:.4f}\nwinner: {decision.winner}\n{out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
