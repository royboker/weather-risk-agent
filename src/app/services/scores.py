"""Reads scoring inputs from D1 (any object with async all/first) and runs the pure scoring
module. No writes. Every response keeps the data view and the estimate view in separate
fields, data first."""

from app.core import scoring
from app.core.assumptions import (SCORE_END, SCORE_START, SHORTLIST_SIZE, SNOW_THRESHOLDS_MM,
                                  UNKNOWNS, WORTH_A_LOOK_MIN_GAP)
from app.core.rows import decode_location as _decode

LOC_COLUMNS = ("id, city, state, region, county_fips, county_name, station_id, "
               "station_distance_km, status, missing_elements, is_hub, last_obs_date")
CHUNK = 90  # stay under D1's 100 bound parameters per query
WINDOW = f"{SCORE_START.isoformat()}..{SCORE_END.isoformat()}"


def _chunks(items: list, n: int = CHUNK):
    for i in range(0, len(items), n):
        yield items[i:i + n]


def snow_sql(n_stations: int) -> str:
    """Snowfall counts per station over the scoring window (complete years only). Thresholds
    are ints from config, inlined; station ids and dates are bound."""
    heavy = ", ".join(f"SUM(CASE WHEN snow_mm >= {int(mm)} THEN 1 ELSE 0 END) AS ge{int(mm)}"
                      for mm in SNOW_THRESHOLDS_MM)
    marks = ",".join("?" * n_stations)
    return (f"SELECT station_id, COUNT(snow_mm) AS days_with_value, {heavy} FROM daily_obs "
            f"WHERE station_id IN ({marks}) AND date BETWEEN ? AND ? GROUP BY station_id")


async def load_inputs(db, locations: list[dict]) -> dict[str, tuple[dict | None, dict | None]]:
    """{location id: (nri by hazard, snow counts or None)}."""
    fips = sorted({l["county_fips"] for l in locations if l.get("county_fips")})
    stations = sorted({l["station_id"] for l in locations if l.get("station_id")})
    nri: dict[str, dict] = {}
    for part in _chunks(fips):
        rows = await db.all("SELECT stcofips, hazard, afreq, status FROM nri_hazard "
                            f"WHERE stcofips IN ({','.join('?' * len(part))})", *part)
        for r in rows:
            nri.setdefault(r["stcofips"], {})[r["hazard"]] = {"afreq": r["afreq"],
                                                              "status": r["status"]}
    snow: dict[str, dict] = {}
    for part in _chunks(stations):
        rows = await db.all(snow_sql(len(part)), *part, SCORE_START.isoformat(),
                            SCORE_END.isoformat())
        for r in rows:
            snow[r["station_id"]] = {
                "days_with_value": r["days_with_value"] or 0,
                "heavy": {mm: r[f"ge{mm}"] or 0 for mm in SNOW_THRESHOLDS_MM}}
    out = {}
    for l in locations:
        st = l.get("station_id")
        # a station with no rows in the window has no snowfall values: unknown, not zero
        s = (snow.get(st) or {"days_with_value": 0, "heavy": {}}) if st else None
        out[l["id"]] = (nri.get(l.get("county_fips")), s)
    return out


async def hubs(db, region: str | None = None) -> list[dict]:
    sql = f"SELECT {LOC_COLUMNS} FROM locations WHERE is_hub = 1"
    params = []
    if region:
        sql += " AND lower(region) = lower(?)"
        params.append(region)
    return [_decode(r) for r in await db.all(sql + " ORDER BY id", *params)]


def _view(result: dict, view: str, position: int | None, sens: dict | None,
          with_components: bool) -> dict:
    """One view of one place: its total, rank, drivers and (optionally) components."""
    v = {k: x for k, x in result[view].items() if k != "components"}
    v.update(rank=position, drivers=scoring.drivers(result, view))
    if sens is not None:
        v["sensitivity"] = sens
    if with_components:
        v["components"] = result[view]["components"]
    return v


def _place(loc: dict) -> dict:
    return {"id": loc["id"], "city": loc["city"], "state": loc["state"],
            "region": loc["region"], "county_fips": loc["county_fips"],
            "county_name": loc["county_name"], "station_id": loc["station_id"],
            "data_status": loc["status"]}


