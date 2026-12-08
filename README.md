# Agent Backtrack

[![CI](https://github.com/John-Tenkorang-Anim/agent-backtrack/actions/workflows/ci.yml/badge.svg)](https://github.com/John-Tenkorang-Anim/agent-backtrack/actions/workflows/ci.yml)

Agent Backtrack records row changes in Postgres tables, along with who made them (a person, an
app or an AI agent) and in which session. If an agent makes a bad change, you can see what it
did and undo that session without rolling back anyone else's work.

It is a personal project, not production-tested software.

https://github.com/user-attachments/assets/e66822c3-7c33-4a87-9cfe-550988367688

## Why

Restoring a backup rolls back everything since the backup, including correct changes made by
people and other apps. Usually you only want to undo what one agent did.

## Features

- **History:** a trigger on each tracked table saves every insert, update and delete, with the
  row before and after.
- **Undo:** undo a session, a transaction or single changes. You see a preview first, and the
  undo runs in one transaction.
- **Conflicts:** if someone changed a row after the agent did, undo leaves it alone unless you
  choose to overwrite it.
- **Guardrails:** agent roles can't run DDL or TRUNCATE, and a single UPDATE or DELETE can't
  touch more than a set number of rows (100 by default).
- **Ask:** ask questions about the history in plain English. An LLM writes the SQL, which is
  checked and run read-only.
- **Web UI and CLI:** a timeline, sessions, row history and undo history.

## Quickstart

You need [Docker](https://www.docker.com/products/docker-desktop/).

```bash
git clone https://github.com/John-Tenkorang-Anim/agent-backtrack && cd agent-backtrack
docker compose up -d --build
docker compose exec app bash demo/run_demo.sh
```

Open http://localhost:8000. If the port is taken, start it with
`BACKTRACK_PORT=8010 docker compose up -d`.

The demo seeds a small shop database. A buggy cleanup agent then deletes customers, sets order
totals to 0 and tries to drop a table, which is blocked. A person edits one of the damaged orders
afterwards. In the UI you can undo the agent's session; the person's edit shows up as the one
conflict and is kept.

Ask needs a model. Run [Ollama](https://ollama.com) with `ollama pull qwen2.5:7b-instruct`, or
set `DOCKER_LLM_BASE_URL`, `DOCKER_LLM_MODEL` and `DOCKER_LLM_API_KEY` for any
OpenAI-compatible API. Everything else works without one.

### Running from source

Python 3.12+ and Node 22:

```bash
docker compose up -d db && pip install -e ".[dev]" && cp .env.example .env
bash demo/run_demo.sh
uvicorn backtrack.api.main:app & (cd web && npm install && npm run dev)   # UI on :5173
```

## Using it on your own database

```bash
export DATABASE_URL=postgresql://admin:pw@host:5432/app   # superuser or table owner
backtrack install
backtrack track --schema public
```

Agents should connect as a role that is a member of `backtrack_agent`, and tag their work:

```python
from backtrack.sdk import agent_session

with psycopg.connect(agent_dsn, autocommit=True) as conn, agent_session(conn, actor="billing-bot"):
    conn.execute("update invoices set ...")
```

CLI commands: `backtrack timeline`, `backtrack history`, `backtrack ask`, `backtrack undo`,
`backtrack prune`. Run `backtrack --help` for details.

## How undo works

1. It collects the selected changes and works out, for each row, what the row looked like
   before them.
2. It checks each row's current value. If the row changed since then, it is marked as a conflict
   and skipped unless you force it.
3. When you apply, it locks the rows, checks that nothing changed since the preview, and writes
   the old values back in an order that keeps foreign keys valid.

The undo is recorded like any other change, so it can be undone too.

The undo logic has property tests (Hypothesis) that run random sequences of changes and check
that undo restores the original rows, leaves other rows alone and never overwrites later edits.

## Limitations

- Tables need a primary key or a unique index on NOT NULL columns. Others are skipped.
- Schema changes are logged but not undone.
- Sequences are not reset by undo.
- Superusers and table owners can bypass the triggers. This protects against agents, not
  admins.
- Each tracked write costs extra time: about 40–60 µs per row in a local benchmark
  (`bench/write_overhead.py`).
- History grows over time. Use `backtrack prune --older-than 90d` to delete old history.
- Ask is only as good as the model behind it.

## Development

```bash
pytest -q
ruff check . && mypy backtrack
cd web && npm run lint && npm run build
```

See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

[MIT](LICENSE)
