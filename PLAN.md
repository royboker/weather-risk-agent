# Weather Risk Agent: plan v1 (we decide stage by stage)

> **Working log.** Written as we went: each section records what was planned, decided or measured at that point, and later sections record what changed. For the system as built, read README.md and ARCHITECTURE.md.

## Decisions
1. Cloud: your Cloudflare account, Workers Paid. Deploy with wrangler.
2. Runtime: Python Worker + FastAPI, D1 binding, Gemini over REST. The fallback is Cloudflare Containers.
3. DB: Cloudflare D1 (SQLite). UI: React + Vite + Tailwind, served by the same Worker (shadcn was planned but not used; see Stage 5).
4. Model: gemini-3.8-flash. The agent loop is split: tools first, then one schema-only final request, plus a guard.
5. NEW: any US city can be asked about. Code picks the county and NOAA station, never Gemini.
6. NEW: FEMA NRI is preloaded for all 3,232 counties. NOAA is loaded per city, either ahead of time or at question time, and cached in D1.
7. NEW: empty is not zero. A missing value is NULL with a reason, never 0.

## Answers (22 Dec)
- Q1 Hub vs city: cache but don't rank. Rankings use only is_hub cities, and an analyst can promote a city to a hub explicitly.
- Q2 Seed hubs (30):
  - Midwest: Chicago, Minneapolis, Indianapolis, Columbus, Kansas City, St. Louis, Detroit, Milwaukee, Omaha
  - South: Dallas, Houston, Miami, Atlanta, Memphis, Louisville, Nashville, Charlotte, Jacksonville, New Orleans, San Antonio
  - West: Denver, Los Angeles, Phoenix, Seattle, Salt Lake City, Las Vegas
  - Northeast: Newark, Philadelphia, Boston, Allentown
- Q3 Window (corrected 22 Dec):
  - The score uses complete years 2016-2025 only. A partial 2026 is missing most of December and biased the snow rates.
  - Data is stored through the latest 2026 day. "Last year" = calendar 2025. Alerts were to use the rolling 365 days to last_obs_date (not built).
- Q4 Ambiguous city: pick the largest by population, state the assumption and list the alternatives. The analyst corrects with a follow-up.
- Q5 Stations: within 50 km, at most 3 tries, real coverage of at least 90%. Otherwise keep the best and flag the gaps. With no station in range, answer FEMA-only and say why.
- Q6 OpenFEMA: fetched per county on first load and cached in D1.

## Verified for this design (22 Dec)
- NRI: 3,232 counties, read in pages of 2,000. `*_RISKR` separates "Not Applicable" (Denver hurricane), "Insufficient Data" and a real 0 ("No Rating", Miami winter).
- Open-Meteo geocoding: any US city gives lat/lon, state, county and population ("Springfield" returns MO, IL, MA, OH, TN).
- County FIPS: FEMA NRI point-in-county works from Workers (about 0.3 s). Census and FCC work from a laptop but block Cloudflare Workers.
- NOAA GHCN-Daily station list (11 MB) and inventory (36 MB) are downloadable for the station picker.
- Caveat (your note): the inventory only shows which years a station reported, not how many days are missing. A years-only rule picks Chicago Midway (6% of snow days) over O'Hare (100%), so real coverage has to be counted after download.

## Stage 0: spike. DONE (commit a54ebd8)
- FastAPI on a Python Worker, D1 (about 60-80 ms/query), static assets, and gemini-3.8-flash schema output plus function calling all verified.
- Full loop: tools + schema on every request worked 1 of 5 times (it loops). Split loop worked 5 of 5 times, about 9 s, with grounded numbers.

