"""The site password: every /api route needs the signed cookie (or the admin token), the login
limits wrong attempts per address, and a missing secret locks the site. The app is called over
ASGI directly, the way the Worker calls it. The password here is a test value."""

import asyncio
import json
import sys
import types
from types import SimpleNamespace

if "workers" not in sys.modules:  # the Workers SDK only loads inside the Worker
    sys.modules["workers"] = types.ModuleType("workers")
    sys.modules["workers"].fetch = None

from app import api, auth  # noqa: E402

TEST_PASSWORD = "test-only-password"
ENV = SimpleNamespace(SITE_PASSWORD=TEST_PASSWORD, ADMIN_TOKEN="test-admin-token", DB=None)


class FakeDB:
    def __init__(self):
        self.wrong: dict[tuple, int] = {}

    async def first(self, sql, *params):
        n = self.wrong.get(tuple(params))
        return {"wrong": n} if n is not None else None

    async def batch(self, statements):
        sql, params = statements[0]
        self.wrong[tuple(params)] = self.wrong.get(tuple(params), 0) + 1


def call(method, path, body=None, headers=None, env=ENV, ip="203.0.113.7"):
    raw = json.dumps(body).encode() if body is not None else b""
    hs = [(b"content-type", b"application/json"), (b"cf-connecting-ip", ip.encode())]
    hs += [(k.encode(), v.encode()) for k, v in (headers or {}).items()]
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
             "method": method, "path": path, "raw_path": path.encode(), "query_string": b"",
             "headers": hs, "env": env, "client": (ip, 1), "server": ("test", 443),
             "scheme": "https", "root_path": ""}
    msgs, done = [], False

    async def receive():
        nonlocal done
        if not done:
            done = True
            return {"type": "http.request", "body": raw, "more_body": False}
        return {"type": "http.disconnect"}

    async def send(m):
        msgs.append(m)

    asyncio.run(api.app(scope, receive, send))
    start = next(m for m in msgs if m["type"] == "http.response.start")
    out = b"".join(m.get("body", b"") for m in msgs if m["type"] == "http.response.body")
    return start["status"], {k.decode(): v.decode() for k, v in start["headers"]}, out


def api_routes():
    for r in api.app.routes:
        path = getattr(r, "path", "")
        if path.startswith("/api"):
            for m in sorted(getattr(r, "methods", None) or {"GET"}):
                yield m, path.replace("{loc_id}", "x").replace("{station_id}", "x") \
                    .replace("{session_id}", "0" * 32)


def test_every_api_route_needs_the_login():
    routes = list(api_routes())
    assert ("POST", "/api/chat/stream") in routes and ("GET", "/api/scores") in routes
    for method, path in routes + [("GET", "/api/nope"), ("GET", "/api")]:
        status, _, body = call(method, path, body={} if method == "POST" else None)
        if path in auth.OPEN_PATHS:
            assert status != 401 or json.loads(body)["error"] == "wrong_password"
        else:
            assert status == 401, (method, path, status)
            assert json.loads(body)["error"] == "login_required"


def test_the_page_itself_is_not_behind_the_api_gate():
    assert all(not p.startswith("/api") for p in ("/", "/assets/x.js"))
    status, _, _ = call("GET", "/api/health")
    assert status == 401


def test_login_sets_a_7_day_signed_cookie_that_opens_the_api(monkeypatch):
    monkeypatch.setattr(api, "_db", lambda request: FakeDB())
    status, headers, _ = call("POST", "/api/login", {"password": TEST_PASSWORD})
    assert status == 204
    cookie = headers["set-cookie"]
    for part in ("HttpOnly", "Secure", "SameSite=Strict", f"Max-Age={7 * 24 * 3600}", "Path=/"):
        assert part in cookie
    value = cookie.split(";")[0]
    assert TEST_PASSWORD not in cookie
    assert call("GET", "/api/session", headers={"cookie": value})[0] == 200
    assert call("GET", "/api/health", headers={"cookie": value})[0] == 200


def test_the_admin_token_passes_for_eval_runs():
    assert call("GET", "/api/health", headers={"x-admin-token": "test-admin-token"})[0] == 200
    assert call("GET", "/api/health", headers={"x-admin-token": "wrong"})[0] == 401


def test_a_forged_tampered_or_expired_cookie_is_refused():
    good = auth.make_cookie(ENV).split(";")[0]
    exp, sig = good.split("=", 1)[1].split(".")
    tampered = f"{auth.COOKIE}={int(exp) + 3600}.{sig}"           # longer expiry, old signature
    expired = auth.make_cookie(ENV, now=0).split(";")[0]          # signed, but long expired
    other = SimpleNamespace(SITE_PASSWORD="another", ADMIN_TOKEN="test-admin-token")
    old_password = auth.make_cookie(other).split(";")[0]          # a password change signs out
    for c in (tampered, expired, old_password, f"{auth.COOKIE}=garbage", "x=1"):
        assert call("GET", "/api/health", headers={"cookie": c})[0] == 401, c
    assert call("GET", "/api/health", headers={"cookie": good})[0] == 200


def test_wrong_passwords_are_limited_per_address_before_the_check(monkeypatch):
    db = FakeDB()
    monkeypatch.setattr(api, "_db", lambda request: db)
    for _ in range(auth.MAX_WRONG_PER_HOUR):
        status, _, body = call("POST", "/api/login", {"password": "guess"})
        assert status == 401 and json.loads(body)["error"] == "wrong_password"
    # locked: even the right password is refused, with a Retry-After
    status, headers, body = call("POST", "/api/login", {"password": TEST_PASSWORD})
    assert status == 429 and int(headers["retry-after"]) > 0
    assert json.loads(body)["error"] == "too_many_attempts"
    # another address is not affected; the address is stored only as a hash
    assert call("POST", "/api/login", {"password": TEST_PASSWORD}, ip="198.51.100.2")[0] == 204
    assert all("203.0.113.7" not in k[0] for k in db.wrong)


def test_without_the_secret_the_site_is_locked():
    bare = SimpleNamespace(ADMIN_TOKEN="test-admin-token", DB=None)
    status, _, body = call("POST", "/api/login", {"password": "anything"}, env=bare)
    assert status == 503 and json.loads(body)["error"] == "not_configured"
    assert call("GET", "/api/scores", env=bare)[0] == 401
    assert not auth.password_ok(bare, "") and not auth.configured(bare)


def test_password_compare():
    assert auth.password_ok(ENV, TEST_PASSWORD)
    assert not auth.password_ok(ENV, TEST_PASSWORD + " ")
    assert not auth.password_ok(ENV, "")
    assert not auth.password_ok(ENV, "ü" * 300)
