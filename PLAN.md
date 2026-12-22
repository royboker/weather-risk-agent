# Weather Risk Agent: plan v0 (draft, we decide stage by stage)

## What I verified today (22 Dec)
- All 4 sources answer without a key: NOAA daily (Denver 2025 = 26/364 snow days), FEMA NRI (467 fields), OpenFEMA, Open-Meteo (46/365).
- NRI nulls mean "not applicable", which is not the same as 0. Denver hurricane = null, but Miami winter = 0.
- `*_AFREQ` units differ per hazard (winter 13.7/yr vs hurricane 0.3/yr), so raw values can't be summed.
- Dallas NRI drivers: tornado 99.8, inland flood 99.6, winter 98.7. OpenFEMA shows 2021 ice-storm declarations, which is good evidence for "why Dallas".
- Python Workers are now GA and support FastAPI and D1. Workers Free allows only 10 ms CPU per request; network wait (D1, Gemini) does not count.
- Local tools: Python 3.14, uv, node 26, wrangler 4.168, docker, gh. All present.

## Decisions
1. DECIDED: Workers Paid. That gives 30 s CPU per request (up to 5 min), 1,000 subrequests, and Containers as a fallback. The 10 ms risk is gone.
2. DECIDED: Runtime A. A Python Worker running FastAPI, reading D1 through a native binding, with Gemini called over REST. The fallback is FastAPI on Cloudflare Containers. We deploy to your personal Cloudflare account with wrangler (you run `wrangler login` yourself).
3. DECIDED: DB is Cloudflare D1. It's free SQLite with the same schema locally and in the cloud. The data is small, mostly read and refreshed in batches.
4. DECIDED: UI is React + Vite + Tailwind/shadcn, served as static assets by the same Worker (one URL, no CORS).

## Stage 0: spike. DONE (about 75 min)
- Live at https://weather-risk-agent.royboker15.workers.dev: FastAPI on a Python Worker, D1 `weather-risk-db` (WEUR), static UI via ASSETS, a scheduled() hook.
- D1 rows arrive as Python dicts. A query takes about 60-80 ms from the edge, so batch reads and precompute.
- Cold start is about 1.4 s, the bundle is 9.5 MB (FastAPI + Pydantic), and the compatibility date is pinned to 2026-11-30 (local runtime limit).
- gemini-3.8-flash: the response schema works, function calling works, and tools + schema in one request is accepted.
- Latency is 1.7-6 s per call with thinking, versus about 0.5-0.9 s on 2.5-flash. Decide the thinking level in Stage 3.
- Stage 3 must pass the model's whole content (thought signatures) back after each functionCall.
- Full-loop test (tool call, our result, final answer):
  - tools + schema on every request: 1 of 5 ok (it loops on the same call).
  - split (tools while it calls them, then one final request with the schema and no tools): 5 of 5 ok and grounded, about 9 s.
- Stage 3 design: the split loop, plus a guard (a repeated call or the step limit forces the final request). To try: a submit_answer tool to save one call.
- The key lives only in `.dev.vars` and as a Worker secret (pushed through stdin, never printed).
- Spike routes are public and spend Gemini quota. Remove them in Stage 3.

## Stage 1: data + DB
- About 12 hubs, each with city, state, Census region, lat/lon, county FIPS and NOAA station (each station checked for coverage).
- Draft hubs: Chicago, Minneapolis, Indianapolis, Columbus, Kansas City, St. Louis, Detroit, Denver, Dallas, Houston, Miami, Atlanta.
- Offline Python ingest: NOAA 2016-2025 daily, NRI per county, OpenFEMA declarations. Stored in SQLite, then pushed to D1.
- Tables: hubs, daily_obs, nri_county, disasters, hub_metrics, scores (with as_of), score_history, sessions, messages, alerts.
- Nothing is called live at question time, so NOAA downtime can't break the demo. Each row records its source and fetched_at.

## Stage 2: deterministic scoring (pure Python, one module)
- Sub-scores: winter, hurricane, flood, storm (tornado, wind, hail), each 0-100, plus a weighted total with visible weights.
- Normalisation: percentile against all ~3,200 NRI counties (recommended), not min-max over 12 hubs.
- NOAA adds observed signal: disruptive snow days, heavy rain days, high-gust days, deep-freeze days, with coverage %.
- Primary KPI is hazard frequency, not FEMA RISKS, because RISKS mixes in losses and social factors (Dallas vs Denver).
- `score(hub, as_of)` returns the score plus its full breakdown. The agent and the alert job both use the same function.

## Stage 3: agent + API
- FastAPI endpoints: POST /api/chat, GET /api/hubs, GET /api/rank?hazard&region&weights, GET /api/hubs/{id}, GET /api/alerts.
- Gemini chooses from fixed tools (rank_hubs, compare_hubs, get_weather_stat, explain_score, get_disasters, list_hubs). The code computes every number.
- The final answer follows a JSON schema (Pydantic): answer, ranking/comparison, metrics cited with source/period/coverage, assumptions, uncertainty, follow-ups.
- Every answer is validated, with one retry if invalid. The grounding check fails any number that isn't found in the tool outputs.
- Follow-ups: session_id, with history kept in D1 (the Worker is stateless). Out-of-scope questions get an explicit refusal.

## Stage 4: cloud
- One Worker: /api plus static UI, a D1 binding, secrets, and a Cron Trigger for alerts. Deployed with `pywrangler deploy`.
- Local dev uses the same code against local D1 (`pywrangler dev`).

## Stage 5: UI/UX
- Chat on the left. Answer cards on the right: ranking bars, score breakdown, hub map, sources and coverage, assumptions.
- A weights panel re-ranks through /api/rank (deterministic, no LLM). Suggested follow-up chips. Voice through the browser Web Speech API.

## Stage 6: evals
- Layer 1: pytest on recorded fixtures (Denver 2025 = 7.1%, null handling, percentile math). No LLM.
- Layer 2: about 15 agent cases (the 4 example questions, follow-ups, out of scope) checking tool choice, numbers, source named and schema. Run with `python -m evals.run --url`.

## Stage 7: bonus
- Daily cron recomputes NOAA-based scores. If a score moves by at least the threshold, it writes an alert, posts a webhook and shows in the UI. A manual trigger is available for the demo.

## Stage 8: deliverables
- README with run steps, a 1-page description, ARCHITECTURE.md (components, repo tree, why D1), and the session export.

## Timeline (due Wed 23 Dec 10:00)
- 0 spike: 45m. 1-2 data + score: 3h. 3 agent + API: 3h. 5 UI: 3h. 6 evals: 1.5h. 7 bonus: 1.5h. 8 docs + deploy: 1.5h. Rest is buffer.

## Checked today
- [Python Workers GA](https://blog.cloudflare.com/python-workers-ga/), [FastAPI on Workers](https://developers.cloudflare.com/workers/languages/python/packages/fastapi), [D1 from Python](https://developers.cloudflare.com/d1/examples/query-d1-from-python-workers/)
- [Workers limits](https://developers.cloudflare.com/workers/platform/limits), [Gemini structured output](https://ai.google.dev/gemini-api/docs/structured-output)
