# CLAUDE.md — Agent Backtrack

You are helping build **Agent Backtrack**: Ctrl+Z for Postgres and the AI agents touching it. **`SPEC.md` is the source of truth.** Read it fully before writing code, and re-read the relevant section before each milestone.

## How to work
- Build **one milestone at a time** in the order in SPEC.md Section 12 (M1 → M7). Don't start the next milestone until the current one's tests pass.
- At the start of each milestone, list the files you'll create or change and the tests that prove it's done. At the end, run the tests and report the results.
- Prefer small, reviewable commits with clear messages (e.g., `M2: per-row net undo planner + conflict detection`).
- If the spec is ambiguous or wrong, **stop and ask** rather than guessing. Correctness of undo matters more than speed.

## Non-negotiable rules
- **SQL safety:** build identifiers with `psycopg.sql.Identifier` / `sql.SQL`. Pass all values as parameters. Never f-string or `%`-format SQL.
- **Undo correctness:** every undo apply runs in **one transaction** with row locks and a `preview_hash` check (SPEC Section 8.7). Never partially apply.
- **Type fidelity:** restore rows through `jsonb_populate_record(NULL::table, json)`; never hand-convert types in Python.
- **Ask safety:** LLM-generated SQL must pass the sqlglot validator **and** run as `backtrack_reader` in a read-only transaction with a timeout and a LIMIT wrapper. Never execute unvalidated SQL.
- **Privileges:** agent roles must never be able to write to `backtrack.*`, own app tables, or truncate. Keep `backtrack.capture()` as `SECURITY DEFINER` with a fixed `search_path`.
- Don't weaken a test to make it pass. If a property test fails, fix the code or explain why the property needs refining, and ask.

## Commands
```bash
docker compose up -d db                  # Postgres 16
pip install -e ".[dev]"                  # backend + dev deps
backtrack install && backtrack track --schema public
pytest -q                                # all tests
pytest tests/test_undo_property.py -q    # property tests (hypothesis)
uvicorn backtrack.api.main:app --reload  # API on :8000
cd web && npm install && npm run dev     # UI on :5173
bash demo/run_demo.sh                    # full demo
ruff check . && ruff format . && mypy backtrack
```

## Code style
- Python 3.12, type hints everywhere, pydantic v2 models for API and undo plans, small pure functions in `undo/planner.py` (easy to property-test), I/O at the edges (`apply.py`, `api/`).
- Explain *why* in comments where a decision isn't obvious (especially ordering, locking and conflict rules).
- Frontend: React + TS + Tailwind + TanStack Query. Keep components small; one API client module (`web/src/api.ts`) with typed responses.

## Tests
- Each test gets a clean database (template DB clone or schema reset in `conftest.py`).
- The property tests in `tests/test_undo_property.py` implement the four properties in SPEC Section 8.8. Use `@settings(max_examples=200, deadline=None)` in CI mode and fewer locally via an env var.
- Mock the LLM in API tests; keep a separate opt-in golden test (`-m llm`) for real-model Ask accuracy.
