from app.core.nri import hazard_status, split_feature
from app.core.sqlbatch import insert_chunks


def test_nri_null_reasons_are_kept_apart():
    assert hazard_status("Not Applicable") == "not_applicable"   # Denver hurricane
    assert hazard_status("Insufficient Data") == "insufficient_data"
    assert hazard_status("No Rating") == "no_rating"             # Miami winter: a real 0
    assert hazard_status("Very High") == "rated"
    assert hazard_status(None) == "missing"


def test_split_feature_keeps_none():
    attrs = {"STCOFIPS": "08031", "COUNTY": "Denver", "HRCN_AFREQ": None, "HRCN_RISKR": "Not Applicable",
             "WNTW_AFREQ": 13.7, "WNTW_RISKR": "Relatively High"}
    county, hazards = split_feature(attrs)
    by = {h[1]: h for h in hazards}
    assert county[0] == "08031"
    assert by["HRCN"][3] is None and by["HRCN"][7] == "not_applicable"
    assert by["WNTW"][3] == 13.7 and by["WNTW"][7] == "rated"


def test_batches_stay_under_100_params_and_keep_every_row():
    rows = [("S", f"d{i}", float(i), None, 1.0, None, 2.0) for i in range(4000)]
    stmts = insert_chunks("daily_obs", ["a", "b", "c", "d", "e", "f", "g"], rows)
    assert all(len(p) <= 100 for _, p in stmts)
    assert len(stmts[0][1]) == 98                      # 14 rows x 7 columns
    assert sum(len(p) for _, p in stmts) == 4000 * 7
    assert stmts[0][1][3] is None                      # NULL survives batching
    assert stmts[0][0].count("(?, ?, ?, ?, ?, ?, ?)") == 14