## Stage 1: data + DB. DONE (commit 4dc75d1)
1. Remove the /api/spike routes and the spike table.
2. D1 schema (migrations): nri_county, stations, locations, daily_obs, disasters, source_log.
3. Preload NRI for all 3,232 counties: AFREQ, EVNTS, RISKS and RISKR for HRCN, IFLD, CFLD, TRND, WNTW, ISTM, SWND, HAIL, CWAV.
4. Preload NOAA's US station inventory: lat/lon, a first-order (USW) flag, and first/last year per element (SNOW, PRCP, TMIN, TMAX, WSF5).
5. One function, `ensure_location(city, state?)`, used both ahead of time (seed script) and at question time (agent tool):
   - cache hit in locations: return immediately
   - geocode with Open-Meteo (US only, state filter, else largest population, alternatives kept)
   - county FIPS from FEMA NRI point-in-county (about 0.3 s), Census fallback. Census and FCC both block Cloudflare Workers, so FCC was dropped.
   - station picked by code in two steps:
     - shortlist from the inventory: within 50 km; ranked by temperatures, then gusts (WSF5), then USW, then distance
     - verify after download: count real coverage per element (days with a value / days in the window). Under 90%, try the next candidate (max 3).
     - if none passes, keep the best one and flag which elements are missing. The reason and coverage per element are stored.
   - NOAA daily 2016-01-01 to the latest available day of 2026, saved to daily_obs
     - written to D1 in batches of multi-row INSERTs, each under the 100-parameter limit
     - the location records last_obs_date (used by the alert job)
   - OpenFEMA for the county, cached
   - source_log records the URL, fetched_at, row counts, coverage per element and load duration for every load
6. Seed run: the 30 hubs (Q2) go through the same function, so the demo is instant and the code path is proven.
7. Null policy, applied everywhere:
   - NOAA missing day = NULL. Rates divide by days with data and report coverage %; coverage under 80% is flagged.
   - An element the station never measures (often wind gust) = "not measured", not 0.
   - NRI: "Not Applicable" always has a NULL frequency (hazard n/a). "No Rating" has a frequency, usually 0 (304 of 377) but up to 3.2/yr, so use the number. "Insufficient Data" only occurs in territories (PR, GU, AS, MP, VI).
8. Done when: NRI and stations are in D1, the 30 seed hubs have data from 2016 to 2026, and a brand-new city loads end to end with a second ask served from cache. Null counts get reported.
9. Measure: end-to-end time for a brand-new city (geocode, FIPS, each station tried, NOAA fetch, D1 write) on the deployed Worker, plus the cached second ask. Report it per step.

### Stage 1 results (deployed D1, 22 Dec)
- NRI: 3,232 counties, 29,088 hazard rows. 3,645 null frequencies are kept NULL, with status (e.g. hurricane: 747 not_applicable, 167 no_rating, 88 insufficient_data).
- Stage 2 rule: use afreq whenever it is not NULL, whatever the rating. NULL + not_applicable = n/a. Territories are out of scope.
- Stations: 13,215 US stations (600 USW).
- Hubs: 30 loaded, all FIPS join to NRI. 26 ready, 4 partial on SNOW only:
  - New Orleans 20.9%, Phoenix 44.8%, Miami 80.4%, Jacksonville 88.4%. Warm-climate stations leave snowfall blank, and blank stays NULL.
- Checks:
  - Chicago: Midway rejected (SNOW 5.7%), O'Hare chosen.
  - Denver: DEN chosen (Stapleton has no gusts).
  - St. Louis: city 29510, not the county.
  - Midway: D1 counts equal the parsed counts (3,992 rows, 208 SNOW values, 3,784 NULL). The API returns null, and a real 0 stays 0.
- daily_obs: 135,716 rows. OpenFEMA: 476 weather declarations in 33 counties.
- Timing (deployed):
  - brand-new city (Boise): 7.5 s = NOAA 5.4 s + D1 batch write 0.86 s + OpenFEMA 0.6 s + county 0.3 s + geocode 0.09 s
  - cached second ask: 0.11 s
  - hub loads averaged 12.9 s (3.2-39.3 s). Worst case is 3 station tries plus slow NOAA (Atlantis, FL: 42 s, one NOAA call 27 s).
