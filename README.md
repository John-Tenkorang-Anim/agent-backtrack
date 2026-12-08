# Agent Backtrack

[![CI](https://github.com/John-Tenkorang-Anim/agent-backtrack/actions/workflows/ci.yml/badge.svg)](https://github.com/John-Tenkorang-Anim/agent-backtrack/actions/workflows/ci.yml)

**Ctrl+Z for Postgres and the AI agents touching it.**

Agent Backtrack records every row change in your Postgres tables: who made it (human, app or
AI agent), in which session, and what the row looked like before and after. When an agent goes
wrong, you can see exactly what it did and undo just that session, row by row. Later human edits
are never silently overwritten, and every undo can itself be undone.

**[Watch the 75-second demo video](docs/agent-backtrack-demo.mp4)**: a buggy agent's cleanup
run, its flags and blocked `DROP TABLE`, a plain-English answer from Ask, a session undo that
keeps a human's later edit, and undoing the undo.

[![The demo: a buggy agent's transactions flagged red, the undo preview with one conflict (a
human's later edit), the row's story, and the undo history](docs/demo.gif)](docs/agent-backtrack-demo.mp4)

## The problem

AI agents now get write access to real databases, and they fail in ways backups don't fix well:

- In July 2025, Replit's coding agent [deleted SaaStr's production database during a code
  freeze](https://www.theregister.com/2025/07/21/replit_saastr_vibe_coding_incident), then
  misreported whether the data could be recovered
  ([Tom's Hardware](https://tomshardware.com/tech-industry/artificial-intelligence/ai-coding-platform-goes-rogue-during-code-freeze-and-deletes-entire-company-database-replit-ceo-apologizes-after-ai-engine-says-it-made-a-catastrophic-error-in-judgment-and-destroyed-all-production-data),
  [AI Incident Database](https://incidentdatabase.ai/entities/saastr/)).
- Point-in-time recovery rolls back *everything*, including the legitimate work done by people
  and apps after the agent's mistake. What you usually want is "undo what *that agent* did,
  and keep everything else".

## Quickstart

All you need is [Docker](https://www.docker.com/products/docker-desktop/):

```bash
git clone https://github.com/John-Tenkorang-Anim/agent-backtrack && cd agent-backtrack
docker compose up -d --build                    # Postgres 16 + the app
docker compose exec app bash demo/run_demo.sh   # seed a shop, let a buggy agent loose
```

Then open http://localhost:8000 (port taken? `BACKTRACK_PORT=8010 docker compose up -d`).
For **Ask** and **Story**, run [Ollama](https://ollama.com) on your machine with
`ollama pull qwen2.5:7b-instruct`, or point `DOCKER_LLM_BASE_URL`, `DOCKER_LLM_MODEL` and
`DOCKER_LLM_API_KEY` at any OpenAI-compatible API. Everything else works without a model.

From source instead (Python 3.12+, Node 22):

```bash
docker compose up -d db && pip install -e ".[dev]" && cp .env.example .env
bash demo/run_demo.sh
uvicorn backtrack.api.main:app & (cd web && npm install && npm run dev)   # UI on :5173
```

The demo's `cleanup-agent`:

1. "deduplicates" customers by deleting everyone who shares a surname with an earlier customer.
   It batches the deletes to stay under the row limit, and they cascade into orders and items;
2. "normalizes discounts" by setting `total = 0` on every discounted order (the bug);
3. tries `DROP TABLE orders`, which is blocked.

Then Alice, a human, marks one of the zeroed orders as refunded.

In the UI, the agent's transactions are flagged red. **Ask** ("What did cleanup-agent do?")
explains it with the SQL it ran. The session's **Undo** preview shows every row it will restore,
with exactly one conflict: Alice's order. Skip that row (or force it), apply, and the data is
back with Alice's edit intact. **Undo history → Undo this undo** reverses the undo.

To use it on your own database:

```bash
export DATABASE_URL=postgresql://admin:pw@host:5432/app   # a superuser or the table owner
backtrack install && backtrack track --schema public
```

Then have agents connect as a role that is a member of `backtrack_agent`, and tag their work:

```python
from backtrack.sdk import agent_session

with psycopg.connect(agent_dsn, autocommit=True) as conn, agent_session(conn, actor="billing-bot"):
    conn.execute("update invoices set ...")  # recorded as agent "billing-bot", one session
```

CLI: `backtrack timeline`, `backtrack history public.orders --pk '{"id": 3}'`,
`backtrack ask "what did billing-bot do?"`, `backtrack undo --session <id> [--apply]`.

## How it works

**Capture.** `backtrack track` adds an `AFTER INSERT/UPDATE/DELETE ... FOR EACH ROW` trigger
to each table. The trigger writes `{txid, actor, actor_kind, session, table, op, pk, old_pk,
old_row, new_row, changed_cols}` to `backtrack.changes`. The actor and session come from
`backtrack.*` settings that the SDK sets. The trigger is `SECURITY DEFINER` with a fixed
`search_path`, so agents can't write to `backtrack.*` themselves. Members of `backtrack_agent`
are always recorded as `agent`, whatever they claim. Rows are serialized with pinned settings
(UTC, hex bytea, full float precision), so a value captured from any session compares equal to
the same value read later.

**Plan.** An undo selects changes (a session, transactions or single changes) and builds one
*net* plan per row. It follows the row through primary-key changes and computes the state
before the first selected change (the target) and after the last one (the expected state).
Restoring to the target becomes one INSERT, UPDATE or DELETE, or nothing at all.

**Conflicts.** A row is in conflict when it changed *after* the selection (`later_change`, for
example Alice's edit), when changes outside the selection fall *between* the selected ones
(`interleaved_change`), or when its current value no longer matches the expected state for any
other reason (`drift`). Conflicting rows are never touched unless you resolve them:
**skip** leaves the row as it is now, and **force** restores the target anyway.

**Apply.** In one transaction, Backtrack:

- locks every affected row (`FOR UPDATE`, in a deterministic order);
- recomputes the plan under those locks and refuses with `409` if it no longer matches the
  `preview_hash` you saw;
- runs the steps in foreign-key-safe order, with constraints deferred until the end;
- restores values through `jsonb_populate_record`, so Postgres, not Python, converts every type;
- and checks that the database changed exactly as planned, aborting if triggers or cascades
  touched anything else.

The undo is captured like any other change, under session `undo:<id>`, which is why you can
undo it.

## Guardrails

Agent roles (members of `backtrack_agent`) are blocked from:

- **DDL** (an event trigger; plain privileges also apply, since agents don't own tables);
- **TRUNCATE**, which bypasses row triggers and so couldn't be undone;
- **UPDATE/DELETE statements that touch more than N rows per table**, cascaded rows included
  (default 100, set per role on the Guardrails page).

Blocked statements fail with `Blocked by Agent Backtrack: ...` and, when the agent uses
`agent_session`, are logged and flagged on its session.

A row cap is a speed bump, not a wall: an agent can batch, exactly as the demo agent does. The
real safety net is that everything under the cap is recorded and undoable.

## Correctness

The undo engine is property-tested with Hypothesis (`tests/test_undo_property.py`, 200
examples per property in CI). The tests generate random interleavings of inserts, updates,
deletes and primary-key changes, across parent/child tables with cascading foreign keys and
several actors, and check four properties:

1. **Round trip.** Undoing a session with no later changes restores the exact pre-session
   state of every row it touched.
2. **Isolation.** Rows the selection never touched are byte-for-byte unchanged.
3. **No silent overwrite.** A row changed after the selection is reported as a conflict and,
   when skipped, keeps its current value.
4. **Undo of undo.** Undoing an undo returns the database to the state before the first undo.

The tests compare against independent oracles (database snapshots and a replay of the
changes), not against the planner's own reasoning. `tests/test_demo.py` runs the whole demo
above through the HTTP API as a test.

## Overhead

`python bench/write_overhead.py` runs 10,000 single-row autocommit statements per phase,
against a local Postgres 16 (Apple Silicon, Unix socket):

| | plain | tracked | overhead | per row |
|---|---|---|---|---|
| INSERT | 0.45 s | 0.83 s | 86 % | ~38 µs |
| UPDATE | 0.46 s | 1.02 s | 123 % | ~57 µs |

The percentage looks large because a local single-row commit is very cheap (~45 µs). In
absolute terms the trigger adds tens of microseconds per row, which is small next to network
round trips. Bulk statements amortize the per-statement part. History grows with every change,
so plan for retention (see Limitations).

## Limitations (v0)

- **Tables need a primary key.** Tables without one are skipped and listed, never silently
  ignored.
- **Not captured:** TRUNCATE (blocked for agents, warned for humans), DDL, sequences (re-inserted
  rows keep their ids and sequences aren't rewound), and changes made with triggers disabled
  (`session_replication_role = replica`).
- **App triggers on restored tables fire during undo.** Their effects are detected. If an undo
  would change rows it didn't plan to (an audit insert, say), apply aborts unless you pass
  `allow_side_effects`.
- **Schema drift:** captured rows are restored with `jsonb_populate_record`, so dropped columns
  are ignored, and columns added since capture are left as they are on update. The preview
  warns when keys don't match.
- **Superusers and table owners can bypass everything** (disable triggers, write to
  `backtrack.*`). Backtrack protects against agents, not against admins.
- **No retention or partitioning** of `backtrack.changes` yet, and very large undos (10k+ rows)
  are paginated in the preview but applied in one transaction that holds row locks.
- **Ask needs an OpenAI-compatible model** (Ollama by default). Answers come from validated,
  read-only SQL, but the summary is only as good as the model. Story falls back to a template
  without one. With `qwen2.5:7b-instruct` on Ollama (a small local model), Ask answers 15 of 15
  golden demo questions correctly (`tests/test_ask_golden.py`; the spec's bar is 12). That is
  15 questions about one demo, not a broad benchmark.

### Where v0 goes beyond the spec

- Undo order is **foreign-key aware** (a topological sort with descending-id tie breaks), not
  plain descending id. Cascades record the parent before its children, so the simple order
  failed on restore.
- **Rows whose primary key changed more than once**, or whose key was reused by another row,
  are planned per key slot instead of being marked `unsupported`.
- Apply **aborts on unplanned side effects** unless explicitly allowed, and the preview does a
  dry run (`apply_check`) so the problem shows up before you click Apply.
- The `preview_hash` covers each row's status, action and steps, not only the target rows.
- Agent membership is a real role-membership walk (`backtrack.is_agent`), not `pg_has_role`,
  which is true for every superuser.
- An agent's `TRUNCATE` usually fails on plain privileges ("permission denied") before the
  guardrail trigger runs. Either way it is blocked.

## Development

```bash
pytest -q                                  # all tests (each gets a fresh database)
BACKTRACK_PROPERTY_EXAMPLES=500 pytest tests/test_undo_property.py -q
pytest -m llm tests/test_ask_golden.py -s  # opt-in: 15 golden Ask questions against a real model
ruff check . && ruff format . && mypy backtrack
cd web && npm run typecheck && npm run lint && npm run build
```

Without Docker, `scripts/local_pg.sh start` runs a local Postgres 16 cluster in `.pgdata`. If
port 8000 is taken, run the API elsewhere and point the UI at it:
`BACKTRACK_API=http://localhost:8010 npm run dev`.

## Contributing

Issues and pull requests are welcome; see [CONTRIBUTING.md](CONTRIBUTING.md). Correctness of
undo comes first: changes to the undo engine need tests, and the property tests in
`tests/test_undo_property.py` must keep passing at full strength.

## Roadmap

- Retention and partitioning for history, and archiving to object storage.
- Logical-decoding capture (no trigger overhead; TRUNCATE and DDL visible).
- Per-agent approvals instead of hard blocks (Slack/GitHub "approve this DROP").
- An LLM-assisted anomaly score on top of the rule-based flags.
- An MCP server so agents can check their own history and undo their own mistakes.

## License

[MIT](LICENSE)
