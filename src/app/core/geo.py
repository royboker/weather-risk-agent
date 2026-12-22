"""Place resolution rules: which geocoder result is the city the analyst meant.

Pure functions (no I/O) so they run under plain CPython tests and inside the Worker.
"""

import math
import re

# state abbreviation -> (name, Census region)
STATES = {
    "AL": ("Alabama", "South"), "AK": ("Alaska", "West"), "AZ": ("Arizona", "West"),
    "AR": ("Arkansas", "South"), "CA": ("California", "West"), "CO": ("Colorado", "West"),
    "CT": ("Connecticut", "Northeast"), "DE": ("Delaware", "South"),
    "DC": ("District of Columbia", "South"), "FL": ("Florida", "South"),
    "GA": ("Georgia", "South"), "HI": ("Hawaii", "West"), "ID": ("Idaho", "West"),
    "IL": ("Illinois", "Midwest"), "IN": ("Indiana", "Midwest"), "IA": ("Iowa", "Midwest"),
    "KS": ("Kansas", "Midwest"), "KY": ("Kentucky", "South"), "LA": ("Louisiana", "South"),
    "ME": ("Maine", "Northeast"), "MD": ("Maryland", "South"),
    "MA": ("Massachusetts", "Northeast"), "MI": ("Michigan", "Midwest"),
    "MN": ("Minnesota", "Midwest"), "MS": ("Mississippi", "South"),
    "MO": ("Missouri", "Midwest"), "MT": ("Montana", "West"), "NE": ("Nebraska", "Midwest"),
    "NV": ("Nevada", "West"), "NH": ("New Hampshire", "Northeast"),
    "NJ": ("New Jersey", "Northeast"), "NM": ("New Mexico", "West"),
    "NY": ("New York", "Northeast"), "NC": ("North Carolina", "South"),
    "ND": ("North Dakota", "Midwest"), "OH": ("Ohio", "Midwest"), "OK": ("Oklahoma", "South"),
    "OR": ("Oregon", "West"), "PA": ("Pennsylvania", "Northeast"),
    "RI": ("Rhode Island", "Northeast"), "SC": ("South Carolina", "South"),
    "SD": ("South Dakota", "Midwest"), "TN": ("Tennessee", "South"), "TX": ("Texas", "South"),
    "UT": ("Utah", "West"), "VT": ("Vermont", "Northeast"), "VA": ("Virginia", "South"),
    "WA": ("Washington", "West"), "WV": ("West Virginia", "South"),
    "WI": ("Wisconsin", "Midwest"), "WY": ("Wyoming", "West"),
}
STATE_BY_NAME = {name.lower(): abbr for abbr, (name, _) in STATES.items()}


def state_abbr(state: str | None) -> str | None:
    """'co', 'CO', 'Colorado' -> 'CO'. Unknown -> None."""
    if not state:
        return None
    s = state.strip()
    if s.upper() in STATES:
        return s.upper()
    return STATE_BY_NAME.get(s.lower())


def region_of(abbr: str | None) -> str | None:
    return STATES[abbr][1] if abbr in STATES else None


def normalize_name(name: str) -> str:
    """Comparable form of a place name: lower case, 'Saint'/'St.' unified, punctuation dropped."""
    n = name.lower().strip()
    n = re.sub(r"\bsaint\b", "st", n)
    n = re.sub(r"\bst\.", "st", n)
    n = re.sub(r"[^a-z0-9 ]", "", n)
    return re.sub(r"\s+", " ", n).strip()


def query_variants(city: str) -> list[str]:
    """Search strings for the geocoder. 'Saint Louis' finds a small Michigan town while
    'St. Louis' finds the Missouri city, so both spellings are searched."""
    city = city.strip()
    out = [city]
    if re.search(r"\bsaint\b", city, re.I):
        out.append(re.sub(r"\bsaint\b", "St.", city, flags=re.I))
    elif re.search(r"\bst\.?(?=\s)", city, re.I):
        out.append(re.sub(r"\bst\.?(?=\s)", "Saint", city, flags=re.I))
    return out


def slug(city: str, state: str) -> str:
    return f"{normalize_name(city).replace(' ', '-')}-{state.lower()}"


def pick_place(results: list[dict], city: str, state: str | None = None) -> tuple[dict | None, list[dict]]:
    """Choose the place the analyst most likely meant.

    Rules (in order): populated places only (feature_code PPL*); exact name match after
    normalisation; inside the requested state if one was given; then the largest population.
    Returns (chosen, alternatives). Alternatives are other matching places, so an answer can
    say "assumed Springfield, MO; also Springfield, IL / MA".
    """
    want = normalize_name(city)
    abbr = state_abbr(state)
    seen: set[tuple] = set()
    places = []
    for r in results:
        if not str(r.get("feature_code", "")).startswith("PPL"):
            continue
        r_abbr = state_abbr(r.get("admin1"))
        if r_abbr is None:  # territories and non-states are out of scope
            continue
        name = normalize_name(r.get("name", ""))
        if name.endswith(" " + r_abbr.lower()):  # "Washington D.C." is Washington, DC
            name = name[: -len(r_abbr) - 1]
            r = {**r, "name": re.sub(rf"[\s,]+{r_abbr[0]}\.?\s*{r_abbr[1]}\.?$", "", r["name"],
                                     flags=re.I)}
        if want not in (name, f"{name} {r_abbr.lower()}"):
            continue
        key = (normalize_name(r["name"]), r_abbr)
        if key in seen:
            continue
        seen.add(key)
        places.append({**r, "state": r_abbr})
    if abbr:
        places = [p for p in places if p["state"] == abbr]
    places.sort(key=lambda p: p.get("population") or -1, reverse=True)
    if not places:
        return None, []
    chosen, rest = places[0], places[1:]
    alternatives = [{"city": p["name"], "state": p["state"], "population": p.get("population")}
                    for p in rest[:4]]
    return chosen, alternatives


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def bbox(lat: float, lon: float, km: float) -> tuple[float, float, float, float]:
    """Lat/lon box that contains every point within km (used to pre-filter in SQL)."""
    dlat = km / 111.0
    dlon = km / (111.0 * max(math.cos(math.radians(lat)), 0.01))
    return lat - dlat, lat + dlat, lon - dlon, lon + dlon
