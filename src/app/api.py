"""HTTP API: data (Stage 1), deterministic scores (Stage 2) and the agent's chat (Stage 3)."""

import asyncio
import hmac
import json
import time
import traceback
from datetime import datetime, timezone

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from app import auth
from app.agent import limits, sessions
from app.agent.gemini import Gemini, GeminiError
from app.agent.loop import run_turn
from app.agent.models import ChatRequest, ChatResponse
from app.agent.tools import Toolbox
from app.core import scoring
from app.services import scores
from app.services.d1 import D1
from app.services.loader import DataUnavailable, Loader, LocationNotFound, _decode

app = FastAPI(title="Weather Risk Agent")


class LoginGate:
    """Every /api route needs the site cookie or the admin token; only /api/login is open.
    Plain ASGI, in front of routing: unknown /api paths and the stream answer 401 too, a
    streamed answer is passed through untouched, and a stranger never reaches the rate limit
    or the daily cap on model calls."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if (scope["type"] == "http" and (path == "/api" or path.startswith("/api/"))
                and path not in auth.OPEN_PATHS):
            headers = {k.decode("latin-1").lower(): v.decode("latin-1")
                       for k, v in scope.get("headers", [])}
            if not auth.allowed(scope.get("env"), headers):
                await JSONResponse(auth.LOGIN_REQUIRED, status_code=401)(scope, receive, send)
                return
        await self.app(scope, receive, send)


app.add_middleware(LoginGate)


def _db(request: Request) -> D1:
    return D1(request.scope["env"].DB)


def _is_admin(request: Request, token: str | None) -> bool:
    expected = getattr(request.scope["env"], "ADMIN_TOKEN", None)
    return bool(expected and token and hmac.compare_digest(token, str(expected)))


def _require_admin(request: Request, token: str | None) -> None:
    expected = getattr(request.scope["env"], "ADMIN_TOKEN", None)
    if not expected:
        raise HTTPException(503, "ADMIN_TOKEN is not configured")
    if not token or not hmac.compare_digest(token, str(expected)):
        raise HTTPException(401, "admin token required")


@app.get("/api/health")
async def health():
    return {"ok": True}


# ---------- site password ----------

class LoginRequest(BaseModel):
    password: str = Field(min_length=1, max_length=200)


@app.post("/api/login")
async def login(request: Request, body: LoginRequest):
    """The shared password. Attempts are limited per address: each is counted before the
    password is checked; the right one gives its count back and sets a signed cookie for 7 days."""
    env, db = request.scope["env"], _db(request)
    if not auth.configured(env):
        return JSONResponse({"error": "not_configured",
                             "message": "The site password has not been set yet."}, 503)
    key, hour = auth.address_key(request.headers), auth.hour_now()
    if await auth.reserve_attempt(db, key, hour) > auth.MAX_WRONG_PER_HOUR:
        wait = auth.seconds_to_next_hour()
        return JSONResponse({"error": "too_many_attempts", "retry_after_s": wait,
                             "message": "Too many wrong passwords from this address. Try again "
                                        f"in about {max(1, round(wait / 60))} minutes."},
                            429, headers={"Retry-After": str(wait)})
    if not auth.password_ok(env, body.password):
        await auth.forget_old(db)
        return JSONResponse({"error": "wrong_password",
                             "message": "That password isn't right."}, 401)
    await auth.release_attempt(db, key, hour)
    return Response(status_code=204, headers={"set-cookie": auth.make_cookie(env)})


@app.post("/api/logout")
async def logout():
    return Response(status_code=204, headers={"set-cookie": auth.clear_cookie()})


@app.get("/api/session")
async def session_check():
    """200 when signed in (the gate already checked); the UI calls it on load."""
    return {"ok": True}


# ---------- read ----------

@app.get("/api/locations")
async def list_locations(request: Request, hub: bool | None = None, region: str | None = None):
    sql = ("SELECT id, city, state, region, county_fips, county_name, station_id, "
           "station_distance_km, status, missing_elements, is_hub, last_obs_date, load_ms "
           "FROM locations WHERE 1=1")
    params = []
    if hub is not None:
        sql += " AND is_hub = ?"
        params.append(1 if hub else 0)
    if region:
        sql += " AND region = ?"
        params.append(region)
    rows = await _db(request).all(sql + " ORDER BY region, city", *params)
    return [_decode(r) for r in rows]


@app.get("/api/locations/{loc_id}")
async def get_location(request: Request, loc_id: str):
    db = _db(request)
    loc = await db.first("SELECT * FROM locations WHERE id = ?", loc_id)
    if not loc:
        raise HTTPException(404, f"unknown location '{loc_id}'")
    station = (await db.first("SELECT * FROM station_data WHERE station_id = ?", loc["station_id"])
               if loc["station_id"] else None)
    return {"location": _decode(loc), "station_data": station}


@app.get("/api/stations/{station_id}/daily")
async def station_daily(request: Request, station_id: str, start: str = "2025-01-01",
                        end: str = "2025-12-31", limit: int = 400):
    rows = await _db(request).all(
        "SELECT date, prcp_mm, snow_mm, tmax_c, tmin_c, wsf5_ms FROM daily_obs "
        "WHERE station_id = ? AND date BETWEEN ? AND ? ORDER BY date LIMIT ?",
        station_id, start, end, min(limit, 4000))
    return {"station_id": station_id, "start": start, "end": end, "rows": rows}


# ---------- scores (Stage 2) ----------

@app.get("/api/method")
async def method():
    """The scoring method: data sources first, then the estimate weights (labelled as ours),
    the excluded hazards, the limits and what the data cannot tell."""
    return scoring.method()


@app.get("/api/scores")
async def hub_scores(request: Request, region: str | None = None, groups: str | None = None,
                     sort: str = "data", sensitivity: bool = True, components: bool = False):
    """Hubs in both views, kept in separate fields: data (hazard events per year, published
    counts) and estimate (our severity weights). sort: data or estimate. groups: winter,
    hurricane, flood, storm, comma-separated, or all."""
    try:
        return await scores.rank_hubs(_db(request), region, groups, sort, sensitivity,
                                      components)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@app.get("/api/shortlist")
async def investment_shortlist(request: Request, region: str | None = None,
                               groups: str | None = None, n: int = 5):
    """Hubs to look at first: led by the data view, with a separate 'worth a look' line from
    our estimate, and what the data cannot tell."""
    if not 1 <= n <= 15:
        raise HTTPException(400, "n must be between 1 and 15")
    try:
        return await scores.shortlist(_db(request), region, groups, n)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@app.get("/api/scores/{loc_id}")
async def location_score(request: Request, loc_id: str, groups: str | None = None):
    """One place in both views: components, drivers and rank among the hubs in each."""
    try:
        out = await scores.score_location(_db(request), loc_id, groups)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    if out is None:
        raise HTTPException(404, f"unknown location '{loc_id}'")
    return out


# ---------- admin (token) ----------

class LoadRequest(BaseModel):
    city: str
    state: str | None = None
    is_hub: bool = False


@app.post("/api/admin/locations")
async def admin_load_location(request: Request, body: LoadRequest,
                              x_admin_token: str | None = Header(default=None)):
    """Resolve and load a city (same code path the agent uses at question time)."""
    _require_admin(request, x_admin_token)
    try:
        return await Loader(_db(request)).ensure_location(body.city, body.state, body.is_hub)
    except LocationNotFound as e:
        raise HTTPException(404, str(e)) from e
    except DataUnavailable as e:
        raise HTTPException(502, str(e)) from e
    except Exception as e:  # admin-only: show the failure instead of a bare 500
        return JSONResponse({"error": type(e).__name__, "message": str(e)[:500],
                             "trace": traceback.format_exc().splitlines()[-12:]}, status_code=500)


@app.post("/api/admin/stations/{station_id}/load")
async def admin_load_station(request: Request, station_id: str,
                             x_admin_token: str | None = Header(default=None)):
    """Download one station and store its rows, whatever its coverage (for checks)."""
    _require_admin(request, x_admin_token)
    db = _db(request)
    st = await db.first("SELECT * FROM stations WHERE id = ?", station_id)
    if not st:
        raise HTTPException(404, f"station {station_id} is not in the stations table")
    loader = Loader(db)
    result, rows = await loader.measure_station(st, force=True)
    written = await loader.write_daily(station_id, rows)
    return {"station_id": station_id, "parsed_rows": len(rows), "written": written,
            "parsed_non_null": {e: sum(1 for r in rows if r[e] is not None)
                                for e in ("PRCP", "SNOW", "TMAX", "TMIN", "WSF5")},
            **result}


@app.get("/api/admin/stats")
async def admin_stats(request: Request, x_admin_token: str | None = Header(default=None)):
    """Row and NULL counts for the Stage 1 data report."""
    _require_admin(request, x_admin_token)
    db = _db(request)
    q = {
        "nri_county": "SELECT COUNT(*) n FROM nri_county",
        "nri_hazard_status": "SELECT hazard, status, COUNT(*) n, COUNT(afreq) n_afreq "
                             "FROM nri_hazard GROUP BY hazard, status ORDER BY hazard, status",
        "stations": "SELECT COUNT(*) n, SUM(is_usw) usw FROM stations",
        "station_data": "SELECT COUNT(*) n, SUM(passes_gate) passing, SUM(daily_loaded) loaded "
                        "FROM station_data",
        "daily_obs": "SELECT COUNT(*) n, COUNT(prcp_mm) prcp, COUNT(snow_mm) snow, "
                     "COUNT(tmax_c) tmax, COUNT(tmin_c) tmin, COUNT(wsf5_ms) wsf5 FROM daily_obs",
        "locations": "SELECT status, is_hub, COUNT(*) n FROM locations GROUP BY status, is_hub",
        "disasters": "SELECT COUNT(*) n, COUNT(DISTINCT county_fips) counties FROM disasters",
        "unjoined_fips": "SELECT l.id, l.county_fips FROM locations l "
                         "LEFT JOIN nri_county c ON c.stcofips = l.county_fips "
                         "WHERE c.stcofips IS NULL",
    }
    return {k: await db.all(sql) for k, sql in q.items()}


# ---------- agent ----------

async def _answer(env, db, body: ChatRequest, gate: dict, emit=None) -> tuple[int, dict]:
    """One question after the limits passed: session, tool loop, checks, save, and the cap
    correction. Returns (HTTP status, JSON body). Shared by /api/chat and /api/chat/stream."""
    t0 = time.perf_counter()
    model = getattr(env, "GEMINI_MODEL", None) or "gemini-3.8-flash"
    llm = Gemini(str(env.GEMINI_API_KEY), str(model))
    try:
        sid = body.session_id or sessions.new_id()
        history, context, exists = await sessions.load(db, sid)
        if body.session_id and not exists:
            sid = sessions.new_id()  # session ids are made by the server, never chosen
        if emit:
            await emit("session", session_id=sid)
        today = datetime.now(timezone.utc).date()
        last_obs = await db.first("SELECT MAX(last_obs_date) AS d FROM locations "
                                  "WHERE is_hub = 1")
        toolbox = Toolbox(db, today, lambda d: Loader(d, today))
        try:
            out = await run_turn(llm, toolbox, body.message, history, today,
                                 (last_obs or {}).get("d"), context, emit)
        except GeminiError as e:
            print(f"gemini failed: {e}")
            return 503, {"error": "model_unavailable", "session_id": sid,
                         "message": "The language model is not answering right now. Please "
                                    "try again in a minute.",
                         "model_calls": llm.trace}
        ms = int((time.perf_counter() - t0) * 1000)
        resp = ChatResponse(session_id=sid, answer=out["answer"], grounding=out["grounding"],
                            tools=out["traces"], timings_ms={**out["timings_ms"], "request": ms},
                            model=str(model), model_calls=llm.trace,
                            facts=list(toolbox.facts.facts.values()),
                            charts=toolbox.facts.charts)
        await sessions.save(db, sid, body.message, resp.answer.model_dump(mode="json"),
                            toolbox.notes.places, [t.model_dump() for t in out["traces"]],
                            out["grounding"].ok, ms)
        return 200, resp.model_dump(mode="json")
    finally:
        await limits.settle(db, gate, llm.calls)


def _blocked(gate: dict) -> JSONResponse:
    b = gate["blocked"]
    return JSONResponse(b["body"], status_code=b["status"],
                        headers={"Retry-After": str(b["retry_after"])})


@app.post("/api/chat", response_model=ChatResponse)
async def chat(request: Request, body: ChatRequest,
               x_admin_token: str | None = Header(default=None)):
    """One question to the agent. Limits first (per address, and the daily cap on model
    calls), then the tool loop, the checks, and the session."""
    env, db = request.scope["env"], _db(request)
    gate = await limits.check(env, db, request.headers, _is_admin(request, x_admin_token))
    if "blocked" in gate:
        return _blocked(gate)
    status, payload = await _answer(env, db, body, gate)
    return JSONResponse(payload, status_code=status)


def _keep_alive(task) -> None:
    """Let the agent task finish (cap correction, session save) even if the reader goes
    away: registered with the Worker's waitUntil, as the SDK does for websockets."""
    try:
        from pyodide.ffi import create_proxy
        from workers import wait_until
    except ImportError:  # tests, outside the Workers runtime
        return
    proxy = create_proxy(task)
    task.add_done_callback(lambda _: proxy.destroy())
    wait_until(proxy)


