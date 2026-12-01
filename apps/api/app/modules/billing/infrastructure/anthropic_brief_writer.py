"""The one place the product talks to a language model.

An adapter behind `BriefWriter`: the domain and the use case know that a brief
gets written, not by whom. The request asks for JSON matching the brief's
schema; whatever comes back goes through `check_brief` before it is shown.
"""

import json
from hashlib import sha256
from pathlib import Path
from typing import Any

import httpx

from app.modules.billing.application.write_brief import BriefDraft
from app.modules.billing.domain.brief import BRIEF_SCHEMA, PROMPT_VERSION

API_URL = "https://api.anthropic.com/v1/messages"
PROMPT_PATH = Path(__file__).parent / "prompts" / f"closing-brief-{PROMPT_VERSION}.md"
# A month with many findings needs room: every issue lists its sessions by
# identifier, and an answer cut off mid-object is not JSON at all. The first
# real month (58 sessions, 11 findings) did not fit in 4,000 tokens.
MAX_TOKENS = 16000
TIMEOUT_SECONDS = 120


class AnthropicBriefWriter:
    def __init__(
        self,
        api_key: str,
        model: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._api_key = api_key
        self._model = model
        self._transport = transport
        self._prompt = PROMPT_PATH.read_text("utf-8")
        self._prompt_sha256 = sha256(self._prompt.encode("utf-8")).hexdigest()

    def _draft(self, payload: Any = None, error: str | None = None) -> BriefDraft:
        return BriefDraft(
            payload=payload,
            model=self._model,
            prompt_sha256=self._prompt_sha256,
            error=error,
        )

    async def write(self, context: dict[str, Any]) -> BriefDraft:
        body = {
            "model": self._model,
            "max_tokens": MAX_TOKENS,
            "system": self._prompt,
            "messages": [{"role": "user", "content": json.dumps(context)}],
            "output_config": {
                "format": {"type": "json_schema", "schema": BRIEF_SCHEMA}
            },
        }
        headers = {
            "x-api-key": self._api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }
        try:
            async with httpx.AsyncClient(
                timeout=TIMEOUT_SECONDS, transport=self._transport
            ) as client:
                response = await client.post(API_URL, headers=headers, json=body)
        except httpx.HTTPError as error:
            return self._draft(
                error=f"the model could not be reached ({type(error).__name__})"
            )
        if response.status_code != 200:
            # The response body can echo request details; the status is enough.
            return self._draft(error=f"the model returned HTTP {response.status_code}")
        body_json = response.json()
        text = "".join(
            block.get("text", "")
            for block in body_json.get("content", [])
            if block.get("type") == "text"
        )
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            stop_reason = body_json.get("stop_reason")
            if stop_reason == "max_tokens":
                return self._draft(
                    error=f"the model's answer was cut off at {MAX_TOKENS} tokens"
                )
            return self._draft(
                error=f"the model did not return JSON (stop_reason={stop_reason})"
            )
        if isinstance(payload, dict):
            for issue in payload.get("issues", []):
                # The API may return an enum value in different capitalisation.
                if isinstance(issue, dict) and isinstance(issue.get("next_step"), str):
                    issue["next_step"] = issue["next_step"].lower()
        return self._draft(payload=payload)
