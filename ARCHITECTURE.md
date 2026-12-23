# Architecture

## Components

```
 Browser (React UI)
     |  static files: served by Cloudflare Static Assets, without the Worker
     |  /api/*: password gate, then FastAPI
     v
 Cloudflare Worker (Python, FastAPI)  ----->  Gemini (chooses tools, writes the text)
     |  agent loop, tools, scoring, checks
     |
     +-----> D1 (SQLite): FEMA county data, NOAA stations and daily weather,
     |       loaded places, chat sessions, usage counters
     |
     +-----> Public APIs, only the first time a place is asked about:
             Open-Meteo geocoding, FEMA NRI county lookup (Census as fallback),
             NOAA daily summaries, OpenFEMA disaster declarations
```

- **One Worker** serves everything, at one URL. Static files never start Python, so the page loads in about 30 ms.
- **D1** holds every number the agent uses. FEMA's National Risk Index (every county) and the NOAA station list are loaded once ahead of time. A city's county, station and ten years of daily weather are fetched the first time someone asks about it, then kept.
- **Gemini** (`gemini-3.8-flash`) never sees raw data and never calculates. It picks tools, then writes the explanation from the facts the tools returned.
- **Limits:** a password on every `/api` route, 6 questions a minute per address, and a daily cap on Gemini calls.

## Repository

```
src/main.py              Worker entry point
src/app/api.py           HTTP routes, the password gate, the chat stream
src/app/auth.py          site password, signed cookie, wrong-attempt limit
src/app/agent/           the agent: loop, tools, prompt, JSON models, facts, checks, sessions, limits
src/app/core/            pure code: scoring, hazard config and weights, weather metrics, areas, comparisons
src/app/services/        D1 access, loading a new place, scores
web/                     React + Vite + Tailwind UI (built into public/, not in git)
pipeline/                one-off loaders: FEMA NRI, NOAA stations, the 30 sample hubs, the 100 largest cities
db/migrations/           D1 schema
tests/                   142 offline tests
evals/                   21 agent cases, the runner, saved results
docs/                    stage design notes (scoring, agent design)
```

## Why D1

- It sits next to the Worker, so a query costs milliseconds and needs no connection setup.
- SQLite fits the data: about 3,200 counties, a station list, and daily rows only for the places people ask about.
- It came with the Workers plan: no extra service, account or secret.
- Trade-off: D1 isn't built for heavy analytics, and one write at a time per database is fine here. A larger product with many users loading cities at once would need a queue.

## How one question is answered

1. **Gate and limits.** The password gate checks the cookie (or the admin token for evals). Then the per-address rate limit runs, and 6 Gemini calls are reserved against the daily cap.
2. **Plan.** Gemini gets the question, the last turns of the session, and 11 tool definitions. It returns tool calls, all in one turn. The tools are: rank hubs (all hazards, a group, or one hazard), one place, compare places, a weather statistic, weather year by year, hubs by a weather measure in one year, a state or region (coasts use coastal counties only), the investment shortlist, disaster history, heat wave and wildfire (not scored), and the method.
3. **Tools run in code.** A tool loads the place if needed, reads D1, scores it, and returns *facts*: each has an id, a value, a unit, a source, a period, and the view it belongs to (data or estimate). Charts are built from the same facts.
   - The stream now sends the steps, then the facts table and charts. The user sees them before any text is written.
4. **Write.** Gemini writes the answer as JSON in a fixed schema: headline, data summary, estimate summary (or none), and the fact ids it used.
5. **Check.** Code checks the answer before anyone sees it:
   - every number in the text must match a fact (or the question, our settings, or a year)
   - units must be right
   - every cited fact id must exist
   - a fact cited in the wrong section is moved to its own view, so estimate figures never sit with the data
   One failure gets one rewrite. A second failure shows a code-built answer with just the main figures.
