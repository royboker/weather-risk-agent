"""Limits on the public chat endpoint: a per-address rate limit (Workers Rate Limiting binding)
and a global daily cap on Gemini calls (D1 usage_daily). The address is hashed before use and
never stored."""

import hashlib
from datetime import datetime, timedelta, timezone

RATE_MESSAGE = ("Too many questions from this address: the limit is {n} a minute. Please wait "
                "about a minute.")
CAP_MESSAGE = ("The agent has reached today's limit of {cap:,} model calls; it resets at 00:00 "
               "UTC. The data endpoints still work.")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def today_utc() -> str:
    return _now().date().isoformat()


def seconds_to_midnight_utc() -> int:
    now = _now()
    nxt = datetime(now.year, now.month, now.day, tzinfo=timezone.utc) + timedelta(days=1)
    return max(1, int((nxt - now).total_seconds()))


def client_key(headers) -> str:
    ip = headers.get("cf-connecting-ip") or headers.get("x-forwarded-for") or "unknown"
    return hashlib.sha256(f"chat|{ip.split(',')[0].strip()}".encode()).hexdigest()[:32]


def settings(env) -> tuple[int, int]:
    cap = int(getattr(env, "DAILY_GEMINI_CAP", None) or 1500)
    per_minute = int(getattr(env, "CHAT_LIMIT_PER_MINUTE", None) or 6)
    return cap, per_minute


async def rate_ok(env, key: str) -> bool:
    """True if this address may ask now. Without the binding (local tests) there is no limit."""
    limiter = getattr(env, "CHAT_LIMITER", None)
    if limiter is None:
        return True
    import js
    from pyodide.ffi import to_js
    res = await limiter.limit(to_js({"key": key}, dict_converter=js.Object.fromEntries))
    return bool(res.success)


# Calls reserved when a question starts: its usual most (3 tool rounds and 3 final answers).
# The count is corrected to the real number when the question ends.
RESERVE_CALLS = 6


async def check(env, db, headers, admin: bool) -> dict:
    """Limits before a question. Returns {"blocked": {status, body, retry_after}} or
    {"day", "reserved"}. The per-address limit is skipped for the admin token (eval runs);
    the daily cap applies to everyone and is reserved atomically, so a burst of questions
    can't all pass on the same old count."""
    cap, per_minute = settings(env)
    day = today_utc()
    if not admin:
        try:
            ok = await rate_ok(env, client_key(headers))
        except Exception as e:  # a broken binding must not take the agent down; the cap holds
            print(f"rate limiter failed: {type(e).__name__}: {e}")
            ok = True
        if not ok:
            await note_limited(db, day)
            return {"blocked": {"status": 429, "retry_after": 60,
                                "body": {"error": "rate_limited",
                                         "message": RATE_MESSAGE.format(n=per_minute),
                                         "retry_after_s": 60}}}
    await db.run("INSERT INTO usage_daily (day) VALUES (?) ON CONFLICT(day) DO NOTHING", day)
    row = await db.first("UPDATE usage_daily SET gemini_calls = gemini_calls + ?, "
                         "questions = questions + 1 WHERE day = ? AND gemini_calls + ? <= ? "
                         "RETURNING gemini_calls", RESERVE_CALLS, day, RESERVE_CALLS, cap)
    if row is None:
        await note_limited(db, day)
        wait = seconds_to_midnight_utc()
        return {"blocked": {"status": 429, "retry_after": wait,
                            "body": {"error": "daily_cap", "message": CAP_MESSAGE.format(cap=cap),
                                     "retry_after_s": wait}}}
    return {"day": day, "reserved": RESERVE_CALLS}


async def note_limited(db, day: str) -> None:
    await db.run("INSERT INTO usage_daily (day, limited) VALUES (?, 1) ON CONFLICT(day) DO "
                 "UPDATE SET limited = limited + 1", day)


async def settle(db, gate: dict, gemini_calls: int) -> None:
    """Replace the reservation with the calls the question really made (tools, final, repair,
    retries and timed-out attempts). Booked on the day it was reserved."""
    delta = gemini_calls - gate["reserved"]
    if delta:
        await db.run("UPDATE usage_daily SET gemini_calls = MAX(0, gemini_calls + ?) "
                     "WHERE day = ?", delta, gate["day"])
