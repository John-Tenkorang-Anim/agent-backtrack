# Contributing to Agent Backtrack

Thanks for helping. Agent Backtrack rewrites people's data, so the bar for the undo engine is
correctness first, then everything else.

## Setup

```bash
docker compose up -d db          # Postgres 16 on :5432 (or scripts/local_pg.sh start without Docker)
pip install -e ".[dev]"
cp .env.example .env
cd web && npm install && cd ..
```

## Before you open a pull request

```bash
ruff check . && ruff format . && mypy backtrack
pytest -q                                      # each test gets a fresh database
CI=1 pytest tests/test_undo_property.py -q     # 200 examples per property, as in CI
cd web && npm run typecheck && npm run lint && npm run build
```

CI runs all of this on every pull request.

## Rules that keep undo safe

- **SQL:** build identifiers with `psycopg.sql.Identifier` / `sql.SQL` and pass values as
  parameters. Never f-string or %-format SQL.
- **Undo apply** runs in one transaction with row locks and a `preview_hash` check. It never
  applies partially.
- **Restore rows** through `jsonb_populate_record`; don't convert types in Python.
- **Ask:** model-written SQL must pass the sqlglot validator *and* run as `backtrack_reader` in
  a read-only transaction. Never execute unvalidated SQL.
- **Agent roles** must never be able to write to `backtrack.*`, own app tables, or truncate.
- **Tests:** don't weaken a test to make it pass. If a property test fails, fix the code or
  open an issue explaining why the property needs refining.

`SPEC.md` describes the design in detail; `README.md` lists where v0 deliberately differs.

## Ask accuracy (optional)

With a model available (Ollama by default), `pytest -m llm tests/test_ask_golden.py -s` asks
15 questions about the demo and needs at least 12 right. Run it when you change prompts.