6. **Add what code owns.** Code adds the sources, the estimate's basis and uncertainty, the data coverage (good / partial / poor), the assumptions, the limits, and the sample-hubs note when a hub rank appears.
7. **Save and settle.** The turn is saved to the session, and the daily-cap reservation is corrected to the real number of calls. The stream sends the checked answer.

A question takes 2 Gemini calls and usually 6–15 seconds; a rewrite adds about 10 more. The facts table and charts appear several seconds before the text. A city nobody has asked about yet takes longer the first time: a few seconds if its weather station is already loaded, usually under 15 seconds if it isn't. Each NOAA download is cut off at 35 seconds. The 100 largest cities are loaded ahead of time.

## Main decisions and their trade-offs

- **Code computes, the model explains.** The language model can't add numbers or invent figures that reach the user unchecked. Cost: the agent can only answer what its tools cover, and it says so for anything else.
- **The data first, our estimate second and labelled.** The main ranking counts hazard events a year, with no weights. The severity-weighted estimate uses our own judgement, so it is shown separately, hatched, with the label "Our estimate, not measured" and a range for each rank. Cost: two numbers to read instead of one.
- **FEMA's per-county frequencies plus NOAA snow at the station.** FEMA gives comparable yearly frequencies for every county. For hail, strong wind and tornado these are not counts of reports inside the county: FEMA spreads each report or path over 80 km, counts them in 49 km grid cells, and scales the counts down so the national total matches the real number of events (NRI Technical Documentation, Dec 2025). NOAA gives real heavy-snow days (10 cm or more, our threshold) at the hub. Cost: a county value is not the facility itself; for storms it includes reports near the county, not only in it; and FEMA counts events, not their size or duration.
- **The number check matches values, not meaning.** It proves every number came from a fact. It does not prove the number is attached to the right city, which is why the facts table from code sits next to the text.
- **Streaming (server-sent events).** The steps, then the table and charts, arrive before the text, which waits for the checks. Cost: a long-lived request on the Worker, kept alive with `waitUntil`.
- **Places load on demand.** Any US city works, not just the hubs. Cost: the first question about a new city is slower, so the 100 largest are preloaded.
- **A NOAA failure saves nothing.** If NOAA doesn't answer for a station that could be chosen, the question says so and the next one tries again, so an outage never leaves a worse station behind. Cost: that one question has no weather figures for the new city.
- **Heat waves and wildfires are shown, not scored.** That heat rarely closes a hub is our judgement, not a measured fact, and FEMA's wildfire figure is a burn chance, not a count of events. Cost: a hub with extreme heat doesn't rank higher; every hub answer says this in its limits.
- **Coasts by coastal county.** "Gulf Coast" means counties with FEMA coastal flooding at least once a year, not whole states, so inland Texas doesn't dilute it. Cost: a cut-off of our choosing. Most coastal counties are at 1.6 or more and inland ones near 0.01, but a few tidal-river counties sit close to the cut, on both sides.
- **30 sample hubs.** The brief has no hub list, so we chose 30 large logistics cities. Every ranking says so, and replacing the list is one script (see the README).
- **One shared password.** It is simple for reviewers and blocks strangers from the data and the Gemini budget. Cost: no per-user access or audit, and the page shell (not the data) is public.

## Limits

- Hazard frequency is not loss: the data counts events, not their damage, and knows nothing about the facility, its importance, or its protection.
- FEMA's hail, strong wind and tornado figures are spread and scaled grid counts, not reports inside the county. A county gets the average of the 49 km cells it overlaps; for tornado that is a rate per km² times the county's area, so a large county gets more.
- FEMA's periods of record differ by hazard, and FEMA gives long-run averages only, so a trend can use only the NOAA station years (2016–2025, a short record). Snow comes from one station, and some stations have gaps, which shows as partial or poor data coverage.
- The estimate's weights are our judgement. Ranks can move when a weight is halved or doubled, so each one is shown as a range.
- There are no forecasts and no alerts yet.