- Option for Stage 3: download the shortlisted stations concurrently, and show the UI a "loading new city" state.
- Acceptance on remote D1: Denver DEN 2025 = 26 snowfall days of 364 with a value (7.1%), matching the kickoff.
- Not found returns 404 with a clear message (nonsense name, unknown state, Denver in TX).
- Tests: 19 pytest cases for the core rules (null handling, coverage window, Midway case, ambiguity, ranking, batching).
- Rules added during the build (for your review):
  - gusts flagged, not required
  - a station with no data for 60+ days fails the gate
  - gusts rank ahead of airport status in the shortlist
  - county from FEMA's point lookup
  - a failed upstream lookup is never cached
- Open: the preload requires SNOW across 2016-2025. That dropped LAX and Downtown LA (they stopped reporting snow around 2019-2020), so LA uses UCLA, which has no gusts.
  - Miami tried MIA first: SNOW only 20.5% over the decade, though 2025 is 359/365.
- Carry forward:
  - a failed load writes no source_log rows (they are written in the final batch)
  - nothing refreshes station_data / last_obs_date yet (needed by the Stage 7 alert)
  - Boise, Springfield and Atlantis are cached in prod, so use a new city for a live demo

## Stage 2: hub scoring in two views. DONE (commits 4c26b7e, 3edf06a)
- **Change (22 Dec):** the hit-chance model is removed everywhere. Facility data is unknown; only how often each hazard happens in the area is known.
- **Data view (main):** hazard events per year in the hub's area, a plain sum with no weights.
  - Snow: days with >= 10 cm of snow at the hub's NOAA station, 2016-2025 (complete years only).
  - Ice storm, hurricane, inland flood, coastal flood, tornado, hail, strong wind: FEMA NRI annualized frequency for the county.
  - Units: ice storm and inland flood are event-days, the others events. Coastal flood is modelled by FEMA.
  - Live check: Philadelphia 21.7, Kansas City 20.4, Dallas 20.1, Miami 8.9.
- **Estimate view (second, labelled ours):** the same counts x one weight per hazard, compared with a heavy snow day (= 1).
  - Weights: hurricane 4, ice storm 0.75, tornado 0.35, inland flood 0.3, coastal flood 0.2, strong wind 0.15, hail 0.1.
  - Our judgement, not measured. Live: Philadelphia 6.27, Minneapolis 6.11, Dallas 4.22 (13th).
- **Schema:** every result has separate `data` and `estimate` blocks, data first. Each block has its own name, unit, basis, is_estimate flag, total, rank, drivers, sensitivity and components. Weights never appear in the data block.
- **No double counting:** FEMA winter weather, cold wave and NOAA rain/gust days are excluded.
- **Empty is not zero, in both views:**
  - not_applicable counts 0 and is labelled n/a
  - any other missing value is unknown, which marks the result incomplete and keeps it out of the ranking
  - a missing snow-threshold count raises an error
  - equal totals share a rank
- **Sensitivity:**
  - data view: the snow threshold at 5 and 15 cm (its only choice)
  - estimate view: each weight halved and doubled (the range), plus snow thresholds
  - doubling every weight together leaves the estimate ranking unchanged (checked live)
- **API:**
  - `GET /api/method`: data sources first, then weights, then exclusions, limits and unknowns
  - `GET /api/scores?region&groups&sort=data|estimate&sensitivity&components`
  - `GET /api/scores/{id}?groups`: both views, rank among hubs in each; a non-hub gets the rank it would have if added
- **Limits (docs, `/api/method`, answers):**
  - data is per county, not per hub
  - one storm can count under several hazards
  - each hazard is measured over a different number of years (hurricane 172 Atlantic, ice storm 68, tornado, wind and hail 38, inland flood 28, snow 10; coastal flood modelled)
  - units differ (events, event-days, station snow days)
  - the snow threshold is our choice
  - the weights are our judgement
