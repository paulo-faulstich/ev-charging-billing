"""One call to the Anthropic Messages API that returns JSON matching a schema."""

import json
import time
from dataclasses import dataclass
from typing import Any

import httpx

API_URL = "https://api.anthropic.com/v1/messages"
RETRY_ON = {429, 500, 529}


@dataclass(frozen=True, slots=True)
class JsonReply:
    data: dict[str, Any] | None
    latency_s: float
    input_tokens: int = 0
    output_tokens: int = 0
    error: str | None = None

    @property
    def key_rejected(self) -> bool:
        return bool(self.error) and str(self.error).startswith(("HTTP 401", "HTTP 403"))


class JsonClient:
    def __init__(self, api_key: str, *, max_tokens: int = 4000) -> None:
        self._client = httpx.Client(timeout=120)
        self._max_tokens = max_tokens
        self._headers = {
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }

    def ask(
        self, *, model: str, system: str, user: str, schema: dict[str, Any]
    ) -> JsonReply:
        body = {
            "model": model,
            "max_tokens": self._max_tokens,
            "system": system,
            "messages": [{"role": "user", "content": user}],
            "output_config": {"format": {"type": "json_schema", "schema": schema}},
        }
        started = time.perf_counter()
        for attempt in range(4):
            response = self._client.post(API_URL, headers=self._headers, json=body)
            if response.status_code not in RETRY_ON:
                break
            time.sleep(2**attempt)
        latency = time.perf_counter() - started
        if response.status_code != 200:
            return JsonReply(
                data=None,
                latency_s=latency,
                error=f"HTTP {response.status_code}: {response.text[:300]}",
            )
        payload = response.json()
        usage = payload.get("usage", {})
        input_tokens = int(usage.get("input_tokens", 0))
        output_tokens = int(usage.get("output_tokens", 0))
        text = "".join(
            block.get("text", "")
            for block in payload.get("content", [])
            if block.get("type") == "text"
        )
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            return JsonReply(
                data=None,
                latency_s=latency,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                error=f"not JSON (stop_reason={payload.get('stop_reason')})",
            )
        return JsonReply(
            data=data,
            latency_s=latency,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )
