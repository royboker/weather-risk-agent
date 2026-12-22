from app.core import geo
from app.core.stations import choose, shortlist

SPRINGFIELDS = [
    {"name": "Springfield", "admin1": "Missouri", "population": 170188, "feature_code": "PPLA2",
     "latitude": 37.2, "longitude": -93.3},
    {"name": "Springfield", "admin1": "Illinois", "population": 114394, "feature_code": "PPLA",
     "latitude": 39.8, "longitude": -89.6},
    {"name": "Springfield", "admin1": "Massachusetts", "population": 154341, "feature_code": "PPL",
     "latitude": 42.1, "longitude": -72.6},
    {"name": "Springfield Gardens", "admin1": "New York", "population": 9000, "feature_code": "PPL",
     "latitude": 40.6, "longitude": -73.7},
]


def test_ambiguous_city_picks_largest_and_lists_alternatives():
    place, alts = geo.pick_place(SPRINGFIELDS, "Springfield")
    assert place["state"] == "MO"
    assert [a["state"] for a in alts] == ["MA", "IL"]  # by population; fuzzy 'Gardens' dropped


def test_state_filter_wins_over_population():
    place, _ = geo.pick_place(SPRINGFIELDS, "springfield", "Illinois")
    assert place["state"] == "IL"
    place, _ = geo.pick_place(SPRINGFIELDS, "Springfield", "il")
    assert place["state"] == "IL"


def test_non_places_and_fuzzy_matches_are_ignored():
    results = [
        {"name": "Louisiana Noname 94 Dam", "admin1": "Louisiana", "feature_code": "DAM"},
        {"name": "Torrington", "admin1": "Connecticut", "population": 34906, "feature_code": "PPL"},
        {"name": "New Orleans", "admin1": "Louisiana", "population": 362701, "feature_code": "PPLA2",
         "latitude": 29.95, "longitude": -90.07},
    ]
    place, alts = geo.pick_place(results, "New Orleans")
    assert place["name"] == "New Orleans" and alts == []


def test_saint_and_st_are_the_same_place():
    assert geo.normalize_name("Saint Louis") == geo.normalize_name("St. Louis") == "st louis"
    assert geo.query_variants("Saint Louis") == ["Saint Louis", "St. Louis"]
    assert geo.query_variants("St. Louis") == ["St. Louis", "Saint Louis"]
    results = [{"name": "St Louis", "admin1": "Missouri", "population": 279695,
                "feature_code": "PPLA2", "latitude": 38.6, "longitude": -90.2}]
    place, _ = geo.pick_place(results, "Saint Louis")
    assert place["state"] == "MO"


def test_no_match_returns_none():
    assert geo.pick_place(SPRINGFIELDS, "Atlantis") == (None, [])


def test_region_and_slug():
    assert geo.region_of("IL") == "Midwest" and geo.region_of("TX") == "South"
    assert geo.slug("St. Louis", "MO") == "st-louis-mo"


def _st(id, lat, lon, usw, temps=True, gusts=True):
    return {"id": id, "name": id, "lat": lat, "lon": lon, "is_usw": usw,
            "tmax_last": 2026 if temps else None, "tmin_last": 2026 if temps else None,
            "wsf5_last": 2026 if gusts else None}


def test_shortlist_prefers_station_with_gusts():
    lat, lon = 39.739, -104.985  # Denver city centre
    stations = [_st("STAPLETON", 39.763, -104.869, 1, gusts=False),  # ~10 km, no WSF5 ever
                _st("DEN_INTL", 39.847, -104.656, 1)]                # ~30 km, WSF5 1995-2026
    assert [s["id"] for s in shortlist(stations, lat, lon)] == ["DEN_INTL", "STAPLETON"]


def test_shortlist_prefers_temps_then_airport_then_distance():
    lat, lon = 41.85, -87.65  # Chicago
    stations = [
        _st("COOP_NEAR", 41.86, -87.66, 0, temps=False),  # closest but no temperatures
        _st("USW_MIDWAY", 41.79, -87.75, 1),
        _st("USW_OHARE", 41.96, -87.93, 1),
        _st("COOP_TEMPS", 41.80, -87.60, 0),
        _st("FAR", 43.0, -87.9, 1),                          # > 50 km
    ]
    ids = [s["id"] for s in shortlist(stations, lat, lon)]
    assert ids == ["USW_MIDWAY", "USW_OHARE", "COOP_TEMPS"]


def test_choose_first_passing_else_best_partial():
    def t(id, passes, weakest):
        return {"station": {"id": id}, "gate": {"passes": passes, "rank_key": (weakest, weakest)}}
    chosen, status = choose([t("midway", False, 0.05), t("ohare", True, 1.0)])
    assert (chosen["station"]["id"], status) == ("ohare", "ready")
    chosen, status = choose([t("a", False, 0.4), t("b", False, 0.8)])
    assert (chosen["station"]["id"], status) == ("b", "partial")
    assert choose([]) == (None, "fema_only")
