"""Row helpers shared by services (pure, no Workers runtime)."""

import json

JSON_COLUMNS = ("missing_elements", "selection", "alternatives", "timings")


def decode_location(row: dict) -> dict:
    """JSON text columns -> Python objects for API responses."""
    out = dict(row)
    for k in JSON_COLUMNS:
        if isinstance(out.get(k), str):
            out[k] = json.loads(out[k])
    out["is_hub"] = bool(out.get("is_hub"))
    return out
