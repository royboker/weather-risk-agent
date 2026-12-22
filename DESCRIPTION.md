# Weather Risk Intelligence Agent

A chat agent that tells logistics analysts which US places face the most weather hazards, and why. Live at https://weather-risk-agent.royboker15.workers.dev (the password is sent separately).

## Approach

- **Code computes, the model explains.** Gemini picks from 11 tools and writes the answer in a fixed JSON schema. Before anyone sees it, code checks every number in the text against the facts the tools returned. A failed answer is rewritten once, then replaced by the figures alone.
- **Public data.** FEMA's National Risk Index (yearly hazard frequencies for every US county), NOAA daily station records, and OpenFEMA disaster declarations. A new city is matched to its county and the nearest good station, then cached.
- **Two views, kept apart.** The data counts hazard events a year, with no weights. "Our estimate" weights each hazard by how disruptive a typical event is. It is labelled as ours, drawn differently, and each rank comes with a range.
- **Each answer** gives the data first, with a facts table and charts built by code, the data coverage, the assumptions and the limits.
- **Checks.** 138 offline tests. 21 agent evals, run against the live site, all pass.
- **How it was built.** The first planning was done with Claude in a separate chat. The build was done stage by stage with Claude Code; the full session is included.

## Assumptions

- **30 sample hubs.** The brief has no hub list, so we chose 30 large US logistics cities. Every ranking says so, and the README explains how to load the real list.
- **A hub's exposure** is its county's FEMA frequencies, plus heavy snow days (10 cm or more, our threshold) at a NOAA station within 50 km, over 2016–2025.
- **The estimate's weights** are our judgement.
- **Heat waves and wildfires** are shown when asked but not scored. Heat rarely closes a hub, and FEMA's wildfire figure is a burn chance, not a count.
- **A city without a state** means the largest US place with that name, and the answer says so.

## Limits

- Frequency is not loss. The data counts events, not damage, and knows nothing about the facility or its protection.
- The data is per county, not per site, and one storm can count under several hazards.
- Ten years of station data is short for a trend, and FEMA has no yearly values.
- There are no forecasts, and the bonus alerts are not built.

## What I would do next

- Load the company's real hubs, with how much each one matters, so a ranking shows what is at stake.
- Add severity and loss (FEMA expected annual loss, NOAA storm damage), so that a small event doesn't count the same as a large one.
- Add alerts: a daily job that recomputes the scores, reads National Weather Service alerts, and notifies when a rank or an alert changes.
- Run the evals on every deploy, and replace the shared password with per-user access.
