"""The model adapter, against a transport that never leaves the process."""

import json
from typing import Any

import httpx
import pytest

from app.modules.billing.domain.brief import BRIEF_SCHEMA
from app.modules.billing.infrastructure.anthropic_brief_writer import (
    AnthropicBriefWriter,
)

pytestmark = pytest.mark.asyncio

CONTEXT = {"period": "July 2026", "findings": [], "sessions": []}
BRIEF = {
    "can_close": True,
    "headline": "Nothing to fix.",
    "issues": [],
    "not_assessed": [],
}


def writer(handler: Any) -> AnthropicBriefWriter:
    return AnthropicBriefWriter(
        "test-key", "a-model", transport=httpx.MockTransport(handler)
    )


def reply(payload: Any, status: int = 200) -> httpx.Response:
    return httpx.Response(
        status, json={"content": [{"type": "text", "text": json.dumps(payload)}]}
    )


async def test_the_request_carries_the_context_the_schema_and_no_more() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return reply(BRIEF)

    draft = await writer(handler).write(CONTEXT)

    body = json.loads(seen[0].content)
    assert seen[0].headers["x-api-key"] == "test-key"
    assert body["model"] == "a-model"
    assert json.loads(body["messages"][0]["content"]) == CONTEXT
    assert body["output_config"]["format"] == {
        "type": "json_schema",
        "schema": BRIEF_SCHEMA,
    }
    assert "manager" in body["system"]
    assert draft.payload == BRIEF
    assert draft.error is None
    assert len(draft.prompt_sha256) == 64


async def test_an_action_in_another_capitalisation_is_normalised() -> None:
    issue = {
        "finding_codes": ["UNASSIGNED_ENERGY"],
        "session_ids": [],
        "blocks_closing": True,
        "explanation": "x",
        "next_step": "Assign_Unit",
        "next_step_detail": "y",
    }

    draft = await writer(lambda request: reply(BRIEF | {"issues": [issue]})).write(
        CONTEXT
    )

    assert draft.payload["issues"][0]["next_step"] == "assign_unit"


async def test_an_error_status_becomes_an_error_without_the_response_body() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": {"message": "invalid x-api-key"}})

    draft = await writer(handler).write(CONTEXT)

    assert draft.payload is None
    assert draft.error == "the model returned HTTP 401"


async def test_a_network_failure_becomes_an_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route")

    draft = await writer(handler).write(CONTEXT)

    assert draft.error == "the model could not be reached (ConnectError)"


async def test_text_that_is_not_json_becomes_an_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"content": [{"type": "text", "text": "I cannot help."}]}
        )

    draft = await writer(handler).write(CONTEXT)

    assert draft.error == "the model did not return JSON (stop_reason=None)"


async def test_an_answer_cut_off_by_the_token_limit_says_so() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "stop_reason": "max_tokens",
                "content": [{"type": "text", "text": '{"can_close": false, "head'}],
            },
        )

    draft = await writer(handler).write(CONTEXT)

    assert draft.payload is None
    assert draft.error == "the model's answer was cut off at 16000 tokens"


async def test_the_request_leaves_room_for_a_month_with_many_findings() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return reply(BRIEF)

    await writer(handler).write(CONTEXT)

    assert json.loads(seen[0].content)["max_tokens"] >= 16000