- **Unknowns for investment decisions (config, API, docs):**
  - hub importance (volume, revenue, customers)
  - what protection costs and how much it would reduce losses
  - the facility itself (elevation, flood zone, building, existing protection)
  - exposure beyond the county (routes, carriers, suppliers)
  - severity of individual events
- **Periods of record (fixed 22 Dec):**
  - Where FEMA's EVNTS / AFREQ is the same in every county, that ratio is used: inland flood 28 (all 3,196 counties; Dallas 129 / 4.607), hail 38.
  - The Dec 2025 methodology text says 26 and 37, which does not match its own data.
  - For tornado and hurricane the ratio varies by county (Dallas tornado about 79 years), so it is not a period of record; the methodology text's figures (38, 172) are shown as unconfirmed by the data.
  - A test pins 28 and 38 to Dallas's EVNTS / AFREQ.
- **Investment shortlist (Option B, approved 22 Dec):**
  - The data leads: the 5 hubs with the most events per year (ties at the cut kept). Live: Philadelphia, Kansas City, Dallas, Newark, Chicago.
  - A separate "worth a look" line, labelled as from our estimate: hubs outside the shortlist that the estimate ranks in its own top 5 and at least 3 places above their data rank. Live: Minneapolis (2 vs 6), Boston (3 vs 13).
  - Each hub carries reasons (top counts with source, estimate rank and range, data flags), and the response ends with the unknowns.
  - `GET /api/shortlist?region&groups&n`
- **Checks:** 43 pytest tests pass; live equals offline for all 30 hubs; no old term appears in any live response.
- **Write-up:** `docs/stage2-scoring.md` (generated from the live API).
- **Consequence for Stage 7 alerts:**
  - The score is frozen: complete years 2016-2025 plus static FEMA data cannot change until 2027, so diffing score snapshots would never fire.
  - The alert will use the rolling 365 days to last_obs_date instead (the Q3 answer): heavy-snow days and other NOAA counts against the hub's 2016-2025 baseline, snapshotted after each data refresh.

## Stage 3: agent + API. DONE and deployed (commit 8ca346e, 22 Dec)
- **Speed and clarity follow-up (22 Dec):** after the first tool round, go straight to the final answer; `AgentAnswer.needs_more_data` asks for another tool round (at most 3). Simple questions take 2 Gemini calls instead of 3. Shorter text (data 2-3 sentences, estimate 1-2; the rest is in the facts table). Fact labels name their unit, and a code check sends "event-days" on anything but ice storm and inland flood back for repair. The docs say the number check doesn't prove a number belongs to the right city, which is why the UI shows the facts table from code. Thinking caps on every call and 15 s / 45 s timeouts with one retry. Evals 11/11: median 19.9 s with 33 calls before; 12.1 s and 18.1 s with 24-25 calls after (Gemini's own speed varies; see design doc section 11).
- **Code review fixes (22 Dec):** 14 review findings and one found by the evals, each with a test (pytest 93 passed). The main ones: placeholder answers are never shown; the daily cap is reserved atomically; session turns are numbered by the database; numbers like "3x" and month-name dates are checked correctly; follow-up suggestions are checked; Gemini network errors give a 503 instead of a 500; state-less hub questions keep their other-state alternatives (migration 0003); low station coverage makes the uncertainty high. The first eval run after the fixes was 8/11 and led to one more fix (a "vs." false positive in the unit check); the next two runs were 11/11, median 17.8 s and 17.9 s, nearly all of it Gemini (design doc section 12).
- **Design fixes from the review (22 Dec), all built:**
  1. Limits on the public URL: 6 questions a minute per address (Workers Rate Limiting binding, address hashed) and a global cap of 1,500 Gemini calls a day (D1 `usage_daily`); 429 with a clear message and Retry-After. Both numbers are our choice.
  2. No assignment example (Dallas or any other) in the system prompt or tool texts; the rules are general, and a test checks the declarations.
  3. Numbers come only from this turn's tool results; follow-ups call the tools again (the prompt and the number check agree).
  4. The number check also allows numbers from the user's question, our settings (10 cm, the weights, thresholds) and years.
  5. compare_places and area_hazard return the difference and the ratio as facts; Gemini does not calculate.
