"""The 100 largest US cities: check that each name resolves to the right place, and load them
ahead of time so a first question about them doesn't wait 20-40 s for NOAA.

    uv run python pipeline/preload_cities.py --check                 # names only, no loading
    uv run python pipeline/preload_cities.py --url https://<worker>  # load (loaded ones are cached)

Asked without a state, as people ask ("Washington", "Portland"). Loading uses the admin route,
the same code path the agent uses; ADMIN_TOKEN is read from .dev.vars (never printed).
"""
import argparse
import json
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "pipeline"))
from app.core.geo import pick_place, query_variants  # noqa: E402
from seed_hubs import admin_token, call  # noqa: E402

# US Census Bureau, largest incorporated places (2020 census order, approximately).
CITIES = [
    ("New York", "NY"), ("Los Angeles", "CA"), ("Chicago", "IL"), ("Houston", "TX"),
    ("Phoenix", "AZ"), ("Philadelphia", "PA"), ("San Antonio", "TX"), ("San Diego", "CA"),
    ("Dallas", "TX"), ("San Jose", "CA"), ("Austin", "TX"), ("Jacksonville", "FL"),
    ("Fort Worth", "TX"), ("Columbus", "OH"), ("Indianapolis", "IN"), ("Charlotte", "NC"),
    ("San Francisco", "CA"), ("Seattle", "WA"), ("Denver", "CO"), ("Washington", "DC"),
    ("Nashville", "TN"), ("Oklahoma City", "OK"), ("El Paso", "TX"), ("Boston", "MA"),
    ("Portland", "OR"), ("Las Vegas", "NV"), ("Detroit", "MI"), ("Memphis", "TN"),
    ("Louisville", "KY"), ("Baltimore", "MD"), ("Milwaukee", "WI"), ("Albuquerque", "NM"),
    ("Tucson", "AZ"), ("Fresno", "CA"), ("Sacramento", "CA"), ("Kansas City", "MO"),
    ("Mesa", "AZ"), ("Atlanta", "GA"), ("Omaha", "NE"), ("Colorado Springs", "CO"),
    ("Raleigh", "NC"), ("Long Beach", "CA"), ("Virginia Beach", "VA"), ("Miami", "FL"),
    ("Oakland", "CA"), ("Minneapolis", "MN"), ("Tulsa", "OK"), ("Bakersfield", "CA"),
    ("Wichita", "KS"), ("Arlington", "TX"), ("Aurora", "CO"), ("Tampa", "FL"),
    ("New Orleans", "LA"), ("Cleveland", "OH"), ("Honolulu", "HI"), ("Anaheim", "CA"),
    ("Lexington", "KY"), ("Stockton", "CA"), ("Corpus Christi", "TX"), ("Henderson", "NV"),
    ("Riverside", "CA"), ("Newark", "NJ"), ("St. Paul", "MN"), ("Santa Ana", "CA"),
    ("Cincinnati", "OH"), ("Irvine", "CA"), ("Orlando", "FL"), ("Pittsburgh", "PA"),
    ("St. Louis", "MO"), ("Greensboro", "NC"), ("Jersey City", "NJ"), ("Anchorage", "AK"),
    ("Lincoln", "NE"), ("Plano", "TX"), ("Durham", "NC"), ("Buffalo", "NY"),
    ("Chandler", "AZ"), ("Chula Vista", "CA"), ("Toledo", "OH"), ("Madison", "WI"),
    ("Gilbert", "AZ"), ("Reno", "NV"), ("Fort Wayne", "IN"), ("North Las Vegas", "NV"),
    ("St. Petersburg", "FL"), ("Lubbock", "TX"), ("Irving", "TX"), ("Laredo", "TX"),
    ("Winston-Salem", "NC"), ("Chesapeake", "VA"), ("Glendale", "AZ"), ("Garland", "TX"),
    ("Scottsdale", "AZ"), ("Norfolk", "VA"), ("Boise", "ID"), ("Fremont", "CA"),
    ("Spokane", "WA"), ("Santa Clarita", "CA"), ("Baton Rouge", "LA"), ("Richmond", "VA"),
]
GEOCODE = "https://geocoding-api.open-meteo.com/v1/search?name={q}&count=10&language=en&format=json"


def geocode(city: str) -> list[dict]:
    out = []
    for q in query_variants(city):
        req = urllib.request.Request(GEOCODE.format(q=urllib.parse.quote(q)),
                                     headers={"user-agent": "weather-risk-agent-check/1.0"})
        with urllib.request.urlopen(req, timeout=30) as r:
            out += [x for x in json.load(r).get("results", []) if x.get("country_code") == "US"]
    return out


def check() -> int:
    wrong = 0
    for city, state in CITIES:
        chosen, _ = pick_place(geocode(city), city)
        got = chosen["state"] if chosen else None
        if got != state:
            wrong += 1
            print(f"WRONG  {city}: expected {state}, got {got}")
    print(f"{len(CITIES) - wrong}/{len(CITIES)} names resolve to the expected state")
    return wrong


def load(url: str) -> None:
    """Asked without a state, as people ask, so the stored place keeps its same-name
    alternatives ("Portland" -> also Portland, ME). --check shows every name resolves right."""
    token, base = admin_token(), url.rstrip("/")
    for city, state in CITIES:
        t0 = time.time()
        try:
            d = call(f"{base}/api/admin/locations", token, {"city": city})
        except Exception as e:  # one city failing doesn't stop the rest
            d = {"error": str(e)[:80]}
        loc = d.get("location") or {}
        flag = "" if not loc or loc.get("state") == state else f"  WRONG STATE {loc.get('state')}"
        print(f"{city + ', ' + state:22} {loc.get('status') or d.get('error')!s:10} "
              f"{loc.get('station_id') or '-':12} {'cached' if d.get('cache') else 'loaded':7}"
              f"{time.time() - t0:6.1f} s{flag}", flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--url")
    a = ap.parse_args()
    if a.check:
        sys.exit(1 if check() else 0)
    if a.url:
        load(a.url)
