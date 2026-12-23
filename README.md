# Weather Risk Intelligence Agent

A chat agent for logistics analysts. Ask which US places face the most weather hazards, and why, and it answers from public NOAA and FEMA data. Code computes every number; the language model (Gemini) only chooses what to look up and explains the result. Each answer shows the data first, then our own estimate, clearly labelled, with the facts table, charts, data coverage, assumptions and limits.

**Live:** https://weather-risk-agent.royboker15.workers.dev

The site needs a password. It is sent separately, with the submission.

More detail: [ARCHITECTURE.md](ARCHITECTURE.md) (how it works), [DESCRIPTION.md](DESCRIPTION.md) (one-page summary), [PLAN.md](PLAN.md) (the build plan and decisions, stage by stage).

## What you can ask

- "Which hubs in the Midwest are most exposed to winter disruption?"
- "Compare Miami and Houston in terms of hurricane and flood exposure."
- "What percentage of days in Denver last year had snowfall?"
- "Why is the Dallas hub's weather disruption risk high?"
- One hazard ("Which hub has the highest tornado frequency?"), a trend ("Did the risk in Chicago go up in the last 10 years?"), one year ("Which hub had the most snow in 2024?"), coasts ("Gulf Coast vs East Coast"), and where to look first for investment.
- Any US city, state or region, and follow-up questions ("and Houston?").

Out of scope: forecasts, places outside the US, and non-weather risks. Heat waves and wildfires are not in the score: that heat rarely closes a hub is our judgement, and FEMA's wildfire figure is a burn chance, not a count. Asked about, the agent shows FEMA's numbers and says so.

## The 30 sample hubs

The brief has no hub list, so we picked 30 large US logistics cities as sample hubs. Rankings are among these 30, and every answer with a hub rank says so in one line.

To use the company's real hubs:

1. Put the real list in `HUBS` in `pipeline/seed_hubs.py` (city and state for each).
2. Clear the old flags: `npx wrangler d1 execute weather-risk-db --remote --command "UPDATE locations SET is_hub = 0"`
3. Load the new hubs: `uv run python pipeline/seed_hubs.py --url https://<your worker>`. It loads each city through the same code the agent uses, then checks that every county joins to FEMA data.
4. Change the wording: `HUB_NOTE` in `src/app/agent/tools.py`, the hub sentences in `src/app/agent/prompt.py`, the `rank_hubs` and `hubs_weather` descriptions in `src/app/agent/models.py`, and the example questions in `web/src/App.tsx`. Ranks ("3 of 30") take the count from the data.

## Run it locally

You need Python 3.13+, [uv](https://docs.astral.sh/uv/), Node.js 20.19 or 22.12+ with npm, and a Gemini API key. Local runs use a local copy of the database (`--local`).

```sh
uv sync
cp .dev.vars.example .dev.vars     # then fill in the three values (below)
# load the data once: see "Load the data from scratch"
uv run pywrangler dev               # http://localhost:8787
```

`.dev.vars` (git-ignored) holds:

- `GEMINI_API_KEY`: your key.
- `ADMIN_TOKEN`: any long random string (`openssl rand -hex 24`). It is used by the admin routes, the data loader and the evals.
- `SITE_PASSWORD`: the password for your local site. Choose any value and sign in with it.

`pywrangler dev` builds the UI first. To build it on its own, run `sh scripts/build-ui.sh`, which builds `web/` into `public/` (not in git).

## Load the data from scratch

`db/seed/` is not in git, so build it from the public sources. Use `--local` for your machine and `--remote` for Cloudflare.

```sh
npx wrangler d1 migrations apply weather-risk-db --local

uv run python pipeline/build_nri_sql.py        # FEMA National Risk Index, every US county (incl. heat wave, wildfire)
uv run python pipeline/build_stations_sql.py   # NOAA GHCN-Daily station inventory
npx wrangler d1 execute weather-risk-db --local --file db/seed/nri.sql
npx wrangler d1 execute weather-risk-db --local --file db/seed/nri_hazard.sql
npx wrangler d1 execute weather-risk-db --local --file db/seed/stations.sql

uv run pywrangler dev                          # in a second terminal
uv run python pipeline/seed_hubs.py --url http://localhost:8787
uv run python pipeline/preload_cities.py --url http://localhost:8787   # optional, about 30 min
```

`seed_hubs.py` loads the 30 hubs: the county, the nearest NOAA station with good records, and ten years of daily weather. Any other city is loaded the same way the first time someone asks about it: a few seconds when its weather station is already loaded, usually under 15 seconds when it isn't. If NOAA doesn't answer within 35 seconds, nothing is saved, the answer says so, and the next question tries again. `preload_cities.py` loads the 100 largest US cities ahead of time (it took 27 minutes). `preload_cities.py --check` only checks that each name resolves to the right state (100/100).

## Tests and evals

```sh
uv run pytest                                                   # 138 tests, offline: no keys or network needed
uv run python evals/run_evals.py --base http://localhost:8787   # 21 agent cases against your local site
```

**Reviewers: run the evals locally, with your own keys.** Put your own Gemini key and admin token in `.dev.vars`, load the data and start the site (see "Run it locally" and "Load the data from scratch"), then run the command above. Without `--base`, the runner calls the live site, which needs our admin token, and that isn't shared. Our last run on the live site is in `evals/results/noaa_outage_fixes.json` (21/21).

Two cases depend on the date and on new data: Denver's "last year" is checked against 2025 (26 of 364 days), so it fails from 1 January 2027, and New York's last disaster changes if a newer one is declared.

The evals ask real questions and check the answers: the tools used and their arguments, key numbers against the data, the charts, units, length, data first, the sample-hubs note, limits, and out-of-scope handling. They read `ADMIN_TOKEN` from `.dev.vars` to get past the site password and the per-address rate limit. Results are saved in `evals/results/`.

## Deploy

```sh
npx wrangler d1 migrations apply weather-risk-db --remote
npx wrangler secret put GEMINI_API_KEY
npx wrangler secret put ADMIN_TOKEN
npx wrangler secret put SITE_PASSWORD     # you type it; it is never in the code or the docs
uv run pywrangler deploy                  # builds the UI, then deploys
```

On a new Cloudflare account, first create the database (`npx wrangler d1 create weather-risk-db`) and put its id in `wrangler.jsonc`.

## The site password

There is one shared password and no user accounts. The server checks it in constant time and sets a signed cookie (HttpOnly, Secure, SameSite=Strict) that lasts 7 days. Every `/api` route needs that cookie or the admin token, including the chat stream and the scores. Wrong passwords are limited to 10 per address per hour; each attempt is counted before the password is checked, so guesses sent at once can't get past the limit. Changing the password signs everyone out. The page itself is public, but it has no data: everything comes from the API.