- **Built (22 Dec):** agent/models.py, facts.py, grounding.py, prompt.py, gemini.py, tools.py, loop.py, limits.py, sessions.py; core/areas.py, compare.py, weather.py; `POST /api/chat`, `GET /api/chat/{session_id}`, admin `POST /api/admin/limiter-check`. 68 tests pass.
- **Live checks (deployed):** Denver 2025 26/364 = 7.1%; Miami vs Houston 6.55 vs 9.09 with differences and ratios; Dallas data #3 (hail, inland flood, strong wind), estimate #13 (8-14); Midwest winter Minneapolis, Detroit, Milwaukee; tornado eastern US 0.228 vs Texas 0.525 (20.4% vs 40.8%, 806 and 254 counties); shortlist + worth a look; a follow-up ("the second one") resolved from the session; out of scope declined; a new city (Tampa) loaded end to end. All grounded without fallback.
- **Speed:** thinking budgets (final 1,024 tokens, later tool rounds 256) took typical answers from 30-57 s to 15-20 s; "low" thinking level is not a cap.
- **Flow:** `POST /api/chat` -> tools phase (no schema) -> guard (at first 6 rounds, now at most 3 tool rounds; a repeated call closes the tools) -> final request with the `AgentAnswer` schema and no tools -> code checks -> one repair -> code-built fallback.
- **Pydantic everywhere:**
  - tool inputs, from which the Gemini declarations are generated and against which the arguments are validated
  - the answer Gemini returns (`AgentAnswer`)
  - the API (`ChatRequest`, `ChatResponse`, `ChatAnswer`)
  - nested schemas checked against gemini-3.8-flash in the scratchpad (22 Dec): they work
- **8 tools** at first (11 after the review fixes below added weather_by_year, hubs_weather and unscored_hazards):
  - rank_hubs, place_score, compare_places, weather_stat
  - area_hazard (new: states and regions; the average county and the highest counties, never totals; chance = 1 - e^(-frequency) only when asked; snow only per city)
  - investment_shortlist, disaster_history, describe_method
- **Weather stat:** "days with snowfall" = snowfall > 0, divided by days with a value. Acceptance case: Denver 2025 = 26 of 364 = 7.1%. The 10 cm rule is only for heavy_snow_days.
- **Facts:** every number is a code-made fact with an id, view (data or estimate), source and period. Gemini cites ids, code fills the values and checks every number in the text, and an estimate fact can never sit in the data block.
- **Answer:** `data` (required, first) and `estimate` (null when it does not apply), plus code-added sources, basis, limits, unknowns and uncertainty.
- **Sessions:** D1 migration 0002. The last 6 turns go to Gemini as text plus the places mentioned; numbers are always re-fetched.
- **Decisions:** all answered on 22 Dec; see section 9 of the design doc.

