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


async def check(env, db, headers, admin: bool) -> dict | None:
    """None if the question may go ahead, else {status, body, retry_after}. The daily cap
    applies to everyone; the per-address limit is skipped for the admin token (eval runs)."""
    cap, per_minute = settings(env)
    day = today_utc()
    row = await db.first("SELECT gemini_calls FROM usage_daily WHERE day = ?", day)
    if row and (row.get("gemini_calls") or 0) >= cap:
        await note_limited(db, day)
        wait = seconds_to_midnight_utc()
        return {"status": 429, "retry_after": wait,
                "body": {"error": "daily_cap", "message": CAP_MESSAGE.format(cap=cap),
                         "retry_after_s": wait}}
    if not admin:
        try:
            ok = await rate_ok(env, client_key(headers))
        except Exception as e:  # a broken binding must not take the agent down; the cap holds
            print(f"rate limiter failed: {type(e).__name__}: {e}")
            ok = True
        if not ok:
            await note_limited(db, day)
            return {"status": 429, "retry_after": 60,
                    "body": {"error": "rate_limited",
                             "message": RATE_MESSAGE.format(n=per_minute),
                             "retry_after_s": 60}}
    return None


async def note_limited(db, day: str) -> None:
    await db.run("INSERT INTO usage_daily (day, limited) VALUES (?, 1) ON CONFLICT(day) DO "
                 "UPDATE SET limited = limited + 1", day)


async def record(db, gemini_calls: int) -> None:
    """Count one question and the model calls it made (tools, final, repair and retries)."""
    await db.run("INSERT INTO usage_daily (day, gemini_calls, questions) VALUES (?, ?, 1) "
                 "ON CONFLICT(day) DO UPDATE SET gemini_calls = gemini_calls + "
                 "excluded.gemini_calls, questions = questions + 1", today_utc(), gemini_calls)
