"""Stage 0 spike: prove the stack before building on it.

Checks, one route each:
  /api/health        FastAPI runs on a Python Worker
  /api/spike/db      D1 binding works and rows convert to Python dicts
  /api/spike/llm     Gemini REST call; ?mode=schema|tools|both
                     schema: JSON-schema-constrained output, validated with Pydantic
                     tools:  function calling with parametersJsonSchema
                     both:   tools + response schema in one request (is it accepted?)
Everything else is served from ./public through the ASSETS binding.
"""

import json
import time

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field, ValidationError
from workers import WorkerEntrypoint, asgi, fetch

app = FastAPI(title="Weather Risk Agent")

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


class SpikeAnswer(BaseModel):
    """Toy version of the real answer schema, used only to prove validation works."""

    hub: str
    hazard: str = Field(description="One of: winter, hurricane, flood, storm")
    exposure_level: str = Field(description="One of: low, medium, high")
    reasoning: str


HUB_TOOL = {
    "name": "get_hub_score",
    "description": "Return the deterministic exposure score (0-100) of a hub for a hazard.",
    "parametersJsonSchema": {
        "type": "object",
        "properties": {
            "hub": {"type": "string"},
            "hazard": {"type": "string", "enum": ["winter", "hurricane", "flood", "storm"]},
        },
        "required": ["hub", "hazard"],
    },
}


def _env(request: Request):
    return request.scope["env"]


@app.get("/api/health")
async def health():
    return {"ok": True, "runtime": "python-worker"}


@app.get("/api/spike/db")
async def spike_db(request: Request):
    db = _env(request).DB
    t0 = time.perf_counter()
    await db.prepare(
        "CREATE TABLE IF NOT EXISTS spike (id INTEGER PRIMARY KEY, hub TEXT, snow_days INTEGER)"
    ).run()
    await db.prepare("INSERT INTO spike (hub, snow_days) VALUES (?, ?)").bind("Denver", 26).run()
    res = await db.prepare("SELECT hub, snow_days FROM spike ORDER BY id DESC LIMIT 3").all()
    rows = res.results  # the SDK already converts D1 results to Python lists/dicts
    return {"rows": rows, "row_type": type(rows[0]).__name__ if rows else None,
            "ms": round((time.perf_counter() - t0) * 1000, 1)}


@app.get("/api/spike/llm")
async def spike_llm(request: Request, mode: str = "schema"):
    env = _env(request)
    model = getattr(env, "GEMINI_MODEL", None) or "gemini-3.8-flash"
    body: dict = {
        "contents": [{"role": "user", "parts": [{"text":
            "How exposed is the Denver logistics hub to winter disruption? "
            "It had snowfall on 26 of 364 days in 2025 (NOAA station USW00003017)."}]}],
        "generationConfig": {},
    }
    if mode in ("schema", "both"):
        body["generationConfig"] = {
            "responseMimeType": "application/json",
            "responseJsonSchema": SpikeAnswer.model_json_schema(),
        }
    if mode in ("tools", "both"):
        body["tools"] = [{"functionDeclarations": [HUB_TOOL]}]

    t0 = time.perf_counter()
    resp = await fetch(
        GEMINI_URL.format(model=model),
        method="POST",
        headers={"content-type": "application/json", "x-goog-api-key": env.GEMINI_API_KEY},
        body=json.dumps(body),
    )
    data = await resp.json()
    ms = round((time.perf_counter() - t0) * 1000, 1)
    if resp.status != 200:
        return JSONResponse({"mode": mode, "model": model, "status": resp.status,
                             "error": data.get("error", data)}, status_code=502)

    parts = data["candidates"][0]["content"]["parts"]
    out = {"mode": mode, "model": model, "ms": ms,
           "function_calls": [p["functionCall"] for p in parts if "functionCall" in p]}
    text = "".join(p.get("text", "") for p in parts)
    if text and mode in ("schema", "both"):
        try:
            out["validated"] = SpikeAnswer.model_validate_json(text).model_dump()
        except ValidationError as e:
            out["validation_error"] = e.errors()
    elif text:
        out["text"] = text
    return out


class LoopAnswer(BaseModel):
    """Final answer of the full-loop spike: the score must be copied from the tool result."""

    hub: str
    hazard: str
    score: float = Field(description="Exactly the score returned by get_hub_score")
    source: str
    reasoning: str


