"""Chat sessions in D1. A follow-up sees the last turns as text (questions and headlines) and
the places discussed; numbers are not carried over: the agent calls the tools again, because
only this turn's facts pass the number check."""

import json
import secrets
from datetime import datetime, timezone

HISTORY_TURNS = 6


def new_id() -> str:
    return secrets.token_hex(16)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


async def load(db, session_id: str) -> tuple[list[dict], str, bool]:
    """(Gemini history contents, context line, whether the session exists)."""
    row = await db.first("SELECT turns FROM chat_sessions WHERE id = ?", session_id)
    if not row:
        return [], "", False
    rows = await db.all("SELECT turn, user_message, answer_json, places_json FROM chat_turns "
                        "WHERE session_id = ? ORDER BY turn DESC LIMIT ?", session_id,
                        HISTORY_TURNS)
    history, places = [], []
    for r in reversed(rows):
        answer = json.loads(r["answer_json"])
        history.append({"role": "user", "parts": [{"text": r["user_message"]}]})
        history.append({"role": "model", "parts": [{"text": answer.get("headline", "")}]})
        for p in json.loads(r.get("places_json") or "[]"):
            if p.get("name") and p["name"] not in places:
                places.append(p["name"])
    context = ""
    if places:
        context = ("Places discussed earlier in this conversation: " + "; ".join(places[-6:])
                   + ". If the question refers to them, call the tools again for their numbers.")
    return history, context, True


async def save(db, session_id: str, question: str, answer: dict, places: list,
               tools: list, grounded: bool, ms: int) -> None:
    """The turn number comes from the database inside the insert, so two questions answered
    at the same time in one session get turns n+1 and n+2 instead of overwriting each other."""
    now = _now()
    await db.batch([
        ("INSERT INTO chat_sessions (id, created_at, updated_at, turns) VALUES (?, ?, ?, 1) "
         "ON CONFLICT(id) DO UPDATE SET updated_at = excluded.updated_at, turns = turns + 1",
         [session_id, now, now]),
        ("INSERT INTO chat_turns (session_id, turn, user_message, answer_json, places_json, "
         "tools_json, grounded, ms, created_at) SELECT ?, COALESCE(MAX(turn), 0) + 1, ?, ?, ?, "
         "?, ?, ?, ? FROM chat_turns WHERE session_id = ?",
         [session_id, question, json.dumps(answer), json.dumps(places), json.dumps(tools),
          1 if grounded else 0, ms, now, session_id]),
    ])


async def turns(db, session_id: str) -> list[dict]:
    rows = await db.all("SELECT turn, user_message, answer_json, grounded, created_at FROM "
                        "chat_turns WHERE session_id = ? ORDER BY turn", session_id)
    return [{"turn": r["turn"], "question": r["user_message"],
             "answer": json.loads(r["answer_json"]), "grounded": bool(r["grounded"]),
             "created_at": r["created_at"]} for r in rows]
