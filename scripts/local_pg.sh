#!/usr/bin/env bash
# Run a local Postgres 16 cluster that mirrors docker-compose.yml, for machines without Docker.
# Usage: scripts/local_pg.sh start|stop|status
# Needs Postgres 16 binaries on PATH (or PG_BIN set). Data lives in .pgdata/ (gitignored).
set -euo pipefail
cd "$(dirname "$0")/.."
PG_BIN="${PG_BIN:-$(dirname "$(command -v pg_ctl)")}"
DATA="${PGDATA_DIR:-$PWD/.pgdata}"
PORT="${PGPORT:-5432}"

case "${1:-start}" in
  start)
    if [ ! -f "$DATA/PG_VERSION" ]; then
      pwfile="$(mktemp)"; echo "backtrack" > "$pwfile"
      "$PG_BIN/initdb" -D "$DATA" -U backtrack_admin --pwfile="$pwfile" --auth=scram-sha-256 -E UTF8 --locale=C >/dev/null
      rm -f "$pwfile"
    fi
    "$PG_BIN/pg_ctl" -D "$DATA" -o "-p $PORT -k /tmp" -l "$DATA/server.log" -w start
    PGPASSWORD=backtrack "$PG_BIN/psql" -h localhost -p "$PORT" -U backtrack_admin -d postgres -tAc \
      "select 1 from pg_database where datname='shop'" | grep -q 1 || \
      PGPASSWORD=backtrack "$PG_BIN/createdb" -h localhost -p "$PORT" -U backtrack_admin shop
    ;;
  stop) "$PG_BIN/pg_ctl" -D "$DATA" -w stop ;;
  status) "$PG_BIN/pg_ctl" -D "$DATA" status ;;
  *) echo "usage: $0 start|stop|status" >&2; exit 2 ;;
esac
