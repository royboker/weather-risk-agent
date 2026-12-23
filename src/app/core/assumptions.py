"""Scoring config: the one place hazards, sources, the window and our estimate weights live.

Two views, kept apart everywhere:
  data      hazard events per year in the hub's area, summed with no weights. Published or
            measured figures only (NOAA station snow days, FEMA NRI annualized frequency).
  estimate  the same counts, each multiplied by our weight for how severe a typical counted
            event is compared with one heavy snow day (= 1). Our judgement, not measured.

Frequency units are from FEMA's NRI Methodology and Hazards Overview (Dec 2025): ice storm and
inland flood are counted in event-days per year, the other FEMA hazards in events per year.

Periods of record: where FEMA's own EVNTS / AFREQ is the same in every county, that ratio is
used (inland flood 28 years in all 3,196 counties; hail 38). The Dec 2025 methodology text
says 26 and 37 for these, which does not match its own data. For tornado and hurricane the
ratio varies by county (Dallas tornado: 73 / 0.928, about 79 years), so it is not a period of
record; the methodology text's figure is shown, unconfirmed by the data.
"""

from dataclasses import dataclass
from datetime import date

SCORE_START = date(2016, 1, 1)       # complete years only: a partial year under-counts its season
SCORE_END = date(2025, 12, 31)
HEAVY_SNOW_MM = 100                  # heavy snow day: >= 10 cm (4 in) of snowfall in one day
SNOW_THRESHOLDS_MM = (50, 100, 150)  # tested in the sensitivity run
LOW_COVERAGE = 0.90                  # snow rate still computed below this, but flagged

DATA_VIEW = {
    "name": "hazard events per year",
    "unit": "events per year (event-days for ice storm and inland flood; days with >= 10 cm "
            "of snow at the hub's NOAA station for snow)",
    "basis": "Published counts only: FEMA National Risk Index annualized frequency for the "
             "hub's county, and NOAA GHCN-Daily snowfall at the hub's station 2016-2025. "
             "No weights.",
    "is_estimate": False,
}
ESTIMATE_VIEW = {
    "name": "severity-weighted estimate",
    "unit": "heavy-snow-day equivalents per year",
    "basis": "Our estimate, not measured: each hazard's yearly count multiplied by our "
             "judgement of how severe a typical counted event is compared with one heavy snow "
             "day (= 1). The weights are not from FEMA or NOAA; see the sensitivity ranges.",
    "is_estimate": True,
}


@dataclass(frozen=True)
class Hazard:
    hazard: str          # NRI prefix, or SNOW for the NOAA station measure
    name: str
    group: str           # winter | hurricane | flood | storm
    source: str
    unit: str
    record: str          # period the frequency is based on, with where that figure comes from
    record_years: int | None  # None when FEMA models the frequency instead of counting events
    weight: float        # estimate only: severity of a typical counted event, heavy snow day = 1
    weight_note: str


HAZARDS: tuple[Hazard, ...] = (
    Hazard("SNOW", "Heavy snow", "winter", "NOAA GHCN-Daily, hub station",
           "days/yr with >= 10 cm snowfall", "10 years (2016-2025) at one station", 10, 1.0,
           "Reference unit: one day with 10 cm or more of snow at the hub."),
    Hazard("ISTM", "Ice storm", "winter", "FEMA National Risk Index",
           "event-days/yr (49 km grid cell touching the county)",
           "68 years (FEMA methodology; EVNTS/AFREQ agrees)", 68, 0.75,
           "Judged a little below a heavy snow day: many counted icing days are light."),
    Hazard("HRCN", "Hurricane", "hurricane", "FEMA National Risk Index", "events/yr, county",
           "172 years Atlantic basin, 74 Pacific (FEMA methodology text; EVNTS/AFREQ varies "
           "by county)", 172, 4.0,
           "Judged about four heavy snow days: closures before landfall and a long recovery "
           "of power and roads."),
    Hazard("IFLD", "Inland flood", "flood", "FEMA National Risk Index",
           "event-days/yr, anywhere in the county",
           "28 years (FEMA EVNTS/AFREQ, the same in every county)", 28, 0.3,
           "Judged about a third of a heavy snow day: most counted flood days are local flash "
           "floods."),
    Hazard("CFLD", "Coastal flood", "flood", "FEMA National Risk Index",
           "events/yr, county (modelled by FEMA)", "modelled, no period of record", None, 0.2,
           "Judged a fifth of a heavy snow day: most modelled events are minor tidal flooding."),
    Hazard("TRND", "Tornado", "storm", "FEMA National Risk Index", "events/yr, county",
           "38 years (FEMA methodology text; EVNTS/AFREQ varies by county, Dallas about 79)",
           38, 0.35,
           "Judged about a third of a heavy snow day: counted tornadoes are mostly brief and "
           "local, with rare severe ones."),
    Hazard("HAIL", "Hail", "storm", "FEMA National Risk Index", "events/yr, county",
           "38 years (FEMA EVNTS/AFREQ)", 38, 0.1, "Judged a tenth of a heavy snow day: hail damages vehicles and "
           "roofs but rarely stops operations."),
    Hazard("SWND", "Strong wind", "storm", "FEMA National Risk Index", "events/yr, county",
           "38 years (FEMA methodology; EVNTS/AFREQ agrees)", 38, 0.15, "Judged about a seventh of a heavy snow day: mostly vehicle "
           "restrictions and short power cuts."),
)

