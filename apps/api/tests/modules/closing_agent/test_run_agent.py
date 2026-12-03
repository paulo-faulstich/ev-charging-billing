"""The agent's loop, driven by a scripted model: no network, no cost."""

import copy
import json
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import httpx
import pytest
from test_tools import NIGHT, session, uid, world

from app.modules.closing_agent.application.run_agent import (
    MAX_NUDGES,
    MAX_TOOL_CALLS,
    NUDGE,
    SUBMIT_PLAN,
    ModelTurn,
    run_agent,
)
from app.modules.closing_agent.infrastructure.anthropic_agent_model import (
    AnthropicAgentModel,
)
from app.modules.closing_agent.infrastructure.prompt import load_prompt

pytestmark = pytest.mark.asyncio


def use(name: str, payload: Any, ident: str = "t") -> dict[str, Any]:
    return {"type": "tool_use", "id": ident, "name": name, "input": payload}


@dataclass
class ScriptedModel:
    replies: list[list[dict[str, Any]]]
    model: str = "scripted"
    seen: list[dict[str, Any]] = field(default_factory=list)

    async def respond(self, **request: Any) -> ModelTurn:
        # What the model saw at this turn, not the conversation as it grew.
        self.seen.append(copy.deepcopy(request))
        content = self.replies.pop(0) if self.replies else []
        return ModelTurn(content, "tool_use", input_tokens=100, output_tokens=20)


def orphan_month():  # type: ignore[no-untyped-def]
    return world(
        [
            session("known", NIGHT, "10"),
            session("orphan", NIGHT + timedelta(days=2), "7", unit=None, card="04A1"),
        ]
    )


async def test_the_model_investigates_then_submits() -> None:
    month = orphan_month()
    plan = {"entries": []}
    model = ScriptedModel(
        [
            [use("get_period", {}, "a")],
            [use("get_card", {"card_id": "04A1"}, "b")],
            [use(SUBMIT_PLAN, plan, "c")],
        ]
    )

    run = await run_agent(month, model, system="s", prompt_version="v")

    assert run.stopped == "submitted"
    assert run.plan == plan
    assert [call.name for call in run.tool_calls] == ["get_period", "get_card"]
    assert run.tool_calls[1].output["card_id"] == "04A1"
    assert (run.turns, run.input_tokens, run.output_tokens) == (3, 300, 60)


async def test_the_first_message_lists_every_blocking_item() -> None:
    month = orphan_month()
    model = ScriptedModel([[use(SUBMIT_PLAN, {"entries": []})]])

    run = await run_agent(month, model, system="s", prompt_version="v")

    opening = model.seen[0]["messages"][0]["content"]
    assert [item["code"] for item in run.items] == ["UNASSIGNED_ENERGY"]
    assert str(uid("orphan")) in opening
    # Some models refuse a forced tool choice; every model gets the same rule.
    assert model.seen[0]["tool_choice"] == {"type": "auto"}


async def test_tool_results_go_back_to_the_model_and_errors_are_marked() -> None:
    month = orphan_month()
    model = ScriptedModel(
        [
            [use("get_session", {"session_id": "nope"}, "x")],
            [use(SUBMIT_PLAN, {"entries": []})],
        ]
    )

    await run_agent(month, model, system="s", prompt_version="v")

    result = model.seen[1]["messages"][-1]["content"][0]
    assert result["tool_use_id"] == "x"
    assert result["is_error"] is True
    assert "error" in json.loads(result["content"])


async def test_after_the_budget_the_model_can_only_submit() -> None:
    month = orphan_month()
    replies = [[use("get_period", {}, f"i{n}")] for n in range(MAX_TOOL_CALLS)]
    replies.append([use(SUBMIT_PLAN, {"entries": []}, "end")])
    model = ScriptedModel(replies)

    run = await run_agent(month, model, system="s", prompt_version="v")

    last = model.seen[-1]
    assert [tool["name"] for tool in last["tools"]] == [SUBMIT_PLAN]
    assert run.stopped == "submitted"
    assert len(run.tool_calls) == MAX_TOOL_CALLS


async def test_a_reply_in_prose_gets_a_reminder_and_the_run_goes_on() -> None:
    month = orphan_month()
    model = ScriptedModel(
        [
            [{"type": "text", "text": "I think it is A-101."}],
            [use(SUBMIT_PLAN, {"entries": []})],
        ]
    )

    run = await run_agent(month, model, system="s", prompt_version="v")

    assert run.stopped == "submitted"
    assert run.nudges == 1
    assert model.seen[1]["messages"][-1] == {"role": "user", "content": NUDGE}


async def test_a_model_that_never_submits_ends_with_no_plan() -> None:
    month = orphan_month()
    prose = [{"type": "text", "text": "I think it is A-101."}]
    model = ScriptedModel([prose] * (MAX_NUDGES + 1))

    run = await run_agent(month, model, system="s", prompt_version="v")

    assert run.plan is None
    assert run.nudges == MAX_NUDGES
    assert run.stopped.startswith("no tool call")


async def test_the_prompt_is_a_versioned_file() -> None:
    text, digest = load_prompt("agent-v1")

    assert "submit_plan" in text
    assert len(digest) == 64


async def test_the_http_adapter_sends_tools_and_reads_tool_use() -> None:
    sent: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "content": [use("get_period", {}, "a")],
                "stop_reason": "tool_use",
                "usage": {"input_tokens": 1200, "output_tokens": 40},
            },
        )

    model = AnthropicAgentModel(
        "k", "claude-test", transport=httpx.MockTransport(handler)
    )
    turn = await model.respond(
        system="s",
        messages=[{"role": "user", "content": "go"}],
        tools=[{"name": "get_period"}],
        tool_choice={"type": "any"},
    )

    assert sent[0]["model"] == "claude-test"
    assert sent[0]["tool_choice"] == {"type": "any"}
    assert turn.content[0]["name"] == "get_period"
    assert (turn.input_tokens, turn.output_tokens) == (1200, 40)


async def test_the_http_adapter_reports_the_apis_reason() -> None:
    body = {
        "type": "error",
        "error": {"type": "invalid_request_error", "message": "bad tool"},
    }
    model = AnthropicAgentModel(
        "k",
        "claude-test",
        transport=httpx.MockTransport(lambda _: httpx.Response(400, json=body)),
        retries=0,
    )

    turn = await model.respond(
        system="s", messages=[], tools=[], tool_choice={"type": "any"}
    )

    assert turn.error == "HTTP 400 invalid_request_error: bad tool"


async def test_a_body_that_is_not_json_is_not_echoed() -> None:
    model = AnthropicAgentModel(
        "k",
        "claude-test",
        transport=httpx.MockTransport(
            lambda _: httpx.Response(401, text="secret echo")
        ),
        retries=0,
    )

    turn = await model.respond(
        system="s", messages=[], tools=[], tool_choice={"type": "any"}
    )

    assert turn.error == "HTTP 401"
