# Stage 2: hub scoring in two views

All numbers come from the deployed `/api/scores`, `/api/shortlist` and `/api/method` endpoints
(30 hubs, window 2016-01-01..2025-12-31). On 23 Dec the all-hubs table (section 6) was checked against the live site again: every rank, total and range still matches. The config is `src/app/core/assumptions.py` and the code is
`src/app/core/scoring.py`.

Every answer shows the **data view first, with its source**, then the **estimate**, labelled as ours.
The two views are separate fields in every response (`data`, `estimate`).

## 1. Data view: hazard events per year

- **What it is:** the yearly counts of each hazard in the hub's area, added up with no weights.
- **Basis:** Published counts only: FEMA National Risk Index annualized frequency for the hub's county, and NOAA GHCN-Daily snowfall at the hub's station 2016-2025. No weights.
- **Unit:** events per year (event-days for ice storm and inland flood; days with >= 10 cm of snow at the hub's NOAA station for snow).
- **How to read it:** if one area has 10 events a year and another has 3, the first is more exposed.

| Hazard | Source | Unit | Period of record |
|---|---|---|---|
| Heavy snow | NOAA GHCN-Daily, hub station | days/yr with >= 10 cm snowfall | 10 years (2016-2025) at one station |
| Ice storm | FEMA National Risk Index | event-days/yr (49 km grid cell touching the county) | 68 years (FEMA methodology; EVNTS/AFREQ agrees) |
| Hurricane | FEMA National Risk Index | events/yr, county | 172 years Atlantic basin, 74 Pacific (FEMA methodology text; EVNTS/AFREQ varies by county) |
| Inland flood | FEMA National Risk Index | event-days/yr, anywhere in the county | 28 years (FEMA EVNTS/AFREQ, the same in every county) |
| Coastal flood | FEMA National Risk Index | events/yr, county (modelled by FEMA) | modelled, no period of record |
| Tornado | FEMA National Risk Index | events/yr, county (spread and scaled by FEMA, below) | 38 years (FEMA methodology text; EVNTS/AFREQ varies by county, Dallas about 79) |
| Hail | FEMA National Risk Index | events/yr, county (spread and scaled by FEMA, below) | 38 years (FEMA EVNTS/AFREQ) |
| Strong wind | FEMA National Risk Index | events/yr, county (spread and scaled by FEMA, below) | 38 years (FEMA methodology; EVNTS/AFREQ agrees) |

**How FEMA counts hail, strong wind and tornado** (NRI Technical Documentation, Dec 2025, sections 11.3, 18.3 and 19.5). These are not counts of reports inside the county:
- FEMA spreads each report (hail, wind) or path (tornado) over 80 km and counts the spread reports in a grid of 49 km cells.
- That overcounts, so FEMA scales the counts down until the national total matches the real number of events (for tornado, separately for three EF-scale groups).
- Hail and strong wind: the county gets the area-weighted average of the cells it overlaps, so its figure includes events near the county, not only in it.
- Tornado: the scaled count becomes a rate per km², multiplied by the county's area, so a larger county gets a higher figure.
- Ice storm uses the same 49 km cells (event-days); inland flood counts event-days anywhere in the county.

**Periods of record.** Where FEMA's own EVNTS / AFREQ is the same in every county, we use that ratio:
- Inland flood: 28 years in all 3,196 counties (Dallas: 129 / 4.607).
- Hail: 38 years.

FEMA's December 2025 methodology text says 26 and 37 years for these, which does not match its own data.
For tornado and hurricane the ratio varies by county (Dallas tornado: 73 / 0.928, about 79 years), so it is not a period of record. There we show the methodology text's figure (38; 172 Atlantic), which the data does not confirm.

Not counted, so no hazard is counted twice:
- `WNTW`: FEMA winter weather: replaced by NOAA heavy-snow days at the hub
- `CWAV`: FEMA cold wave: a temperature condition, not an event that stops operations
- `NOAA PRCP/WSF5`: NOAA heavy-rain and gust days: FEMA flood and wind already count them
- `HWAV`: FEMA heat wave: in our judgement heat rarely closes a hub (shown when asked, not scored; added after Stage 2)
- `WFIR`: FEMA wildfire: a yearly burn chance, not a count of events (shown when asked, not scored; added after Stage 2)

## 2. Estimate view: severity-weighted estimate (our estimate)

- **Basis:** Our estimate, not measured: each hazard's yearly count multiplied by our judgement of how severe a typical counted event is compared with one heavy snow day (= 1). The weights are not from FEMA or NOAA; see the sensitivity ranges.
- **Unit:** heavy-snow-day equivalents per year.
- **Why it exists:** in the data view a hurricane counts the same as a hail storm. This view weights each hazard by how severe a typical counted event is.

| Hazard | Weight (heavy snow day = 1) | Why we chose it |
|---|---|---|
| Heavy snow | 1 | Reference unit: one day with 10 cm or more of snow at the hub. |
| Ice storm | 0.75 | Judged a little below a heavy snow day: many counted icing days are light. |
| Hurricane | 4 | Judged about four heavy snow days: closures before landfall and a long recovery of power and roads. |
| Inland flood | 0.3 | Judged about a third of a heavy snow day: most counted flood days are local flash floods. |
| Coastal flood | 0.2 | Judged a fifth of a heavy snow day: most modelled events are minor tidal flooding. |
| Tornado | 0.35 | Judged about a third of a heavy snow day: counted tornadoes are mostly brief and local, with rare severe ones. |
| Hail | 0.1 | Judged a tenth of a heavy snow day: hail damages vehicles and roofs but rarely stops operations. |
| Strong wind | 0.15 | Judged about a seventh of a heavy snow day: mostly vehicle restrictions and short power cuts. |

## 3. Top 10, data view (events per year; FEMA NRI + NOAA)

| # | Hub | Events/yr | Main counts |
|---|---|---|---|
| 1 | Philadelphia | 21.67 | strong wind 7.0, inland flood 5.8, coastal flood 3.7 |
| 2 | Kansas City | 20.42 | hail 8.2, strong wind 6.2, inland flood 4.4 |
| 3 | Dallas | 20.06 | hail 8.9, inland flood 4.6, strong wind 4.4 |
| 4 | Newark | 18.62 | strong wind 6.4, coastal flood 3.8, inland flood 3.1 |
| 5 | Chicago | 18.58 | inland flood 5.9, strong wind 5.7, hail 4.0 |
| 6 | Minneapolis | 17.26 | hail 6.4, strong wind 4.6, heavy snow 3.8 |
| 7 | Allentown | 15.93 | strong wind 6.3, inland flood 3.2, hail 2.7 |
| 8 | Omaha | 15.80 | hail 6.9, strong wind 4.3, inland flood 1.8 |
| 9 | Houston | 15.47 | inland flood 5.1, coastal flood 3.8, hail 2.4 |
| 10 | Detroit | 15.27 | strong wind 5.1, inland flood 3.1, hail 2.8 |

## 4. Top 10, estimate view (our weights; heavy-snow-day equivalents per year)

| # | Hub | Weighted/yr | Range (each weight x1/2 or x2) | Main weighted parts |
|---|---|---|---|---|
| 1 | Philadelphia | 6.27 | 1-8 | inland flood 1.75, ice storm 1.08, strong wind 1.06 |
| 2 | Minneapolis | 6.11 | 1-9 | heavy snow 3.80, strong wind 0.69, hail 0.64 |
| 3 | Boston | 6.05 | 1-6 | heavy snow 2.30, coastal flood 1.48, ice storm 0.76 |
| 4 | Newark | 5.97 | 2-5 | heavy snow 2.10, strong wind 0.95, inland flood 0.92 |
| 5 | Allentown | 5.60 | 3-6 | heavy snow 2.00, ice storm 1.14, inland flood 0.95 |
| 6 | Detroit | 5.55 | 2-7 | heavy snow 2.00, ice storm 1.41, inland flood 0.94 |
| 7 | Chicago | 5.25 | 2-9 | inland flood 1.77, heavy snow 1.40, strong wind 0.85 |
| 8 | Houston | 4.74 | 4-12 | inland flood 1.54, coastal flood 0.75, hurricane 0.73 |
| 9 | Milwaukee | 4.69 | 7-17 | heavy snow 2.80, inland flood 0.63, strong wind 0.47 |
| 10 | Denver | 4.42 | 6-25 | heavy snow 3.10, hail 0.83, inland flood 0.25 |

## 5. Investment shortlist

- **Rule:** Shortlist: the 5 hubs with the most hazard events per year (data view; ties at the cut kept). Worth a look: hubs outside it that our estimate ranks in its top 5 and at least 3 places above their data rank.
- **What it's for:** where to look first. It is not an investment decision; see section 10 for what the data cannot tell.

| Hub | Data # | Events/yr | Top counts (FEMA NRI, NOAA) | Estimate # (ours) | Estimate range |
|---|---|---|---|---|---|
| Philadelphia | 1 | 21.7 | strong wind 7.0, inland flood 5.8, coastal flood 3.7 | 1 | 1-8 |
| Kansas City | 2 | 20.4 | hail 8.2, strong wind 6.2, inland flood 4.4 | 11 | 8-13 |
| Dallas | 3 | 20.1 | hail 8.9, inland flood 4.6, strong wind 4.4 | 13 | 8-14 |
| Newark | 4 | 18.6 | strong wind 6.4, coastal flood 3.8, inland flood 3.1 | 4 | 2-5 |
| Chicago | 5 | 18.6 | inland flood 5.9, strong wind 5.7, hail 4.0 | 7 | 2-9 |

**Worth a look**, from our estimate (severity weights), not from the data: Minneapolis (estimate #2 vs data #6: heavy snow 3.80, strong wind 0.69); Boston (estimate #3 vs data #13: heavy snow 2.30, coastal flood 1.48).

## 6. All 30 hubs

- **Est. range:** the best and worst estimate rank across 16 runs. Each run halves or doubles one weight, with the rest unchanged.
- **Snow 5 / 15 cm:** the rank in each view with that heavy-snow threshold instead of 10 cm.
- **Scaling:** doubling every weight together leaves the estimate ranking unchanged (`True`).

| Hub | Region | Data # | Events/yr | Snow 5/15 cm (data) | Estimate # | Weighted/yr | Est. range | Snow 5/15 cm (est.) |
|---|---|---|---|---|---|---|---|---|
| Philadelphia | Northeast | 1 | 21.7 | 1 / 1 | 1 | 6.27 | 1-8 | 7 / 1 |
| Kansas City | Midwest | 2 | 20.4 | 4 / 2 | 11 | 4.28 | 8-13 | 12 / 10 |
| Dallas | South | 3 | 20.1 | 5 / 3 | 13 | 4.22 | 8-14 | 19 / 9 |
| Newark | Northeast | 4 | 18.6 | 6 / 5 | 4 | 5.97 | 2-5 | 9 / 3 |
| Chicago | Midwest | 5 | 18.6 | 2 / 4 | 7 | 5.25 | 2-9 | 3 / 8 |
| Minneapolis | Midwest | 6 | 17.3 | 3 / 6 | 2 | 6.11 | 1-9 | 1 / 7 |
| Allentown | Northeast | 7 | 15.9 | 10 / 8 | 5 | 5.60 | 3-6 | 8 / 5 |
| Omaha | Midwest | 8 | 15.8 | 9 / 10 | 12 | 4.26 | 10-17 | 11 / 18 |
| Houston | South | 9 | 15.5 | 15 / 7 | 8 | 4.74 | 4-12 | 17 / 4 |
| Detroit | Midwest | 10 | 15.3 | 8 / 13 | 6 | 5.55 | 2-7 | 4 / 6 |
| Louisville | South | 11 | 15.0 | 13 / 9 | 15 | 3.63 | 13-18 | 16 / 14 |
| St Louis | Midwest | 12 | 14.9 | 12 / 11 | 16 | 3.58 | 14-25 | 13 / 15 |
| Boston | Northeast | 13 | 14.9 | 11 / 14 | 3 | 6.05 | 1-6 | 6 / 2 |
| Nashville | South | 14 | 14.5 | 17 / 12 | 20 | 3.38 | 17-24 | 20 / 13 |
| Denver | West | 15 | 13.6 | 7 / 19 | 10 | 4.42 | 6-25 | 2 / 25 |
| Indianapolis | Midwest | 16 | 13.6 | 16 / 16 | 19 | 3.41 | 15-22 | 14 / 21 |
| Charlotte | South | 17 | 13.5 | 18 / 15 | 14 | 3.96 | 8-18 | 18 / 11 |
| Atlanta | South | 18 | 12.7 | 19 / 17 | 27 | 2.97 | 20-27 | 24 / 24 |
| San Antonio | South | 19 | 12.1 | 21 / 18 | 22 | 3.12 | 12-26 | 23 / 20 |
| Milwaukee | Midwest | 20 | 11.6 | 14 / 22 | 9 | 4.69 | 7-17 | 5 / 17 |
| Memphis | South | 21 | 11.5 | 22 / 20 | 17 | 3.45 | 15-22 | 21 / 16 |
| Phoenix (snow data 45%) | West | 22 | 10.7 | 23 / 21 | 25 | 3.02 | 11-27 | 27 / 23 |
| Columbus | Midwest | 23 | 10.1 | 20 / 25 | 26 | 3.00 | 20-27 | 15 / 26 |
| Jacksonville (snow data 88%) | South | 24 | 9.7 | 24 / 23 | 21 | 3.15 | 16-26 | 25 / 19 |
| New Orleans (snow data 21%) | South | 25 | 9.5 | 25 / 24 | 23 | 3.10 | 16-27 | 26 / 22 |
| Miami (snow data 80%) | South | 26 | 8.9 | 26 / 26 | 18 | 3.42 | 10-25 | 22 / 12 |
| Las Vegas | West | 27 | 7.8 | 28 / 27 | 28 | 2.29 | 21-30 | 29 / 27 |
| Los Angeles | West | 28 | 6.9 | 29 / 28 | 29 | 1.83 | 29-30 | 30 / 28 |
| Salt Lake City | West | 29 | 5.3 | 27 / 30 | 24 | 3.10 | 11-28 | 10 / 29 |
| Seattle | West | 30 | 4.8 | 30 / 29 | 30 | 1.73 | 28-30 | 28 / 30 |

## 7. What moves the estimate ranking

Top 5 in each run, and every hub that moves 3 or more places:

```
base             ['Philadelphia', 'Minneapolis', 'Boston', 'Newark', 'Allentown']
snow >= 5 cm     ['Minneapolis', 'Denver', 'Chicago', 'Detroit', 'Milwaukee']  moved 3+: Philadelphia 1->7, Boston 3->6, Newark 4->9, Allentown 5->8, Chicago 7->3, Houston 8->17, Milwaukee 9->5, Denver 10->2, Dallas 13->19, Charlotte 14->18, St Louis 16->13, Memphis 17->21, Miami 18->22, Indianapolis 19->14, Jacksonville 21->25, New Orleans 23->26, Salt Lake City 24->10, Columbus 26->15, Atlanta 27->24
snow >= 15 cm    ['Philadelphia', 'Boston', 'Newark', 'Houston', 'Allentown']  moved 3+: Minneapolis 2->7, Houston 8->4, Milwaukee 9->17, Denver 10->25, Omaha 12->18, Dallas 13->9, Charlotte 14->11, Miami 18->12, Nashville 20->13, Salt Lake City 24->29, Atlanta 27->24
SNOW x0.5        ['Philadelphia', 'Newark', 'Boston', 'Houston', 'Allentown']  moved 3+: Minneapolis 2->9, Houston 8->4, Milwaukee 9->17, Denver 10->25, Dallas 13->8, Charlotte 14->11, Miami 18->14, Indianapolis 19->22, Salt Lake City 24->28, Atlanta 27->24
SNOW x2          ['Minneapolis', 'Boston', 'Newark', 'Allentown', 'Detroit']  moved 3+: Philadelphia 1->8, Houston 8->12, Denver 10->6, Charlotte 14->18, Miami 18->22, Indianapolis 19->15, Salt Lake City 24->11, Columbus 26->20
ISTM x0.5        ['Minneapolis', 'Philadelphia', 'Newark', 'Boston', 'Chicago']  moved 3+: St Louis 16->25, Memphis 17->22, Miami 18->14, Jacksonville 21->17, Salt Lake City 24->20
ISTM x2          ['Philadelphia', 'Detroit', 'Boston', 'Allentown', 'Newark']  moved 3+: Minneapolis 2->6, Detroit 6->2, Denver 10->15, Dallas 13->10, Charlotte 14->8, Miami 18->22, Jacksonville 21->25, Columbus 26->21, Atlanta 27->20
HRCN x0.5        ['Minneapolis', 'Philadelphia', 'Newark', 'Boston', 'Detroit']  moved 3+: Miami 18->25, Jacksonville 21->26, New Orleans 23->27, Salt Lake City 24->20, Phoenix 25->22, Columbus 26->23, Atlanta 27->24
HRCN x2          ['Boston', 'Philadelphia', 'Newark', 'Minneapolis', 'Allentown']  moved 3+: Omaha 12->15, Louisville 15->18, St Louis 16->19, Memphis 17->20, Miami 18->10, Jacksonville 21->16, New Orleans 23->17, Atlanta 27->24
IFLD x0.5        ['Minneapolis', 'Boston', 'Newark', 'Philadelphia', 'Allentown']  moved 3+: Philadelphia 1->4, Houston 8->11, Memphis 17->22, San Antonio 22->26, Salt Lake City 24->18, Atlanta 27->24
IFLD x2          ['Philadelphia', 'Chicago', 'Newark', 'Minneapolis', 'Boston']  moved 3+: Chicago 7->2, Milwaukee 9->13, Denver 10->18, Omaha 12->17, Dallas 13->9, St Louis 16->25, Indianapolis 19->22, San Antonio 22->12, New Orleans 23->26, Salt Lake City 24->28, Phoenix 25->11, Las Vegas 28->21
CFLD x0.5        ['Minneapolis', 'Philadelphia', 'Allentown', 'Newark', 'Detroit']  moved 3+: Boston 3->6, Jacksonville 21->26, New Orleans 23->27
CFLD x2          ['Boston', 'Philadelphia', 'Newark', 'Minneapolis', 'Allentown']  moved 3+: Louisville 15->18, St Louis 16->19, Memphis 17->20, Miami 18->15, Jacksonville 21->17, New Orleans 23->16
TRND x0.5        ['Philadelphia', 'Boston', 'Minneapolis', 'Newark', 'Allentown']  moved 3+: Salt Lake City 24->21
TRND x2          ['Philadelphia', 'Minneapolis', 'Boston', 'Newark', 'Allentown']  moved 3+: Dallas 13->10, Miami 18->15
HAIL x0.5        ['Philadelphia', 'Boston', 'Newark', 'Minneapolis', 'Allentown']  moved 3+: San Antonio 22->25, Salt Lake City 24->21
HAIL x2          ['Minneapolis', 'Philadelphia', 'Boston', 'Newark', 'Allentown']  moved 3+: Houston 8->11, Milwaukee 9->12, Dallas 13->9, Miami 18->21, Atlanta 27->20
SWND x0.5        ['Boston', 'Minneapolis', 'Philadelphia', 'Newark', 'Detroit']  moved 3+: Miami 18->15, Nashville 20->24
SWND x2          ['Philadelphia', 'Newark', 'Minneapolis', 'Allentown', 'Detroit']  moved 3+: Boston 3->6, Denver 10->13, Kansas City 11->8, Nashville 20->17, San Antonio 22->26, Atlanta 27->21
```

## 8. Where the views disagree

- **Dallas: high on counts, mid-table on the estimate.** Data view: 3 of 30, 20.1 events a year, made up of:
  - hail 8.9 (the most of any hub)
  - inland flood 4.6 event-days
  - strong wind 4.4
  - ice storm 1.2 event-days
  - tornado 0.9
  - no heavy snow

  Estimate view: 13 of 30 (range 8-14), because most of those events are hail and wind, which we weight low.
- **Miami: low on counts, higher on the estimate.** Data view: 26 of 30, 8.9 events a year. Estimate view: 18, because hurricanes (0.30 a year) carry weight 4.

## 9. Limits (stated in answers)

- The data is per county, not per hub, and FEMA's figures are not plain counts of events inside the county. For hail, strong wind and tornado, FEMA spreads each report or path over 80 km, counts them in 49 km grid cells, and scales the counts down so the national total matches the real number of events. A county gets the average of the cells it overlaps; for tornado that is a rate per km² times the county's area, so a large county such as Maricopa gets more. Ice storm uses the same 49 km cells, and inland flood counts event-days anywhere in the county. Snow is measured at one station near the hub. *(Corrected 23 Dec; before, this said FEMA counts events anywhere in the county.)*
- One storm can count under several hazards: a hurricane may also appear as coastal flood, inland flood and strong wind, so totals overstate distinct storms.
- Each hazard is measured over a different number of years: hurricane 172 (Atlantic), ice storm 68, tornado, strong wind and hail 38, inland flood 28, snow 10; coastal flood is modelled by FEMA rather than counted.
- The units differ: ice storm and inland flood are event-days, the other FEMA hazards are events, snow is days at one station. The data view counts occurrences, not their size.
- The 10 cm heavy-snow threshold and replacing FEMA winter weather with NOAA snow are our choices; the threshold is tested at 5 and 15 cm.
- The estimate view's weights are our judgement, not measured.
- Partial-snow hubs (Miami, Jacksonville, New Orleans, Phoenix) are flagged. Their snow rate uses only the days that have a value.
- Heat waves and wildfires are not in the score (added after Stage 2): in our judgement heat rarely closes a hub, and FEMA's wildfire figure is a yearly burn chance, not a count of events.

## 10. What the data cannot tell an analyst deciding where to invest

- How important each hub is: volume, revenue, and the customers and contracts it serves.
- What protection costs and how much it would reduce losses (flood barriers, backup power, snow and ice contracts, roof hardening).
- The facility itself: elevation, flood zone, building design, existing protection and insurance.
- Exposure beyond the county: the routes, carriers and suppliers the hub depends on.
- How severe individual events are: the data counts events, not their size or duration.
