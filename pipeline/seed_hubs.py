"""Load the 30 sample hubs (chosen by us: the brief has no hub list) through the Worker's own loader (the same code path the agent
uses at question time), one at a time, then check that every county joins to FEMA NRI.

    uv run python pipeline/seed_hubs.py --url https://weather-risk-agent.<you>.workers.dev
    uv run python pipeline/seed_hubs.py --url http://localhost:8787

Reads ADMIN_TOKEN from .dev.vars (never printed).
"""

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Explicit states so ambiguous names (Kansas City, Columbus, Newark) are never guessed.
HUBS = [
    # Midwest
    ("Chicago", "IL"), ("Minneapolis", "MN"), ("Indianapolis", "IN"), ("Columbus", "OH"),
    ("Kansas City", "MO"), ("St. Louis", "MO"), ("Detroit", "MI"), ("Milwaukee", "WI"),
    ("Omaha", "NE"),
    # South
    ("Dallas", "TX"), ("Houston", "TX"), ("Miami", "FL"), ("Atlanta", "GA"), ("Memphis", "TN"),
    ("Louisville", "KY"), ("Nashville", "TN"), ("Charlotte", "NC"), ("Jacksonville", "FL"),
    ("New Orleans", "LA"), ("San Antonio", "TX"),
    # West
    ("Denver", "CO"), ("Los Angeles", "CA"), ("Phoenix", "AZ"), ("Seattle", "WA"),
    ("Salt Lake City", "UT"), ("Las Vegas", "NV"),
    # Northeast
    ("Newark", "NJ"), ("Philadelphia", "PA"), ("Boston", "MA"), ("Allentown", "PA"),
]


def admin_token() -> str:
    for line in (ROOT / ".dev.vars").read_text().splitlines():
        if line.startswith("ADMIN_TOKEN="):
            return line.split("=", 1)[1].strip().strip('"')
    sys.exit("ADMIN_TOKEN missing in .dev.vars")


def call(url: str, token: str, body: dict | None = None) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body else None,
                                 method="POST" if body else "GET",
                                 headers={"content-type": "application/json", "x-admin-token": token,
                                          # Cloudflare blocks the default Python-urllib agent (error 1010)
                                          "user-agent": "weather-risk-agent-seed/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        return {"error": e.code, "detail": e.read().decode()[:300]}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    args = ap.parse_args()
    token = admin_token()
    base = args.url.rstrip("/")

    failures = []
    print(f"{'hub':22} {'fips':6} {'station':12} {'km':>5} {'status':9} {'PRCP':>5} {'SNOW':>5} "
          f"{'TMAX':>5} {'TMIN':>5} {'WSF5':>5} {'tries':>5} {'load s':>7}")
    for city, state in HUBS:
        t0 = time.time()
        d = call(f"{base}/api/admin/locations", token, {"city": city, "state": state, "is_hub": True})
        secs = time.time() - t0
        if "location" not in d:
            failures.append((city, state, d))
            print(f"{city + ', ' + state:22} ERROR {d}")
            continue
        loc = d["location"]
        tried = (loc.get("selection") or {}).get("tried", [])
        cov = next((t["coverage"] for t in tried if t["id"] == loc["station_id"]), {})
        pct = lambda e: f"{cov[e] * 100:5.1f}" if e in cov and cov[e] is not None else "  n/a"
        print(f"{city + ', ' + state:22} {loc['county_fips'] or '-':6} {loc['station_id'] or '-':12} "
              f"{loc['station_distance_km'] or 0:5.1f} {loc['status']:9} {pct('PRCP')} {pct('SNOW')} "
              f"{pct('TMAX')} {pct('TMIN')} {pct('WSF5')} {len(tried):5} {secs:7.1f}")

    stats = call(f"{base}/api/admin/stats", token)
    print("\nunjoined county FIPS (must be empty):", stats.get("unjoined_fips"))
    print("locations by status/hub:", stats.get("locations"))
    print("daily_obs:", stats.get("daily_obs"))
    if failures or stats.get("unjoined_fips"):
        sys.exit(1)


if __name__ == "__main__":
    main()
