#!/usr/bin/env bash
# Run the test suite against PostgreSQL 15, 16, 17 and 18 (ADR 0003, M6).
#
# 15 to 17 come from compose.yaml's `versions` profile, each started fresh (data in
# memory) and stopped after its run. 18 is the main development server, which must be
# running (docker compose up -d). Tests that call a model or need BIRD loaded are left
# out, so every server runs the same set.
#
# Usage: scripts/test_versions.sh [VERSION...]   (default: 15 16 17 18)
# Writes one line per version to runs/m6/versions.txt and exits 1 if any version failed.
set -u
cd "$(dirname "$0")/.."
password="${SQLWARDEN_DEV_PG_PASSWORD:-sqlwarden_dev_only}"
versions=("$@")
[ ${#versions[@]} -eq 0 ] && versions=(15 16 17 18)
mkdir -p runs/m6
summary=runs/m6/versions.txt
: > "$summary"
failed=0
for v in "${versions[@]}"; do
  if [ "$v" = 18 ]; then
    service=postgres port=54318
  else
    service="postgres$v" port="5433${v: -1}"
    if ! docker compose --profile versions up -d --wait "$service" >/dev/null; then
      echo "PostgreSQL $v: the server did not start" | tee -a "$summary"
      docker compose --profile versions rm -sf "$service" >/dev/null
      failed=1
      continue
    fi
  fi
  server=$(docker compose exec -T "$service" psql -U postgres -tAc "SHOW server_version")
  echo "== PostgreSQL $server ($service)"
  log="runs/m6/pytest-pg$v.log"
  SQLWARDEN_TEST_PG_MAJOR="$v" \
  SQLWARDEN_TEST_DSN="postgresql://postgres:$password@127.0.0.1:$port/sqlwarden" \
    uv run pytest -q -p no:cacheprovider -m "not model and not bird" > "$log" 2>&1
  code=$?
  result=$(tail -n 1 "$log")
  echo "PostgreSQL $server: exit $code, $result" | tee -a "$summary"
  [ $code -ne 0 ] && failed=1
  [ "$v" != 18 ] && docker compose --profile versions rm -sf "$service" >/dev/null
done
exit $failed
