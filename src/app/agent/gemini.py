"""Gemini over REST from the Worker. Every call is counted (tools, final, repair and retry) so
the daily cap sees all of them."""

import asyncio
import json
import time

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


class GeminiError(Exception):
    pass


class Gemini:
    def __init__(self, api_key: str, model: str):
        self.api_key, self.model = api_key, model
        self.calls = 0
        self.ms = 0
        self.trace: list[dict] = []  # per call: kind, ms, status, token counts

    async def generate(self, system: str, contents: list, tools: list | None = None,
                       schema: dict | None = None, thinking: int | None = None) -> dict:
        """One generateContent call; one retry on 429/5xx. Returns the first candidate's
        content (sent back verbatim later, because it carries thought signatures)."""
        from workers import fetch  # Workers runtime only; tests use a fake client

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
        last = ""
        for attempt in range(2):
            self.calls += 1
            t0 = time.perf_counter()
            resp = await fetch(GEMINI_URL.format(model=self.model), method="POST",
                               headers={"content-type": "application/json",
                                        "x-goog-api-key": self.api_key}, body=payload)
            text = await resp.text()
            ms = int((time.perf_counter() - t0) * 1000)
            self.ms += ms
            entry = {"kind": "final" if schema else "tools",
                     "thinking_budget": "default" if thinking is None else thinking,
                     "ms": ms, "status": resp.status}
            self.trace.append(entry)
            if resp.status == 200:
                data = json.loads(text)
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
            last = f"HTTP {resp.status}: {text[:300]}"
            if resp.status == 429 or resp.status >= 500:
                await asyncio.sleep(1.5)
                continue
            break
        raise GeminiError(last)
