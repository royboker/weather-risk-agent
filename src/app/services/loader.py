"""Load a city's data on demand and cache it in D1. One code path for the seed run
(ahead of time) and for the agent (at question time).

ensure_location(city, state):
  cache hit -> return the stored location
  geocode (Open-Meteo) -> county FIPS (FEMA NRI point lookup, Census fallback) -> stations ->
  download candidates and count real coverage -> choose -> write daily rows ->
  OpenFEMA for the county -> write the location row LAST (a failed load is never a cache hit)

If NOAA doesn't answer for a station that could still be chosen, nothing is saved: keeping
the next station would make a passing outage permanent (Bozeman got a station with 35% snow
coverage because the one with full records timed out). The next question tries again.
"""

import difflib
import json
import time
from datetime import date, datetime, timezone
from urllib.parse import quote

from app.config import (DISASTERS_SINCE, GATE_ELEMENTS, MAX_STATION_KM, MIN_COVERAGE,
                        NOAA_TIMEOUT_S, WEATHER_INCIDENT_TYPES, WINDOW_START)
from app.core import noaa
from app.core.nri import NRI_QUERY_URL
from app.core.rows import decode_location as _decode
from app.core.geo import (STATES, bbox, normalize_name, pick_place, query_variants, region_of,
                          slug, state_abbr)
from app.core.sqlbatch import insert_chunks
from app.core.stations import choose, shortlist
from app.services.d1 import D1
from app.services.http import HttpError, get_json

GEOCODE_URL = ("https://geocoding-api.open-meteo.com/v1/search?name={q}&count=10"
               "&countryCode=US&language=en&format=json")
# County containing a point, from FEMA's own NRI layer: the FIPS always joins to nri_county,
# and independent cities resolve correctly (St. Louis city 29510, not St. Louis County 29189).
NRI_POINT_URL = (NRI_QUERY_URL + "?geometry={lon},{lat}&geometryType=esriGeometryPoint&inSR=4326"
                 "&spatialRel=esriSpatialRelIntersects&outFields=STCOFIPS,COUNTY,STATEABBRV"
                 "&returnGeometry=false&f=json")
NRI_BOX_URL = (NRI_QUERY_URL + "?geometry={xmin},{ymin},{xmax},{ymax}"
               "&geometryType=esriGeometryEnvelope&inSR=4326"
               "&spatialRel=esriSpatialRelIntersects&outFields=STCOFIPS,COUNTY,STATEABBRV"
               "&returnGeometry=false&f=json")
COUNTY_SEARCH_DEG = 0.02  # ~2 km: a coastal point can sit just outside a generalised county shape
CENSUS_URL = ("https://geocoding.geo.census.gov/geocoder/geographies/coordinates?x={lon}&y={lat}"
              "&benchmark=Public_AR_Current&vintage=Current_Current&layers=Counties&format=json")
OPENFEMA_URL = ("https://www.fema.gov/api/open/v2/DisasterDeclarationsSummaries?$filter={f}"
                "&$select=disasterNumber,declarationDate,incidentType,declarationTitle,"
                "incidentBeginDate,incidentEndDate,declarationType"
                "&$orderby=declarationDate%20desc&$top=1000")

DAILY_COLUMNS = ["station_id", "date", "prcp_mm", "snow_mm", "tmax_c", "tmin_c", "wsf5_ms"]

# A misspelling check for names typed without a state (see _check_misspelling).
SMALL_PLACE = 50_000   # a match smaller than this (or with no population) is checked
BIG_PLACE = 100_000    # only loaded places this big are offered instead
BIGGER_BY = 20         # and only when they are this many times bigger


class LocationNotFound(Exception):
    pass


class DataUnavailable(Exception):
    """An upstream source failed; nothing is cached so the next ask retries. transient: the
    same request can work later (no answer, a 5xx), as opposed to a 4xx."""

    def __init__(self, message: str, transient: bool = True):
        super().__init__(message)
        self.transient = transient


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _ms(t0: float) -> int:
    return int((time.perf_counter() - t0) * 1000)