def _sse(event: dict) -> str:
    return f"data: {json.dumps(event, separators=(',', ':'))}\n\n"


@app.post("/api/chat/stream")
async def chat_stream(request: Request, body: ChatRequest,
                      x_admin_token: str | None = Header(default=None)):
    """The same question as /api/chat, answered in steps (server-sent events):
    session, status, tool_start, tool_done, facts (facts and charts from code, before the
    model writes), then answer (the full ChatResponse, sent only after the checks) or error,
    and done. The limits are checked before the stream starts, so a 429 stays a 429."""
    env, db = request.scope["env"], _db(request)
    gate = await limits.check(env, db, request.headers, _is_admin(request, x_admin_token))
    if "blocked" in gate:
        return _blocked(gate)
    queue: asyncio.Queue = asyncio.Queue()

    async def emit(kind: str, **data) -> None:
        await queue.put({"type": kind, **data})

    async def produce() -> None:
        try:
            status, payload = await _answer(env, db, body, gate, emit)
            if status == 200:
                await emit("answer", response=payload)
            else:
                await emit("error", status=status, **payload)
        except Exception as e:
            print(f"stream failed: {traceback.format_exc()[-1500:]}")
            await emit("error", status=500, error="internal_error",
                       message=f"Something went wrong on our side ({type(e).__name__}). "
                               "Please try again.")
        finally:
            await queue.put(None)

    task = asyncio.ensure_future(produce())
    _keep_alive(task)

    async def events():
        while True:
            item = await queue.get()
            if item is None:
                yield _sse({"type": "done"})
                return
            yield _sse(item)

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"cache-control": "no-cache, no-transform",
                                      "x-accel-buffering": "no"})


