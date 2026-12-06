#!/usr/bin/env bash
# Full demo: reset -> seed -> buggy agent -> human edit. Then open the UI.
# Needs Postgres reachable at DATABASE_URL (default: docker compose's db service).
set -euo pipefail
cd "$(dirname "$0")/.."

PY="${PYTHON:-python}"
if [ -x .venv/bin/python ] && [ -z "${PYTHON:-}" ]; then PY=.venv/bin/python; fi

if command -v docker >/dev/null 2>&1 && [ -f docker-compose.yml ] && [ -z "${SKIP_DOCKER:-}" ]; then
  docker compose up -d db >/dev/null
fi

echo "Waiting for Postgres..."
for _ in $(seq 1 60); do
  if "$PY" -c "from backtrack.db import connect_admin; connect_admin().close()" 2>/dev/null; then
    break
  fi
  sleep 1
done

echo "1/3 Reset + seed"
"$PY" demo/seed.py
echo "2/3 The cleanup agent runs"
"$PY" demo/buggy_agent.py
echo "3/3 Alice edits one of the damaged orders"
"$PY" demo/human_edit.py

cat <<'EOF'

Done. Start the app (two terminals):
  uvicorn backtrack.api.main:app --reload
  cd web && npm install && npm run dev
Open http://localhost:5173
EOF