async def rank_hubs(db, region: str | None = None, groups=None, sort: str = "data",
                    with_sensitivity: bool = True, with_components: bool = False,
                    hazards: tuple[str, ...] | None = None) -> dict:
    """Hub table in both views, listed in the order of `sort`. Ranks are among the hubs
    returned (the region, if given). `hazards` (codes) overrides `groups`, e.g. ("TRND",) to
    rank by tornadoes alone."""
    if sort not in scoring.VIEWS:
        raise ValueError(f"unknown sort '{sort}'; use data or estimate")
    hazards = hazards or scoring.group_hazards(groups)
    locs = await hubs(db, region)
    inputs = await load_inputs(db, locs)
    results = {l["id"]: scoring.score(*inputs[l["id"]], hazards=hazards) for l in locs}
    orders = {v: scoring.rank(results, v) for v in scoring.VIEWS}
    sens = scoring.sensitivity(inputs, hazards) if with_sensitivity and locs else None
    by_id = {l["id"]: l for l in locs}
    rows = []
    for k in orders[sort]["ranked"]:
        r = results[k]
        rows.append({**_place(by_id[k]), "complete": True, "low_coverage": r["low_coverage"],
                     **{v: _view(r, v, orders[v]["positions"][k],
                                 sens[v]["per_hub"][k] if sens else None, with_components)
                        for v in scoring.VIEWS}})
    incomplete = [{**_place(by_id[k]), "complete": False, "unknown": results[k]["unknown"],
                   "low_coverage": results[k]["low_coverage"],
                   **{v: _view(results[k], v, None, None, with_components)
                      for v in scoring.VIEWS}}
                  for k in orders[sort]["incomplete"]]
    return {"region": region, "hazards": list(hazards) if hazards else "all", "sort": sort,
            "window": WINDOW, "n_hubs": len(locs), "hubs": rows, "incomplete": incomplete,
            "estimate_all_doubled_same_ranking":
                sens["estimate"]["all_doubled_same_ranking"] if sens else None,
            "unknowns": list(UNKNOWNS)}


async def score_location(db, loc_id: str, groups=None) -> dict | None:
    """One place in both views, every component, and where it sits among the hubs in each
    (a non-hub is placed as if it were added, without changing the hubs' ranks)."""
    hazards = scoring.group_hazards(groups)
    loc = await db.first(f"SELECT {LOC_COLUMNS} FROM locations WHERE id = ?", loc_id)
    if not loc:
        return None
    loc = _decode(loc)
    hub_locs = await hubs(db)
    others = [h for h in hub_locs if h["id"] != loc_id]
    inputs = await load_inputs(db, others + [loc])
    result = scoring.score(*inputs[loc_id], hazards=hazards)
    hub_scores = {h["id"]: scoring.score(*inputs[h["id"]], hazards=hazards) for h in others}
    sens = None
    if loc["is_hub"] and result["complete"]:
        s = scoring.sensitivity({h["id"]: inputs[h["id"]] for h in hub_locs}, hazards)
        sens = {v: s[v]["per_hub"].get(loc_id) for v in scoring.VIEWS}
    views = {}
    for v in scoring.VIEWS:
        ranked = scoring.rank(hub_scores, v)["ranked"]
        position = (scoring.place(scoring.total(result, v),
                                  [scoring.total(hub_scores[k], v) for k in ranked])
                    if result["complete"] else None)
        views[v] = _view(result, v, position, sens[v] if sens else None, True)
        # a hub's rank among all hubs; a non-hub's place if it were added to them
        views[v]["rank_out_of"] = len(ranked) + 1
    return {"location": loc, "is_hub": bool(loc["is_hub"]),
            "hazards": list(hazards) if hazards else "all", "window": WINDOW,
            "complete": result["complete"], "unknown": result["unknown"],
            "low_coverage": result["low_coverage"], **views, "unknowns": list(UNKNOWNS)}


async def shortlist(db, region: str | None = None, groups=None, n: int = SHORTLIST_SIZE) -> dict:
    """Where to look first for investment. The data view leads; our estimate only adds a
    separate 'worth a look' line. Ends with what the data cannot tell."""
    table = await rank_hubs(db, region, groups, "data", with_sensitivity=True)
    by_id = {h["id"]: h for h in table["hubs"]}
    picked = scoring.pick_shortlist({k: h["data"]["rank"] for k, h in by_id.items()},
                                    {k: h["estimate"]["rank"] for k, h in by_id.items()}, n)

    def reasons(h: dict) -> dict:
        d, e = h["data"], h["estimate"]
        return {"id": h["id"], "city": h["city"], "state": h["state"], "region": h["region"],
                "county_name": h["county_name"], "station_id": h["station_id"],
                "low_coverage": h["low_coverage"],
                "data": {"rank": d["rank"], "events_per_year": d["events_per_year"],
                         "top_counts": d["drivers"], "basis": d["basis"]},
                "estimate": {"is_estimate": True, "rank": e["rank"],
                             "weighted_per_year": e["weighted_per_year"],
                             "range": [e["sensitivity"]["best"], e["sensitivity"]["worst"]],
                             "top_weighted": e["drivers"], "basis": e["basis"]}}

    return {"region": region, "hazards": table["hazards"], "window": table["window"],
            "n_hubs": table["n_hubs"],
            "rule": (f"Shortlist: the {n} hubs with the most hazard events per year (data "
                     f"view; ties at the cut kept). Worth a look: hubs outside it that our "
                     f"estimate ranks in its top {n} and at least {WORTH_A_LOOK_MIN_GAP} "
                     f"places above their data rank."),
            "shortlist": [reasons(by_id[k]) for k in picked["shortlist"]],
            "worth_a_look": {"from": "our estimate (severity weights), not from the data",
                             "hubs": [reasons(by_id[k]) for k in picked["worth_a_look"]]},
            "incomplete": [h["id"] for h in table["incomplete"]],
            "unknowns": list(UNKNOWNS)}
