"""One shared password for the site, no accounts.

The password is a Worker secret (SITE_PASSWORD); it is never in the code or the docs. After the
right password the server sets a signed cookie for 7 days. Every /api route except /api/login
needs that cookie, or the admin token (eval runs). Without SITE_PASSWORD nothing can sign in:
the site fails closed.

Attempts are counted per address (hashed, never stored) per hour in D1. Each attempt is
counted, in one statement, before the password is checked, so guesses sent in parallel can't
all get past the limit; a right password then gives its count back.
"""

import hashlib
import hmac
import time
from datetime import datetime, timedelta, timezone
from http.cookies import CookieError, SimpleCookie

COOKIE = "wr_session"
MAX_AGE = 7 * 24 * 3600
MAX_WRONG_PER_HOUR = 10
OPEN_PATHS = {"/api/login"}  # the only /api route that works without signing in

LOGIN_REQUIRED = {"error": "login_required", "message": "Enter the site password to continue."}


def _secret(env, name: str) -> str | None:
    value = getattr(env, name, None) if env is not None else None
    return str(value) if value else None


def _key(env) -> bytes | None:
    """The cookie signing key, made from both secrets: a new password signs everyone out,
    and the password alone is not enough to forge a cookie."""
    password, admin = _secret(env, "SITE_PASSWORD"), _secret(env, "ADMIN_TOKEN")
    if not password or not admin:
        return None
    return hmac.new(admin.encode(), b"site-session-v1|" + password.encode(),
                    hashlib.sha256).digest()


def configured(env) -> bool:
    return _key(env) is not None


def _sign(key: bytes, exp: int) -> str:
    return hmac.new(key, f"v1.{exp}".encode(), hashlib.sha256).hexdigest()


def make_cookie(env, now: float | None = None) -> str:
    exp = int(now if now is not None else time.time()) + MAX_AGE
    return (f"{COOKIE}={exp}.{_sign(_key(env), exp)}; Max-Age={MAX_AGE}; Path=/; HttpOnly; "
            "Secure; SameSite=Strict")


def clear_cookie() -> str:
    return f"{COOKIE}=; Max-Age=0; Path=/; HttpOnly; Secure; SameSite=Strict"


def cookie_ok(env, cookie_header: str | None, now: float | None = None) -> bool:
    """True for an unexpired cookie signed with the current key. The expiry is inside the
    signed text, so it can't be stretched."""
    key = _key(env)
    if not key or not cookie_header:
        return False
    try:
        morsel = SimpleCookie(cookie_header).get(COOKIE)
    except CookieError:
        return False
    if morsel is None:
        return False
    exp_text, _, sig = morsel.value.partition(".")
    # ASCII digits only: isdigit() alone accepts '²', which int() then rejects
    if not (exp_text.isascii() and exp_text.isdigit() and len(exp_text) <= 12):
        return False
    exp, now_s = int(exp_text), int(now if now is not None else time.time())
    if exp <= now_s or exp > now_s + MAX_AGE + 60:
        return False
    return hmac.compare_digest(sig.encode(), _sign(key, exp).encode())


def password_ok(env, given: str) -> bool:
    """Constant time, and the same time for any length: both sides are hashed first."""
    expected = _secret(env, "SITE_PASSWORD")
    if not expected:
        return False
    return hmac.compare_digest(hashlib.sha256(given.encode()).digest(),
                               hashlib.sha256(expected.encode()).digest())


def admin_ok(env, token: str | None) -> bool:
    expected = _secret(env, "ADMIN_TOKEN")
    return bool(expected and token and hmac.compare_digest(token.encode(), expected.encode()))


def allowed(env, headers: dict) -> bool:
    """headers: lower-case names. The signed cookie, or the admin token."""
    return cookie_ok(env, headers.get("cookie")) or admin_ok(env, headers.get("x-admin-token"))


# ---------- wrong passwords per address ----------

def address_key(headers) -> str:
    ip = headers.get("cf-connecting-ip") or headers.get("x-forwarded-for") or "unknown"
    return hashlib.sha256(f"login|{ip.split(',')[0].strip()}".encode()).hexdigest()[:32]


def hour_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H")


def seconds_to_next_hour() -> int:
    now = datetime.now(timezone.utc)
    nxt = now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    return max(1, int((nxt - now).total_seconds()))


async def reserve_attempt(db, key: str, hour: str) -> int:
    """Count this attempt before the password is checked, adding and reading in one statement,
    so parallel requests can't all read the old count. Returns the count with this attempt."""
    row = await db.first(
        "INSERT INTO login_failures (key, hour, wrong) VALUES (?, ?, 1) "
        "ON CONFLICT(key, hour) DO UPDATE SET wrong = wrong + 1 RETURNING wrong", key, hour)
    return int(row["wrong"]) if row else MAX_WRONG_PER_HOUR + 1  # no answer: stay locked


async def release_attempt(db, key: str, hour: str) -> None:
    """The right password: give back the attempt reserved for it, so only wrong ones count."""
    await db.run("UPDATE login_failures SET wrong = wrong - 1 "
                 "WHERE key = ? AND hour = ? AND wrong > 0", key, hour)


async def forget_old(db) -> None:
    yesterday = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%dT%H")
    await db.run("DELETE FROM login_failures WHERE hour < ?", yesterday)
