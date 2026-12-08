"""Download BIRD Mini-Dev (PostgreSQL) into data/bird/ at pinned versions.

Every file is checked against a pinned SHA-256, so a changed upstream file fails loudly
instead of silently changing results. Files already present with the right hash are
not downloaded again.

Sources (see docs/verification.md):
- Questions, gold SQL and the official baseline prompts: the Hugging Face dataset
  birdsql/bird_mini_dev at a pinned commit (release "Mini-Dev 1024", 2026-10-27).
- The PostgreSQL database dump and column descriptions: the official minidev.zip, which
  was last changed in June 2024. Only the members listed below are extracted.
- With --sqlite, also the SQLite gold SQL (same commit) and the original SQLite databases
  from the same zip, about 1.6 GB more. They are only needed by
  scripts/bird_compare_dialects.py, which checks every PostgreSQL gold answer against them.
- With --official-eval, the official execution-accuracy scorer from the bird-bench/mini_dev
  GitHub repository, at the last commit that changed evaluation/. Only
  scripts/official_scorer_check.py runs it, in a separate environment. The repository
  declares no license, so the files are only downloaded, never committed.

The data is licensed CC BY-SA 4.0 and is not committed to this repository.

Usage: uv run python scripts/bird_fetch.py [--sqlite] [--official-eval]
"""

import hashlib
import sys
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / "data" / "bird"

HF_REVISION = "5b256b5a9c17478f06ed6912612e9a14d17065c8"
HF_BASE = f"https://huggingface.co/datasets/birdsql/bird_mini_dev/resolve/{HF_REVISION}/"
ZIP_URL = "https://bird-bench.oss-cn-beijing.aliyuncs.com/minidev.zip"


@dataclass(frozen=True)
class Source:
    name: str
    url: str
    sha256: str


SOURCES = [
    Source(
        "mini_dev_postgresql.jsonl",
        HF_BASE + "data/mini_dev_postgresql.jsonl",
        "ff8b561724d8e643bc906434e9e612cc43a782a385764f1c288ffe82c73cbc2c",
    ),
    Source(
        "manifest.json",
        HF_BASE + "data/manifest.json",
        "66ddb0e39e4ee6a443abff8e8f915674ec1602a36e9f1c763f4750414bcf4611",
    ),
    Source(
        "baseline_mini_dev_postgresql.jsonl",
        HF_BASE + "baseline_inference/mini_dev_postgresql.jsonl",
        "f745c324fe3ddc6d1f683d9713e9afe480addf59d71e413dfbccc1333eb11dab",
    ),
    Source(
        "baseline_prompt_template.txt",
        HF_BASE + "baseline_inference/prompt_template.txt",
        "62b75a140957583fb04f9cfa8962f704332f3e3cb437ddd2784783e9ee7b176a",
    ),
    Source(
        "baseline_schema_postgresql.json",
        HF_BASE + "baseline_inference/schemas/postgresql.json",
        "32b57c6e29601c6b6da629f38472c63b057279a14c4bb2678a20d4663a1d0799",
    ),
    Source(
        "minidev.zip",
        ZIP_URL,
        "cc48ba16838204e4e214512030cb572eeb5f7bcdd999bae4b9b6ff12ec13b92f",
    ),
]

# Hash as listed in the pinned manifest.json.
SQLITE_QUESTIONS = Source(
    "mini_dev_sqlite.jsonl",
    HF_BASE + "data/mini_dev_sqlite.jsonl",
    "926af2a0d1b47e5d0d15a7aa8a34d4721007f4550a881555b6a89496b54a2606",
)

OFFICIAL_EVAL_COMMIT = "f9d2750c9b53639820c9d47f6d7a5e5025c780ab"  # 2025-09-19
OFFICIAL_EVAL_BASE = (
    f"https://raw.githubusercontent.com/bird-bench/mini_dev/{OFFICIAL_EVAL_COMMIT}/evaluation/"
)
OFFICIAL_EVAL = [
    Source(
        "official_eval/evaluation_ex.py",
        OFFICIAL_EVAL_BASE + "evaluation_ex.py",
        "da1bbcd4530be83692d7c650c814ea9704bb710d0c953eb75d02ccb38233cf89",
    ),
    Source(
        "official_eval/evaluation_utils.py",
        OFFICIAL_EVAL_BASE + "evaluation_utils.py",
        "f6943d249caac5aeaef9bce21d43dbf29dcef85a0c965a76df032a9542f308bf",
    ),
]

POSTGRESQL_DUMP = "minidev/MINIDEV_postgresql/BIRD_dev.sql"
TABLES_FILE = "minidev/MINIDEV/dev_tables.json"


def wanted(member: str, sqlite: bool) -> bool:
    """The PostgreSQL dump, the table metadata and the column descriptions.

    The SQLite databases only with --sqlite. The MySQL dump is never needed.
    """
    in_databases = member.startswith("minidev/MINIDEV/dev_databases/")
    return (
        member in (POSTGRESQL_DUMP, TABLES_FILE)
        or (in_databases and "/database_description/" in member)
        or (sqlite and in_databases and member.endswith(".sqlite"))
    )


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def fetch(source: Source) -> None:
    target = DATA_DIR / source.name
    if target.exists() and sha256_of(target) == source.sha256:
        print(f"ok        {source.name}")
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(target.suffix + ".part")
    print(f"download  {source.name}")
    # Fixed https URLs from this file, not user input.
    with urllib.request.urlopen(source.url, timeout=60) as response, partial.open("wb") as out:  # noqa: S310
        while chunk := response.read(1 << 20):
            out.write(chunk)
    actual = sha256_of(partial)
    if actual != source.sha256:
        partial.unlink()
        sys.exit(f"hash mismatch for {source.name}: expected {source.sha256}, got {actual}")
    partial.replace(target)


def extract(sqlite: bool) -> None:
    with zipfile.ZipFile(DATA_DIR / "minidev.zip") as archive:
        for member in archive.infolist():
            if member.is_dir() or not wanted(member.filename, sqlite):
                continue
            target = DATA_DIR / member.filename
            if target.exists() and target.stat().st_size == member.file_size:
                continue
            # zipfile.extract strips absolute paths and ".." components.
            archive.extract(member, DATA_DIR)
    print(f"extracted {DATA_DIR / 'minidev'}")


def main() -> None:
    sqlite = "--sqlite" in sys.argv[1:]
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    sources = [*SOURCES, SQLITE_QUESTIONS] if sqlite else list(SOURCES)
    if "--official-eval" in sys.argv[1:]:
        sources += OFFICIAL_EVAL
    for source in sources:
        fetch(source)
    extract(sqlite)


if __name__ == "__main__":
    main()
