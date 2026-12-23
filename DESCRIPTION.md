# Weather Risk Intelligence Agent

A chat agent that tells logistics analysts which US places face the most weather hazards, and why. Live at https://weather-risk-agent.royboker15.workers.dev (password sent separately).

## Approach

- **Code computes, the model explains.** Gemini picks from 11 tools and answers in a fixed JSON schema. Code builds the facts table and charts and checks every number; a failed answer is rewritten once, then replaced by the figures alone.
- **Public data:** FEMA's National Risk Index (hazard frequencies per county), NOAA daily station records and OpenFEMA disaster declarations.
- **Two views.** The data counts hazard events a year, unweighted. "Our estimate", labelled as ours, weights each by how disruptive it is, with a range on each rank.
- **Built with Claude:** planned in a separate chat, then coded stage by stage in Claude Code (full session included). 142 offline tests and 21 agent evals pass.

## Assumptions

- **30 sample hubs**, since the brief has no list. Every ranking says so.
- **A hub's exposure** is its county's FEMA frequencies plus heavy snow days (10 cm or more) at a NOAA station within 50 km, 2016–2025.
- **Our judgement:** the estimate's weights, and that heat rarely closes a hub, so heat waves aren't scored. Nor is wildfire: it's a burn chance, not a count.
- **A city with no state** is the largest US place of that name; the answer says so.
- **Scope:** past weather hazards in the US. No forecasts.

## Limits

- Frequency is not loss, and FEMA's storm figures are not counts inside the county: it spreads hail, wind and tornado reports over 80 km and scales them. One storm can count under several hazards. Ten years is short for a trend.

## What I would do next

- Load the real hubs and their importance; add FEMA's expected annual loss.
- The bonus alerts (not built): notify when a score or a weather alert changes.
