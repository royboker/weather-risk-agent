"""Gemini over REST from the Worker. Every call is counted (tools, final, repair, retries and
timed-out attempts) so the daily cap sees all of them."""

import asyncio
import json
import time

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
# A call that takes longer than this is abandoned and tried once more, to cut off stalls (one
# tool call took 52 s). Measured: tool choice 1.4-10 s; final answer 3-30 s when Gemini is
# busy, so its limit is higher (at 30 s a slow but normal final answer was cut off).
TIMEOUT_S = {"tools": 25.0, "final": 45.0}  # tools was 15 s: Gemini took 14-15 s at times on 22 Dec


class GeminiError(Exception):
    pass


class Gemini:
    def __init__(self, api_key: str, model: str, timeouts: dict | None = None):
        self.api_key, self.model = api_key, model
        self.timeouts = timeouts or TIMEOUT_S
        self.calls = 0
        self.ms = 0
        self.trace: list[dict] = []  # per call: kind, ms, status, token counts

    async def _post(self, payload: str) -> tuple[int, str]:
        from workers import fetch  # Workers runtime only; tests override _post
        resp = await fetch(GEMINI_URL.format(model=self.model), method="POST",
                           headers={"content-type": "application/json",
                                    "x-goog-api-key": self.api_key}, body=payload)
        return resp.status, await resp.text()

    async def generate(self, system: str, contents: list, tools: list | None = None,
                       schema: dict | None = None, thinking: int | None = None) -> dict:
        """One generateContent call; one retry on 429/5xx, a failed fetch, a reply that is not
        JSON, an empty answer or a timeout; then GeminiError (never a bare exception).
        Returns the first candidate's content (sent back verbatim later, because it carries
        thought signatures)."""
        body: dict = {"systemInstruction": {"parts": [{"text": system}]}, "contents": contents}
        if tools:
            body["tools"] = [{"functionDeclarations": tools}]
        config: dict = {}
        if schema:
            config.update(responseMimeType="application/json", responseJsonSchema=schema)
        if thinking is not None:  # a hard cap on thinking tokens; None = the model's default
            config["thinkingConfig"] = {"thinkingBudget": thinking}
        if config:
            body["generationConfig"] = config
        payload = json.dumps(body)
        kind = "final" if schema else "tools"
        last = ""
        for attempt in range(2):
            self.calls += 1
            entry = {"kind": kind, "thinking_budget": "default" if thinking is None else thinking}
            self.trace.append(entry)
            t0 = time.perf_counter()
            try:
                status, text = await asyncio.wait_for(self._post(payload), self.timeouts[kind])
            except asyncio.TimeoutError:
                ms = int((time.perf_counter() - t0) * 1000)
                self.ms += ms
                entry.update(ms=ms, status="timeout")
                last = f"no answer within {self.timeouts[kind]:g} s"
                continue  # try again at once
            except Exception as e:  # the fetch itself failed (e.g. "Network connection lost")
                ms = int((time.perf_counter() - t0) * 1000)
                self.ms += ms
                entry.update(ms=ms, status="network_error")
                last = f"request failed: {type(e).__name__}: {str(e)[:200]}"
                await asyncio.sleep(1.0)
                continue
            ms = int((time.perf_counter() - t0) * 1000)
            self.ms += ms
            entry.update(ms=ms, status=status)
            if status == 200:
                try:
                    data = json.loads(text)
                except ValueError:
                    entry["status"] = "bad_json"
                    last = f"the model service sent a reply that is not JSON: {text[:120]}"
                    continue
                u = data.get("usageMetadata") or {}
                entry.update(prompt_tokens=u.get("promptTokenCount"),
                             thought_tokens=u.get("thoughtsTokenCount"),
                             output_tokens=u.get("candidatesTokenCount"))
                cands = data.get("candidates") or []
                content = cands[0].get("content") if cands else None
                if not content or not content.get("parts"):
                    reason = cands[0].get("finishReason") if cands else data.get("promptFeedback")
                    last = f"empty response from the model ({reason})"
                    continue
                content.setdefault("role", "model")
                return content
            last = f"HTTP {status}: {text[:300]}"
            if status == 429 or status >= 500:
                await asyncio.sleep(1.5)
                continue
            break
        raise GeminiError(last)
