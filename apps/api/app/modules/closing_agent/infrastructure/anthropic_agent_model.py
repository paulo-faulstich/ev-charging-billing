"""The agent's model, over the Anthropic Messages API with tool use.

No SDK and no framework: one HTTP call per turn. Rate limits and overloads are
retried with backoff; any other failure ends the turn with an error the loop
records, never with an exception the manager would see.
"""

import asyncio
from typing import Any

import httpx

from app.modules.closing_agent.application.run_agent import ModelTurn

API_URL = "https://api.anthropic.com/v1/messages"
MAX_TOKENS = 8000
TIMEOUT_SECONDS = 120
RETRY_ON = {429, 500, 502, 503, 529}


class AnthropicAgentModel:
    def __init__(
        self,
        api_key: str,
        model: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        retries: int = 4,
    ) -> None:
        self.model = model
        self._headers = {
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }
        self._transport = transport
        self._retries = retries

    async def respond(
        self,
        *,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: dict[str, Any],
    ) -> ModelTurn:
        body = {
            "model": self.model,
            "max_tokens": MAX_TOKENS,
            "system": system,
            "messages": messages,
            "tools": tools,
            "tool_choice": tool_choice,
        }
        response = None
        async with httpx.AsyncClient(
            timeout=TIMEOUT_SECONDS, transport=self._transport
        ) as client:
            for attempt in range(self._retries + 1):
                try:
                    response = await client.post(
                        API_URL, headers=self._headers, json=body
                    )
                except httpx.HTTPError as error:
                    return ModelTurn(
                        [], None, error=f"unreachable ({type(error).__name__})"
                    )
                if response.status_code not in RETRY_ON or attempt == self._retries:
                    break
                await asyncio.sleep(2**attempt)
        assert response is not None
        if response.status_code != 200:
            return ModelTurn([], None, error=_describe(response))
        payload = response.json()
        usage = payload.get("usage", {})
        return ModelTurn(
            content=list(payload.get("content", [])),
            stop_reason=payload.get("stop_reason"),
            input_tokens=int(usage.get("input_tokens", 0)),
            output_tokens=int(usage.get("output_tokens", 0)),
        )


def _describe(response: httpx.Response) -> str:
    """The status and the API's own error type and message, never the request."""
    try:
        error = response.json().get("error", {})
        detail = f"{error.get('type', '')}: {str(error.get('message', ''))[:200]}"
    except ValueError:
        detail = ""
    return f"HTTP {response.status_code} {detail}".strip()
