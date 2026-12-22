"""Outbound HTTP from the Worker (workers.fetch), returning parsed JSON plus timing."""

import json
import time

from workers import fetch


class HttpError(Exception):
    def __init__(self, url: str, status: int, body: str):
        super().__init__(f"HTTP {status} from {url.split('?')[0]}: {body[:200]}")
        self.status = status


async def get_json(url: str, headers: dict | None = None) -> tuple[object, int]:
    """GET url -> (parsed JSON, elapsed ms). Raises HttpError on a non-2xx answer."""
    t0 = time.perf_counter()
    resp = await fetch(url, method="GET", headers={"accept": "application/json", **(headers or {})})
    text = await resp.text()
    ms = int((time.perf_counter() - t0) * 1000)
    if not 200 <= resp.status < 300:
        raise HttpError(url, resp.status, text)
    if not text.strip():
        return None, ms
    try:
        return json.loads(text), ms
    except ValueError:  # e.g. an HTML block page sent with status 200
        raise HttpError(url, resp.status, "not JSON: " + text[:300]) from None
