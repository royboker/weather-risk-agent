"""Which NOAA station represents a city. Code decides, never the LLM.

Step 1 (here): shortlist from the station inventory by distance and what the station reports.
Step 2 (loader): download each shortlisted station and count real coverage, because the
inventory only lists the years a station reported, not how many days are missing
(Chicago Midway reports SNOW for 2000-2025 yet has a value on only ~5% of days).
"""

from app.config import GATE_END, MAX_STATION_KM, MAX_STATION_TRIES

CURRENT_FROM = GATE_END.year  # an element counts as reported if its record reaches this year
from app.core.geo import haversine_km


def shortlist(stations: list[dict], lat: float, lon: float,
              max_km: float = MAX_STATION_KM, tries: int = MAX_STATION_TRIES) -> list[dict]:
    """Rank candidate stations by what the inventory says they report, then by distance:
    temperatures, then wind gusts (WSF5, needed for the storm signal), then airport (USW).

    Denver shows why gusts are in the key: Denver-Stapleton (8 km) never reported WSF5,
    Denver International (30 km) has it 1995-2026. Gusts only reorder the shortlist; the
    coverage gate itself does not require them.

    `stations` come from the stations table, already limited to stations that reported
    PRCP and SNOW across the window.
    """
    out = []
    for s in stations:
        km = haversine_km(lat, lon, s["lat"], s["lon"])
        if km <= max_km:
            # current records only: a station whose temperatures stopped in 1990 would fail
            # the coverage gate and use up one of the few download tries
            has_temps = ((s.get("tmax_last") or 0) >= CURRENT_FROM
                         and (s.get("tmin_last") or 0) >= CURRENT_FROM)
            has_gusts = (s.get("wsf5_last") or 0) >= CURRENT_FROM
            out.append({**s, "distance_km": round(km, 1), "has_temps": has_temps,
                        "has_gusts": has_gusts})
    out.sort(key=lambda s: (not s["has_temps"], not s["has_gusts"], not s["is_usw"],
                            s["distance_km"]))
    return out[:tries]


def choose(tried: list[dict]) -> tuple[dict | None, str]:
    """Pick the station from the verified candidates (in shortlist order).

    Each item: {'station': {...}, 'gate': {...}}. First one that passes wins; if none
    passes, the one with the best weakest-element coverage, flagged as partial.
    """
    for t in tried:
        if t["gate"]["passes"]:
            return t, "ready"
    if not tried:
        return None, "fema_only"
    best = max(tried, key=lambda t: t["gate"]["rank_key"])
    return best, "partial"