## Stage 5: UI. Built and deployed (22 Dec)
- React + Vite + Tailwind in `web/`, built into `public/` and served straight from static assets (only `/api/*` runs the Python Worker). No shadcn: a few hand-built parts, IBM Plex Sans self-hosted, no map, voice or weights panel.
- First screen: a clean chat: "Which places face the most weather hazards?", one line, six example questions (the four from the brief, investment, tornado east vs Texas) and the question box. The 30-hub table was removed: a ranking appears only as an answer.
- The 30 hubs are sample cities we chose (the brief has no hub list). The prompt, tools and notes say "30 sample hubs"; every answer with a hub rank shows one line from code: "Ranks are among 30 sample hubs, chosen by us because the brief has no hub list." An eval check fails any answer that says "company's hubs".
- "Uncertainty: low" became "Data coverage" (good / partial / poor), about missing data only, shown with the data. The estimate has its own "Uncertainty of this estimate" (our weights; rank ranges). "Could also mean X" is an assumption.
- A ranking next to a named city shows the top 5 and that city (with rank numbers), not every hub. Facts table: 5 rows, then "Show all". Hazard facts largest first; zeros in a chart on one line; on a phone the source line is one line. Prompt caps the summaries at 60 and 40 words.
- Streaming: `POST /api/chat/stream` (server-sent events). Steps first (each tool as it runs), then the facts and charts from code as soon as the tools finish, then the text only after it passes the checks. `/api/chat` is unchanged (the evals use it). Limits are checked before the stream starts, so a 429 is still a 429; the agent runs in a task kept alive with waitUntil, which also corrects the cap reservation and saves the session.
- Charts are built by code from fact ids: one view per chart, so data and estimate never share bars. Data is solid blue; our estimate is ochre hatching with the label "Our estimate, not measured". Missing values show "no data", never a zero bar.
- Facts table: the main rows (marked by code) that the checked text cites, up to 12; "show all" for the rest. Repeated facts and charts are dropped.
- Phone: one column, the data before the estimate. Limits collapsed. Clear messages for the rate limit, the daily cap, the model failing, a dropped connection and no network.
- Facts now round half up (15.475 -> 15.48), the same as the UI.
- The tick says "Numbers in the text were checked against the figures from code" (not "every number matches": the check also allows question, settings and year numbers). A fallback answer hides its list-of-facts summary; an answer with no facts (out of scope) is plain text.
- Tested in Chrome on the deployed site: desktop (four questions, a typed follow-up, filters, keyboard focus, no console errors) and a 390 px frame (the window resize had no effect): the investment question, the ranking, a real 429, and stubbed model, dropped-stream, network and fallback cases. Evals 11/11 twice on the new server code.
- Build: `public/` is not in git. `sh scripts/build-ui.sh` builds it (npm ci the first time, then vite), and wrangler runs it before every dev run and deploy. Checked from a fresh clone.

## Password page (22 Dec)
- One shared site password, no accounts, kept as the Cloudflare secret SITE_PASSWORD (set by the user, never in code, docs or chat). Checked on the server before routing: every /api route needs the signed cookie (HMAC, HttpOnly, Secure, SameSite=Strict, 7 days) or the admin token; only /api/login is open. Constant-time compare; 10 wrong tries per address per hour (D1 table login_failures). A new password signs everyone out. With no password set, login says so and the API stays closed. Test: every route returns 401 without login.

## Review fixes (22 Dec)
- One hazard ranks every hub by that hazard alone ("highest tornado frequency" -> Houston 1.61, Chicago 1.04); before, the agent picked from the storm-group ranking. No estimate chart for one hazard: one weight can't reorder the hubs.
- Heat waves and wildfires: stored from FEMA (HWAV, WFIR) but not in the score: in our judgement heat rarely closes a hub, and wildfire is a yearly burn chance, not a count. A limit says so on every hub answer; asked about, the agent shows FEMA's numbers marked "not in the score" (Dallas: 19.11 heat wave event-days a year).
- Trends: a year-by-year tool (2016-2025) with a chart of every year, the averages of the two halves and the change; incomplete years are shown but left out of the averages; a limit says ten years is short and that FEMA has no yearly values.
- Rank the hubs by one weather measure in one year, and total snowfall in cm (2024: Denver 146.3 cm).
- Gulf Coast and East Coast use coastal counties only: FEMA coastal flooding at least once a year, with Florida split between its coasts. The answer says so. Most coastal counties are at 1.6 or more and inland ones near 0.01; a few tidal-river counties sit near the cut (Brevard FL 1.05 in, Lake FL 0.98 out), so the cut is our judgement.
- "Washington" is Washington, DC (the geocoder calls it "Washington D.C."; a stale cache row for Utah was removed). 100 of the 100 largest cities resolve to the right state, and they are loaded ahead of time (pipeline/preload_cities.py).
- A typo gets "Did you mean Philadelphia, PA?" from the places already loaded. Disaster answers name the events (one row per storm). A city measured at a station named for another town says so (Phoenix: Scottsdale airport, 23 km). The model's assumptions that repeat code's are dropped. A fall written without its sign ("down 3.6") passes the number check.
- Evals: 17 cases (6 new, checked on code output: tool arguments, charts, facts made, limits), 17/17 live.