# How FEMA turns storm reports into a county figure (NRI Technical Documentation, Dec 2025,
# sections 11.3, 18.3 and 19.5). Shown in the method answer; the figures themselves are FEMA's.
FEMA_COUNTING = {
    "HAIL": "Not a count of reports inside the county. FEMA spreads each hail report over 80 km, "
            "counts the spread reports in 49 km grid cells, scales the counts down so the "
            "national total matches the real number of hail events, and gives the county the "
            "area-weighted average of the cells it overlaps. So it includes hail that fell near "
            "the county, not only in it.",
    "SWND": "Not a count of reports inside the county. FEMA spreads each strong wind report over "
            "80 km, counts the spread reports in 49 km grid cells, scales the counts down so the "
            "national total matches the real number of wind events, and gives the county the "
            "area-weighted average of the cells it overlaps. So it includes wind events near the "
            "county, not only in it.",
    "TRND": "Not a count of tornadoes inside the county. FEMA spreads each tornado path over "
            "80 km, counts the paths in 49 km grid cells for three EF-scale groups, scales each "
            "group down so the national total matches the real number of tornadoes, turns that "
            "into a rate per km², and multiplies it by the county's area. So a larger county "
            "gets a higher figure.",
}

BY_HAZARD = {h.hazard: h for h in HAZARDS}
GROUPS = {g: tuple(h.hazard for h in HAZARDS if h.group == g)
          for g in ("winter", "hurricane", "flood", "storm")}

# Not counted, so no hazard is counted twice.
EXCLUDED = {
    "WNTW": "FEMA winter weather: replaced by NOAA heavy-snow days at the hub",
    "CWAV": "FEMA cold wave: a temperature condition, not an event that stops operations",
    "NOAA PRCP/WSF5": "NOAA heavy-rain and gust days: FEMA flood and wind already count them",
    "HWAV": "FEMA heat wave: heat rarely closes a hub (shown when asked, not scored)",
    "WFIR": "FEMA wildfire: a yearly burn chance, not a count of events (shown when asked, not "
            "scored)",
}

LIMITS = (
    "The data is per county, not per hub, and FEMA's figures are not plain counts of events "
    "inside the county. For hail, strong wind and tornado, FEMA spreads each report or path over "
    "80 km, counts them in 49 km grid cells, and scales the counts down so the national total "
    "matches the real number of events. A county gets the average of the cells it overlaps; for "
    "tornado that is a rate per km² times the county's area, so a large county such as "
    "Maricopa gets more. Ice storm uses the same 49 km cells, and inland flood counts event-days "
    "anywhere in the county. Snow is measured at one station near the hub.",
    "One storm can count under several hazards: a hurricane may also appear as coastal flood, "
    "inland flood and strong wind, so totals overstate distinct storms.",
    "Each hazard is measured over a different number of years: hurricane 172 (Atlantic), ice "
    "storm 68, tornado, strong wind and hail 38, inland flood 28, snow 10; coastal flood is "
    "modelled by FEMA rather than counted.",
    "The units differ: ice storm and inland flood are event-days, the other FEMA hazards are "
    "events, snow is days at one station. The data view counts occurrences, not their size.",
    "The 10 cm heavy-snow threshold and replacing FEMA winter weather with NOAA snow are our "
    "choices; the threshold is tested at 5 and 15 cm.",
    "The estimate view's weights are our judgement, not measured.",
)

# What the data cannot tell an analyst deciding where to invest.
UNKNOWNS = (
    "How important each hub is: volume, revenue, and the customers and contracts it serves.",
    "What protection costs and how much it would reduce losses (flood barriers, backup power, "
    "snow and ice contracts, roof hardening).",
    "The facility itself: elevation, flood zone, building design, existing protection and "
    "insurance.",
    "Exposure beyond the county: the routes, carriers and suppliers the hub depends on.",
    "How severe individual events are: the data counts events, not their size or duration.",
)

# Investment shortlist. The data view leads: the shortlist is the data view's top hubs. A hub
# outside it goes on the "worth a look" line when our estimate puts it in the estimate's own
# top SHORTLIST_SIZE and at least WORTH_A_LOOK_MIN_GAP places above its data rank.
SHORTLIST_SIZE = 5
WORTH_A_LOOK_MIN_GAP = 3
