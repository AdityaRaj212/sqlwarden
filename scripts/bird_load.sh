#!/usr/bin/env bash
# Load the BIRD Mini-Dev PostgreSQL dump into the local container as database "bird",
# the name the official scorer uses. Run scripts/bird_fetch.py first.
#
# - Ownership: the dump assigns every object to the dump author's role. That is
#   rewritten to bird_owner, a role that cannot log in, so neither sqlwarden's
#   read-only role nor the superuser owns the data.
# - One transaction with ON_ERROR_STOP: a failed load leaves no half-loaded database.
# - Time zone: the dump's timestamps (all in codebase_community) carry a +08 offset, the
#   dump author's zone; SQLite stores the same values as plain local times. The database
#   time zone is set to Asia/Shanghai (UTC+8, no daylight saving since 1991) so casts,
#   date literals and EXTRACT give the dataset's intended values. In UTC, questions 132
#   and 134 give different answers (docs/verification.md).
#
# Usage: scripts/bird_load.sh [--reload]
set -euo pipefail
cd "$(dirname "$0")/.."

DUMP=data/bird/minidev/MINIDEV_postgresql/BIRD_dev.sql
[[ -f "$DUMP" ]] || { echo "missing $DUMP; run: uv run python scripts/bird_fetch.py" >&2; exit 1; }

psql_admin() {
  docker compose exec -T postgres psql -U postgres -v ON_ERROR_STOP=1 --quiet --no-psqlrc "$@"
}

exists=$(psql_admin -d sqlwarden -Atc "SELECT count(*) FROM pg_database WHERE datname = 'bird'")
if [[ "$exists" == "1" ]]; then
  if [[ "${1:-}" != "--reload" ]]; then
    echo "database bird already exists; use --reload to drop and load it again"
    exit 0
  fi
  psql_admin -d sqlwarden -c "DROP DATABASE bird"
fi

psql_admin -d sqlwarden <<'SQL'
DO $$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'bird_owner') THEN
    CREATE ROLE bird_owner NOLOGIN;
  END IF;
END $$;
CREATE DATABASE bird OWNER bird_owner;
ALTER DATABASE bird SET timezone TO 'Asia/Shanghai';
SQL

echo "loading $DUMP (about 1 GB)"
sed -E 's/ OWNER TO xiaolongli;$/ OWNER TO bird_owner;/' "$DUMP" \
  | psql_admin -d bird --single-transaction >/dev/null
psql_admin -d bird -c "ANALYZE"
echo "loaded"