class Loader:
    def __init__(self, db: D1, today: date | None = None):
        self.db = db
        self.today = today or datetime.now(timezone.utc).date()
        self.logs: list[tuple] = []  # source_log rows, written with the final batch

    def _log(self, source, target, url, status, rows=None, ms=None, detail=None):
        self.logs.append((source, target, url, status, rows, ms, detail, _now()))

    def _log_statements(self) -> list[tuple[str, list]]:
        stmts = insert_chunks("source_log", ["source", "target", "url", "status", "rows", "ms",
                                             "detail", "at"], self.logs, verb="INSERT")
        self.logs = []
        return stmts

    # ---------- location ----------

    async def ensure_location(self, city: str, state: str | None = None, is_hub: bool = False) -> dict:
        try:
            return await self._ensure_location(city, state, is_hub)
        except DataUnavailable:
            if self.logs:  # what failed stays visible in source_log, though nothing is saved
                try:
                    await self.db.batch(self._log_statements())
                except Exception:  # noqa: BLE001 - never hide the real error behind the log
                    pass
            raise

    async def _ensure_location(self, city: str, state: str | None, is_hub: bool) -> dict:
        t_start = time.perf_counter()
        abbr = state_abbr(state)
        if state and not abbr:
            raise LocationNotFound(f"Unknown US state '{state}'")
        alias = normalize_name(city) + (f"|{abbr}" if abbr else "")

        cached = await self.db.first(
            "SELECT l.* FROM location_aliases a JOIN locations l ON l.id = a.location_id "
            "WHERE a.alias = ?", alias)
        if cached:
            if not abbr:
                await self._check_misspelling(city, cached["city"], cached["state"],
                                              cached.get("population"))
            return await self._cache_hit(cached, is_hub, _ms(t_start))

        timings: dict = {}
        t0 = time.perf_counter()
        place, alternatives = await self._geocode(city, abbr)
        timings["geocode_ms"] = _ms(t0)
        if not abbr:  # before anything is loaded for it
            await self._check_misspelling(city, place["name"], place["state"],
                                          place.get("population"))
        loc_id = slug(place["name"], place["state"])

        existing = await self.db.first("SELECT * FROM locations WHERE id = ?", loc_id)
        if existing:  # same place reached by a new spelling, e.g. "Chicago" after "Chicago, IL"
            if not abbr and alternatives:
                # a hub was loaded with its state, so it has no other-state alternatives yet:
                # keep the ones this state-less search found ("Kansas City" -> also KS)
                existing["alternatives"] = json.dumps(alternatives)
                await self.db.run("UPDATE locations SET alternatives = ? WHERE id = ?",
                                  existing["alternatives"], loc_id)
            await self.db.run("INSERT OR IGNORE INTO location_aliases (alias, location_id) VALUES (?, ?)",
                              alias, loc_id)
            return await self._cache_hit(existing, is_hub, _ms(t_start))

        lat, lon = place["latitude"], place["longitude"]
        t0 = time.perf_counter()
        county_fips, county_name = await self._county(lat, lon)
        timings["county_ms"] = _ms(t0)

        t0 = time.perf_counter()
        station_pick = await self._pick_station(lat, lon, timings)
        timings["stations_total_ms"] = _ms(t0)

        t0 = time.perf_counter()
        n_disasters = await self._ensure_disasters(county_fips) if county_fips else None
        timings["openfema_ms"] = _ms(t0)

        chosen, status = station_pick["chosen"], station_pick["status"]
        row = {
            "id": loc_id, "city": place["name"], "state": place["state"],
            "state_name": STATES[place["state"]][0], "region": region_of(place["state"]),
            "lat": lat, "lon": lon, "population": place.get("population"),
            "county_fips": county_fips, "county_name": county_name,
            "station_id": chosen["station"]["id"] if chosen else None,
            "station_distance_km": chosen["station"]["distance_km"] if chosen else None,
            "status": status,
            "missing_elements": json.dumps(chosen["gate"]["missing"] + chosen["gate"]["flags"]
                                           if chosen else list(GATE_ELEMENTS) + ["WSF5"]),
            "selection": json.dumps(station_pick["selection"]),
            "alternatives": json.dumps(alternatives),
            "is_hub": 1 if is_hub else 0,
            "last_obs_date": chosen["last_obs_date"] if chosen else None,
            "loaded_at": _now(),
            "load_ms": None, "timings": None,
        }
        timings["total_ms"] = _ms(t_start)
        row["load_ms"], row["timings"] = timings["total_ms"], json.dumps(timings)

        t0 = time.perf_counter()
        cols = list(row)
        final = [(f"INSERT OR REPLACE INTO locations ({', '.join(cols)}) VALUES "
                  f"({', '.join('?' * len(cols))})", [row[c] for c in cols]),
                 ("INSERT OR REPLACE INTO location_aliases (alias, location_id) VALUES (?, ?)",
                  [alias, loc_id])]
        await self.db.batch(final + self._log_statements())
        timings["final_write_ms"] = _ms(t0)
        return {"cache": False, "location": _decode(row), "disasters": n_disasters,
                "timings": timings}

    async def _cache_hit(self, row: dict, is_hub: bool, ms: int) -> dict:
        if is_hub and not row.get("is_hub"):
            await self.db.run("UPDATE locations SET is_hub = 1 WHERE id = ?", row["id"])
            row["is_hub"] = 1
        return {"cache": True, "location": _decode(row), "timings": {"total_ms": ms}}

    async def _geocode(self, city: str, abbr: str | None) -> tuple[dict, list]:
        results = []
        for q in query_variants(city):
            url = GEOCODE_URL.format(q=quote(q))
            try:
                data, ms = await get_json(url)
            except HttpError as e:
                self._log("geocode", city, url, "error", detail=str(e))
                raise DataUnavailable(f"Geocoder failed for '{city}'") from e
            found = (data or {}).get("results") or []
            self._log("geocode", city, url, "ok" if found else "empty", len(found), ms)
            results.extend(found)
        place, alternatives = pick_place(results, city, abbr)
        if not place:
            where = f", {abbr}" if abbr else ""
            hint = await self._suggest(city, abbr)
            raise LocationNotFound(f"No US city named '{city}{where}' was found"
                                   + (f". Did you mean {hint}?" if hint else ""))
        return place, alternatives

    async def _suggest(self, city: str, abbr: str | None) -> str | None:
        """The closest name among places already loaded (the hubs and the largest cities),
        for a typo such as 'Philadelpia'. Only a suggestion: nothing is loaded from it."""
        rows = await self.db.all("SELECT DISTINCT city, state FROM locations")
        names = {}
        for r in rows:
            if not abbr or r["state"] == abbr:
                names.setdefault(normalize_name(r["city"]), f"{r['city']}, {r['state']}")
        best = difflib.get_close_matches(normalize_name(city), list(names), n=1, cutoff=0.8)
        return names[best[0]] if best else None

    async def _check_misspelling(self, typed: str, city: str, state: str,
                                 population: int | None) -> None:
        """A name typed without a state that matched only a small place, when a big loaded
        city has almost the same name: 'huston' finds Huston, ID, but surely means Houston, TX.
        Ask instead of guessing. Never runs when a state is given ("Huston, ID" loads)."""
        pop = population or 0
        if pop >= SMALL_PLACE:
            return
        want = normalize_name(typed)
        names: dict[str, dict] = {}
        for r in await self.db.all("SELECT city, state, population FROM locations "
                                   "WHERE population >= ? ORDER BY population DESC", BIG_PLACE):
            n = normalize_name(r["city"])
            if n != want and r["population"] >= BIGGER_BY * max(pop, 1):
                names.setdefault(n, r)
        best = difflib.get_close_matches(want, list(names), n=1, cutoff=0.8)
        if best:
            r = names[best[0]]
            raise LocationNotFound(
                f"'{typed}' without a state matched only {city}, {state}, a small place. Did "
                f"you mean {r['city']}, {r['state']}? Give the state to use {city}, {state}.")

    async def _county(self, lat: float, lon: float) -> tuple[str | None, str | None]:
        """County FIPS for a point. FEMA's NRI layer first; the Census geocoder as fallback
        (it works from a laptop but rejects requests from Cloudflare Workers, as does the FCC
        Area API, so in production FEMA decides). A point FEMA puts in no county gets a ~2 km
        box search: one county there is used, none means no county. If the sources error or
        the box meets several counties with no Census answer, nothing is cached: raise so the
        next ask retries."""
        target = f"{lat},{lon}"
        errors, nri_empty, box_empty, census_error = 0, False, False, False
        url = NRI_POINT_URL.format(lat=lat, lon=lon)
        try:
            data, ms = await get_json(url)
            feats = (data or {}).get("features") or []
            if "error" in (data or {}):
                raise HttpError(url, 200, str(data["error"]))
            if feats:
                a = feats[0]["attributes"]
                self._log("nri_point", target, url, "ok", 1, ms)
                return a["STCOFIPS"], f"{a['COUNTY']}, {a['STATEABBRV']}"
            self._log("nri_point", target, url, "empty", 0, ms)
            nri_empty = True
        except HttpError as e:
            errors += 1
            self._log("nri_point", target, url, "error", detail=str(e))
        if nri_empty:  # search a small box; accept it only if it meets exactly one county
            d = COUNTY_SEARCH_DEG
            url = NRI_BOX_URL.format(xmin=lon - d, ymin=lat - d, xmax=lon + d, ymax=lat + d)
            try:
                data, ms = await get_json(url)
                found = {f["attributes"]["STCOFIPS"]: f["attributes"]
                         for f in (data or {}).get("features") or []}
                self._log("nri_box", target, url, "ok" if len(found) == 1 else "ambiguous"
                          if found else "empty", len(found), ms)
                if len(found) == 1:
                    a = next(iter(found.values()))
                    return a["STCOFIPS"], f"{a['COUNTY']}, {a['STATEABBRV']}"
                box_empty = not found
            except HttpError as e:
                self._log("nri_box", target, url, "error", detail=str(e))
        url = CENSUS_URL.format(lat=lat, lon=lon)
        try:
            data, ms = await get_json(url)
            c = data["result"]["geographies"]["Counties"]
            if c:
                self._log("census", target, url, "ok", 1, ms)
                return c[0]["GEOID"], c[0]["NAME"]
            self._log("census", target, url, "empty", 0, ms)
        except (HttpError, KeyError, TypeError) as e:
            errors += 1
            census_error = True
            self._log("census", target, url, "error", detail=str(e))
        if errors == 2:
            raise DataUnavailable("county lookup failed (FEMA NRI and Census both errored)")
        if box_empty:  # FEMA: no county at the point or within ~2 km (offshore, say)
            return None, None
        if nri_empty and census_error:  # FEMA saw several counties near the point and Census
            raise DataUnavailable(        # failed: unknown, so nothing is cached
                "county lookup inconclusive: the point is near several counties in FEMA NRI "
                "and the Census check failed")
        return None, None  # no county contains this point: reported, not guessed

    # ---------- stations ----------

    async def _pick_station(self, lat: float, lon: float, timings: dict) -> dict:
        lat0, lat1, lon0, lon1 = bbox(lat, lon, MAX_STATION_KM)
        t0 = time.perf_counter()
        nearby = await self.db.all("SELECT * FROM stations WHERE lat BETWEEN ? AND ? "
                                   "AND lon BETWEEN ? AND ?", lat0, lat1, lon0, lon1)
        candidates = shortlist(nearby, lat, lon)
        timings["station_query_ms"] = _ms(t0)
        if not candidates:
            return {"chosen": None, "status": "fema_only",
                    "selection": {"reason": f"no station with rain and snowfall records "
                                            f"within {MAX_STATION_KM:.0f} km", "tried": []}}

        tried, errors, rows_by_station = [], [], {}
        for i, st in enumerate(candidates):
            t0 = time.perf_counter()
            try:
                result, rows = await self.measure_station(st)
            except DataUnavailable as e:
                if e.transient:  # it could still have been chosen: don't settle for the next
                    raise DataUnavailable(
                        f"NOAA did not answer for weather station {st['id']} ({e}). Nothing "
                        "was saved, so the next question tries again.") from e
                errors.append(f"{st['id']}: {e}")  # a 4xx: this station can't be read
                continue
            finally:
                timings[f"candidate{i + 1}_{st['id']}_ms"] = _ms(t0)
            tried.append({"station": st, **result})
            if rows is not None:
                rows_by_station[st["id"]] = rows
            if result["gate"]["passes"]:
                break

        chosen, status = choose(tried)
        if chosen is None:
            raise DataUnavailable("NOAA download failed for every nearby station: " + "; ".join(errors))

        if not chosen["daily_loaded"]:
            t0 = time.perf_counter()
            rows = rows_by_station.get(chosen["station"]["id"])
            if rows is None:  # chosen from cache (measured earlier, never stored): fetch again
                _, rows = await self.measure_station(chosen["station"], force=True)
            await self.write_daily(chosen["station"]["id"], rows)
            timings["d1_daily_write_ms"] = _ms(t0)

        selection = {
            "rule": f"within {MAX_STATION_KM:.0f} km; ranked by temperatures reported, airport "
                    f"(USW) first, then distance; first with >= {MIN_COVERAGE:.0%} of 2016-2025 "
                    f"days for {', '.join(GATE_ELEMENTS)} wins",
            "tried": [{"id": t["station"]["id"], "name": t["station"]["name"],
                       "distance_km": t["station"]["distance_km"], "coverage": t["coverage"],
                       "passes": t["gate"]["passes"], "missing": t["gate"]["missing"],
                       "stale": t["gate"]["stale"], "last_obs_date": t["last_obs_date"]}
                      for t in tried],
            "errors": errors,
            "reason": ("first candidate that passes the coverage gate" if status == "ready" else
                       "no candidate passed; kept the one with the best weakest-element coverage"),
        }
        return {"chosen": chosen, "status": status, "selection": selection}

    async def measure_station(self, st: dict, force: bool = False) -> tuple[dict, list | None]:
        """Coverage for a station: from station_data if measured before, else download.

        Returns (result, parsed rows or None when served from cache)."""
        if not force:
            cached = await self.db.first("SELECT * FROM station_data WHERE station_id = ?", st["id"])
            if cached:
                cov = {e: cached[f"cov_{e.lower()}"] for e in noaa.ELEMENTS}
                return ({"coverage": cov, "last_obs_date": cached["last_obs_date"],
                         "gate": noaa.gate(cov, cached["last_obs_date"], self.today),
                         "daily_loaded": bool(cached["daily_loaded"]), "from_cache": True}, None)

        url = noaa.noaa_url(st["id"], WINDOW_START, self.today)
        for attempt in (1, 2):
            try:
                raw, ms = await get_json(url, timeout_s=NOAA_TIMEOUT_S)
                break
            except HttpError as e:
                self._log("noaa", st["id"], url, "error", detail=str(e))
                # a quick failure is tried once more; after a timeout the next question retries
                if attempt == 2 or not e.transient or e.timed_out:
                    raise DataUnavailable(str(e), transient=e.transient) from e
        rows = noaa.parse_daily(raw or [])
        cov = noaa.coverage(rows)
        last = noaa.last_obs_date(rows)
        g = noaa.gate(cov, last, self.today)
        self._log("noaa", st["id"], url, "ok" if rows else "empty", len(rows), ms,
                  json.dumps({"coverage": cov, "last_obs_date": last}))
        await self.db.run(
            "INSERT OR REPLACE INTO station_data (station_id, first_date, last_obs_date, n_rows, "
            "cov_prcp, cov_snow, cov_tmax, cov_tmin, cov_wsf5, passes_gate, missing, daily_loaded, "
            "fetched_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, "
            "COALESCE((SELECT daily_loaded FROM station_data WHERE station_id = ?), 0), ?)",
            st["id"], rows[0]["date"] if rows else None, last, len(rows),
            cov["PRCP"], cov["SNOW"], cov["TMAX"], cov["TMIN"], cov["WSF5"],
            1 if g["passes"] else 0, json.dumps(g["missing"]), st["id"], _now())
        return ({"coverage": cov, "last_obs_date": last, "gate": g, "daily_loaded": False,
                 "from_cache": False}, rows)

    async def write_daily(self, station_id: str, rows: list[dict]) -> int:
        """All rows in one db.batch: multi-row INSERTs of <= 98 bound values each."""
        stmts = insert_chunks("daily_obs", DAILY_COLUMNS, noaa.to_db_rows(station_id, rows))
        stmts.append(("UPDATE station_data SET daily_loaded = 1 WHERE station_id = ?", [station_id]))
        await self.db.batch(stmts)
        return len(rows)

    # ---------- OpenFEMA ----------

    async def ensure_disasters(self, county_fips: str) -> int | None:
        """Load a county's weather disaster declarations once (cached in D1) and write the
        source log. None means OpenFEMA could not be reached; a later call retries."""
        n = await self._ensure_disasters(county_fips)
        logs = self._log_statements()
        if logs:
            await self.db.batch(logs)
        return n

    async def _ensure_disasters(self, county_fips: str) -> int | None:
        done = await self.db.first("SELECT n FROM disaster_loads WHERE county_fips = ?", county_fips)
        if done:
            return done["n"]
        f = (f"fipsStateCode eq '{county_fips[:2]}' and fipsCountyCode eq '{county_fips[2:]}' "
             f"and declarationDate ge '{DISASTERS_SINCE}T00:00:00.000Z'")
        url = OPENFEMA_URL.format(f=quote(f, safe="'"))
        try:
            data, ms = await get_json(url)
        except HttpError as e:
            self._log("openfema", county_fips, url, "error", detail=str(e))
            return None  # optional evidence: the location still loads; next load retries
        recs = [r for r in (data or {}).get("DisasterDeclarationsSummaries", [])
                if r.get("incidentType") in WEATHER_INCIDENT_TYPES]
        rows = {}
        for r in recs:  # one row per disaster for the county
            rows[r["disasterNumber"]] = (
                county_fips, r["disasterNumber"], (r.get("declarationDate") or "")[:10] or None,
                r.get("incidentType"), r.get("declarationTitle"),
                (r.get("incidentBeginDate") or "")[:10] or None,
                (r.get("incidentEndDate") or "")[:10] or None, r.get("declarationType"))
        stmts = insert_chunks("disasters", ["county_fips", "disaster_number", "declaration_date",
                                            "incident_type", "title", "incident_begin",
                                            "incident_end", "declaration_type"], list(rows.values()))
        stmts.append(("INSERT OR REPLACE INTO disaster_loads (county_fips, n, fetched_at) "
                      "VALUES (?, ?, ?)", [county_fips, len(rows), _now()]))
        await self.db.batch(stmts)
        self._log("openfema", county_fips, url, "ok" if rows else "empty", len(rows), ms)
        return len(rows)