def _fake_hub_score(hub: str, hazard: str) -> dict:
    """Stand-in for the real deterministic scorer (Stage 2). Fixed numbers so the test can check grounding."""
    return {"hub": hub, "hazard": hazard, "score": 72.4, "snow_days": 26, "days_with_data": 364,
            "source": "NOAA GHCN-Daily station USW00003017, calendar year 2025"}


@app.get("/api/spike/loop")
async def spike_loop(request: Request):
    """Full agent loop: model calls tool -> code runs it -> result goes back -> schema-checked answer."""
    env = _env(request)
    model = getattr(env, "GEMINI_MODEL", None) or "gemini-3.8-flash"
    # variant=both : tools + schema on every request (what we tested first)
    # variant=guard: same, but a repeated identical call (or the last step) triggers one
    #                final request WITHOUT tools, so the model must answer in the schema
    # variant=split: tools only while calling; schema only on the final request (diagnosis)
    variant = request.query_params.get("variant", "both")
    contents = [{"role": "user", "parts": [{"text":
        "How exposed is the Denver hub to winter disruption? Use the tool; do not invent numbers."}]}]
    trace = []
    seen_calls: set[str] = set()
    force_final = False
    schema_cfg = {"responseMimeType": "application/json",
                  "responseJsonSchema": LoopAnswer.model_json_schema()}
    for step in range(5):
        body: dict = {"contents": contents}
        if not force_final:
            body["tools"] = [{"functionDeclarations": [HUB_TOOL]}]
        if variant != "split" or force_final:
            body["generationConfig"] = schema_cfg
        t0 = time.perf_counter()
        resp = await fetch(GEMINI_URL.format(model=model), method="POST",
                           headers={"content-type": "application/json",
                                    "x-goog-api-key": env.GEMINI_API_KEY},
                           body=json.dumps(body))
        data = await resp.json()
        ms = round((time.perf_counter() - t0) * 1000, 1)
        if resp.status != 200:
            trace.append({"step": step, "ms": ms, "status": resp.status, "error": data.get("error")})
            return JSONResponse({"ok": False, "trace": trace}, status_code=502)

        content = data["candidates"][0]["content"]
        calls = [p["functionCall"] for p in content["parts"] if "functionCall" in p]
        trace.append({"step": step, "ms": ms, "final_forced": force_final,
                      "calls": [(c["name"], c.get("args")) for c in calls],
                      "has_thought_signature": any("thoughtSignature" in p for p in content["parts"])})
        if not calls and variant == "split" and not force_final:
            contents.append(content)  # model answered in prose; ask again with the schema only
            contents.append({"role": "user", "parts": [{"text":
                "Now return that final answer in the required JSON format."}]})
            force_final = True
            continue
        if not calls:
            text = "".join(p.get("text", "") for p in content["parts"])
            try:
                answer = LoopAnswer.model_validate_json(text)
            except ValidationError as e:
                return {"ok": False, "trace": trace, "validation_error": e.errors(), "raw": text}
            return {"ok": True, "model": model, "trace": trace, "answer": answer.model_dump(),
                    "score_grounded": answer.score == 72.4}

        # Gemini 3: send the model turn back verbatim (it carries thought signatures),
        # then one functionResponse per call, matched by id.
        contents.append(content)
        contents.append({"role": "user", "parts": [
            {"functionResponse": {"name": c["name"], "id": c.get("id"),
                                  "response": _fake_hub_score(**c["args"])}}
            for c in calls]})
        keys = {json.dumps([c["name"], c.get("args")], sort_keys=True) for c in calls}
        if variant == "guard" and (keys & seen_calls or step >= 2):
            force_final = True
        seen_calls |= keys
    return {"ok": False, "trace": trace, "error": "no final answer after 5 steps"}


@app.get("/{path:path}")
async def frontend(path: str, request: Request):
    """Catch-all: serve the static UI from Workers Static Assets."""
    resp = await _env(request).ASSETS.fetch(f"https://assets.local/{path}")
    body = await resp.bytes()
    return Response(content=body, status_code=resp.status,
                    headers={"content-type": resp.headers.get("content-type") or "text/html"})


class Default(WorkerEntrypoint):
    """Worker entrypoint: HTTP goes to FastAPI; cron goes to scheduled() (alerts, Stage 7)."""

    async def fetch(self, request):
        return await asgi.fetch(app, request, self.env, self.ctx)

    async def scheduled(self, controller, env, ctx):
        print("cron tick (alert job lands in Stage 7)")
