"""Story (SPEC 9.2): a short chronological narrative of how a row got into its current state.

The LLM writes the narrative from structured events. If no model is reachable, a deterministic
template narrative is returned instead (source="template"), so the UI keeps working offline.
"""

from __future__ import annotations

from typing import Any

from backtrack.ask.llm import LLM, LLMError
from backtrack.undo.planner import dumps_exact

STORY_PROMPT = """\
You narrate the history of one database row for an engineer, in chronological order, in 3-8 \
short sentences. Say who created it, each change with field before -> after values, which \
changes were part of larger transactions ("in the same transaction, 37 other orders were \
changed"), and its current status. Cite change ids as "change #<id>" using the change_id \
values given. Use only the events given. Plain text."""

KIND_LABEL = {
    "human": "human",
    "app": "app",
    "agent": "AI agent",
    "backtrack": "Agent Backtrack undo",
}


def build_events(history: dict[str, Any]) -> list[dict[str, Any]]:
    events = []
    for v in history["versions"]:
        changes = [
            {"column": d["column"], "before": d["before"], "after": d["after"]}
            for d in v["diff"]
            if d["changed"] and v["op"] == "UPDATE"
        ]
        events.append(
            {
                "change_id": v["id"],
                "txid": v["txid"],
                "at": v["changed_at"],
                "actor": v["actor"],
                "actor_kind": v["actor_kind"],
                "session_id": v["session_id"],
                "op": v["op"],
                "pk": v["pk"],
                "old_pk": v["old_pk"],
                "changes": changes,
                "other_rows_in_tx": max(int(v["tx_size"]) - 1, 0),
                "tx_tables": v["tx_tables"],
                "row": v["new_row"] if v["op"] != "DELETE" else v["old_row"],
            }
        )
    return events


def _fmt(value: Any) -> str:
    return dumps_exact(value)


def template_story(history: dict[str, Any], events: list[dict[str, Any]]) -> str:
    table = f"{history['schema_name']}.{history['table_name']}"
    if not events:
        return f"This {table} row has no captured history (it existed before tracking started)."
    parts = []
    first = events[0]
    if first["op"] != "INSERT":
        parts.append(f"This {table} row existed before tracking started.")
    for e in events:
        who = f"{e['actor']} ({KIND_LABEL.get(e['actor_kind'], e['actor_kind'])})"
        when = (
            e["at"].strftime("%Y-%m-%d %H:%M:%S UTC") if hasattr(e["at"], "strftime") else e["at"]
        )
        ref = f"change #{e['change_id']}, tx {e['txid']}"
        if e["op"] == "INSERT":
            text = f"{who} created it at {when} ({ref})."
        elif e["op"] == "DELETE":
            text = f"{who} deleted it at {when} ({ref})."
        else:
            fields = ", ".join(
                f"{c['column']} {_fmt(c['before'])} -> {_fmt(c['after'])}" for c in e["changes"]
            )
            text = f"{who} changed {fields} at {when} ({ref})."
        if e["session_id"]:
            text = text[:-1] + f" in session {e['session_id']}."
        if e["other_rows_in_tx"]:
            text += f" In the same transaction, {e['other_rows_in_tx']} other row(s) were changed"
            text += f" ({', '.join(e['tx_tables'])})."
        parts.append(text)
    parts.append("It currently exists." if history["exists"] else "It does not exist anymore.")
    return " ".join(parts)


def story(llm: LLM | None, history: dict[str, Any]) -> dict[str, Any]:
    events = build_events(history)
    result: dict[str, Any] = {"events": events}
    if llm is not None and events:
        payload = dumps_exact(
            {
                "table": f"{history['schema_name']}.{history['table_name']}",
                "pk": history["pk"],
                "currently_exists": history["exists"],
                "current_row": history["current"],
                "events": [{k: v for k, v in e.items() if k != "row"} for e in events],
            }
        )
        try:
            narrative = llm.complete(
                [{"role": "system", "content": STORY_PROMPT}, {"role": "user", "content": payload}]
            ).strip()
            result |= {"narrative": narrative, "source": "llm"}
            return result
        except LLMError as e:
            result["llm_error"] = str(e)
    result |= {"narrative": template_story(history, events), "source": "template"}
    return result
