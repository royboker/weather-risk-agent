"""Outbound HTTP from the Worker (workers.fetch), returning parsed JSON plus timing."""

import asyncio
import json
import time

from workers import fetch

TIMEOUT_S = 20.0  # geocoder, FEMA and Census answer within 2 s (source_log, 22 Dec)


class HttpError(Exception):
    def __init__(self, url: str, status: int, body: str, timed_out: bool = False):
        super().__init__(f"HTTP {status} from {url.split('?')[0]}: {body[:200]}" if status else
                         f"{body[:200]} from {url.split('?')[0]}")
        self.status = status
        self.timed_out = timed_out

    @property
    def transient(self) -> bool:
        """Only a 4xx (other than 408 timeout and 429 rate limit) will fail the same way
        again. Anything else can work later: no answer, a network error, a 5xx, or a 200
        that isn't JSON (a block page)."""
        return not (400 <= self.status < 500 and self.status not in (408, 429))


async def _get(url: str, headers: dict | None) -> tuple[int, str]:
    resp = await fetch(url, method="GET", headers={"accept": "application/json", **(headers or {})})
    return resp.status, await resp.text()


async def get_json(url: str, headers: dict | None = None,
                   timeout_s: float = TIMEOUT_S) -> tuple[object, int]:
    """GET url -> (parsed JSON, elapsed ms). Raises HttpError on a non-2xx answer, on no
    answer within timeout_s, and on a network error."""
    t0 = time.perf_counter()
    try:
        status, text = await asyncio.wait_for(_get(url, headers), timeout_s)
    except asyncio.TimeoutError:
        raise HttpError(url, 0, f"no answer within {timeout_s:g} s", timed_out=True) from None
    except OSError as e:  # the runtime's fetch failed (connection reset, DNS)
        raise HttpError(url, 0, f"network error: {e}") from None
    ms = int((time.perf_counter() - t0) * 1000)
    if not 200 <= status < 300:
        raise HttpError(url, status, text)
    if not text.strip():
        return None, ms
    try:
        return json.loads(text), ms
    except ValueError:  # e.g. an HTML block page sent with status 200
        raise HttpError(url, status, "not JSON: " + text[:300]) from None