## Code review fixes (22 Dec, evening)
- Login: each attempt is counted, in one D1 statement, before the password is checked, so guesses sent at once can't get past 10 an hour (checked locally: 30 parallel guesses, 10 checked, 20 refused); a right password gives its count back. A malformed cookie is a 401, not a 500.
- Charts: without a named city, each view charts its own top hubs (the estimate chart showed the data's top 10). Two places with equal values (one county) keep both charts: a repeat must be the same fact, not the same bar label.
- The model's assumptions are dropped only when they restate a place choice (city and state), not whenever they name the city.
- Hubs by weather in the current year: one period for all hubs, ending where most hubs' loaded records end (the median), not yesterday, so unloaded days don't count as gaps at every station and one hub loaded later can't move the end. On the live data: 2026 counted to 6 Dec, only Phoenix flagged (its station reported on 32% of days).
- UI: if a request fails after the figures arrive, the view says the explanation won't come, not "being written".
- 131 offline tests.

## Live test fixes (22 Dec, night)
- NOAA outage: on 22 Dec NOAA timed out (HTTP 524 after 125 s) on one station for six cities, and the loader saved the next-best station for good. Bozeman got a station with snow on 35% of days (0 heavy snow days a year) instead of USC00241044 (99%, 8.46 a year over the days it reported). Now each NOAA download is cut off at 35 s (125 of 133 answered within 28 s), a quick server error is tried once more, and if NOAA still doesn't answer for a station that could be chosen, nothing is saved: the answer says so and the next question tries again. Reloaded Bozeman, Toledo, Baltimore, Laredo, Bakersfield and Anaheim (1-13 s each); five now use the station that had failed, and Anaheim keeps Santa Ana (none of its three stations reports snow on half the days).
- A name typed without a state that matches only a small place, when a big loaded city has almost the same name, gets "Did you mean Houston, TX?" ("huston" had loaded Huston, ID).
- Disasters: each event gives its start and each declaration with its own date (Ida in New York began 1 Sep 2021: emergency declared 2 Sep, major disaster 5 Sep); the prompt says a start is not a declaration.
- 138 offline tests; evals add a misspelt city, a declaration date and Bozeman's snow.

## Method fix (23 Dec)
- FEMA's hail, strong wind and tornado figures are not counts of reports inside the county (NRI Technical Documentation, Dec 2025, sections 11.3, 18.3, 19.5): each report or path is spread over 80 km, counted in 49 km grid cells and scaled down so the national total matches the real number of events. A county gets the area-weighted average of its cells; tornado is a rate per km² times the county's area. The first limit and the area limit said FEMA counts events anywhere in the county; they now say this, and the method answer gives it per hazard. No figure changed. 142 offline tests.

## Stage 4-8: where they ended
- 4 cloud: done. One Worker serves the API and the UI, with D1. The scheduled() handler is a stub and no cron trigger is set.
- 5 UI/UX: done (above).
- 6 evals: done. 142 offline tests and 21 agent cases (`evals/run_evals.py`), 21/21 on the live site.
- 7 bonus alerts and voice: not built.
- 8 docs: README.md, ARCHITECTURE.md and DESCRIPTION.md are written. The session export is still to do.