@app.post("/api/admin/limiter-check")
async def limiter_check(request: Request, x_admin_token: str | None = Header(default=None)):
    """Calls the rate limiter with a throwaway key, to show it works from Python."""
    _require_admin(request, x_admin_token)
    env = request.scope["env"]
    binding = getattr(env, "CHAT_LIMITER", None)
    key = "limiter-check-" + sessions.new_id()
    results = []
    for _ in range(10):
        try:
            results.append(await limits.rate_ok(env, key))
        except Exception as e:
            results.append(f"{type(e).__name__}: {e}")
    return {"binding_found": binding is not None, "binding_type": str(type(binding)),
            "results": results}


@app.get("/api/chat/{session_id}")
async def chat_history(request: Request, session_id: str):
    if len(session_id) != 32 or any(c not in "0123456789abcdef" for c in session_id):
        raise HTTPException(400, "session_id must be 32 lowercase hex characters")
    return {"session_id": session_id, "turns": await sessions.turns(_db(request), session_id)}


# ---------- static UI ----------

@app.get("/{path:path}")
async def frontend(path: str, request: Request):
    """Catch-all: serve the static UI from Workers Static Assets. An unknown /api path is a
    404, not the page."""
    if path == "api" or path.startswith("api/"):
        raise HTTPException(404, "unknown API route")
    resp = await request.scope["env"].ASSETS.fetch(f"https://assets.local/{path}")
    body = await resp.bytes()
    return Response(content=body, status_code=resp.status,
                    headers={"content-type": resp.headers.get("content-type") or "text/html"})

