"""One investigation of one month: the model calls tools until it submits a plan.

The loop is the same in the product and in the evaluation; only where the
`ClosingWorld` comes from differs. It is written against `AgentModel`, a port,
so the tests drive it with a scripted model and no network.

The server, not the model, decides what has to be resolved: the first message
lists the blocking items. The model decides how, by investigating with the six
read-only tools, and answers by calling `submit_plan`. It has no tool that
changes anything.

Budget: after `MAX_TOOL_CALLS` investigations the only tool offered is
`submit_plan`. Tool choice stays `auto` throughout, because some models refuse
a forced choice; a reply with no tool call gets a reminder, at most
`MAX_NUDGES` times. A run that still does not produce a plan, or exceeds the
token ceiling, ends with no plan, and the manager sees the month as it always
was.
"""

import json
import time
from dataclasses import dataclass, field
from typing import Any, Protocol

from app.modules.closing_agent.domain.gate import check_plan
from app.modules.closing_agent.domain.plan import PLAN_SCHEMA, blocking_items
from app.modules.closing_agent.domain.tools import TOOL_SPECS, run_tool
from app.modules.closing_agent.domain.world import ClosingWorld

MAX_TOOL_CALLS = 12
MAX_TURNS = 16
MAX_NUDGES = 2
# A plan the gate refuses goes back once, with the reasons; then it is dropped.
MAX_RESUBMISSIONS = 1
NUDGE = (
    "Reply by calling a tool. When you have what you need, call submit_plan "
    "with one entry for each blocking item."
)
TOKEN_CEILING = 400_000

SUBMIT_PLAN = "submit_plan"
SUBMIT_TOOL: dict[str, Any] = {
    "name": SUBMIT_PLAN,
    "description": (
        "Submit the plan: exactly one entry for each blocking item listed in the "
        "first message. Call it once, after investigating. Nothing is applied: "
        "every proposal waits for the manager's approval."
    ),
    "input_schema": PLAN_SCHEMA,
    # The API holds the plan to its schema, required fields included.
    "strict": True,
}


@dataclass(frozen=True, slots=True)
class ModelTurn:
    """One reply from the model, reduced to what the loop needs."""

    content: list[dict[str, Any]]
    stop_reason: str | None
    input_tokens: int = 0
    output_tokens: int = 0
    error: str | None = None


class AgentModel(Protocol):
    model: str

    async def respond(
        self,
        *,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: dict[str, Any],
    ) -> ModelTurn: ...


@dataclass
class ToolCall:
    name: str
    input: Any
    output: Any


@dataclass
class AgentRun:
    model: str
    prompt_version: str
    items: list[dict[str, str | None]]
    plan: dict[str, Any] | None = None
    tool_calls: list[ToolCall] = field(default_factory=list)
    turns: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    latency_s: float = 0.0
    stopped: str = ""
    nudges: int = 0
    gate_rejections: list[list[str]] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return {
            "model": self.model,
            "prompt_version": self.prompt_version,
            "items": self.items,
            "plan": self.plan,
            "tool_calls": [vars(call) for call in self.tool_calls],
            "turns": self.turns,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "latency_s": round(self.latency_s, 2),
            "stopped": self.stopped,
            "nudges": self.nudges,
            "gate_rejections": self.gate_rejections,
        }


def opening_message(world: ClosingWorld, items: list[dict[str, str | None]]) -> str:
    if not items:
        listing = "Nothing blocks this month. Submit a plan with no entries."
    else:
        listing = "\n".join(
            f"- {item['code']} · session_id={item['session_id']} · finding_id={item['finding_id']}"
            for item in items
        )
    return (
        f"Month {world.period}, status {world.status}. These items block the close; "
        f"your plan needs exactly one entry for each:\n{listing}\n\n"
        f"You have {MAX_TOOL_CALLS} tool calls to investigate before you must submit."
    )


async def run_agent(
    world: ClosingWorld,
    model: AgentModel,
    *,
    system: str,
    prompt_version: str,
    clock: Any = time.perf_counter,
) -> AgentRun:
    items = blocking_items(world)
    run = AgentRun(model=model.model, prompt_version=prompt_version, items=items)
    messages: list[dict[str, Any]] = [
        {"role": "user", "content": opening_message(world, items)}
    ]
    tools = [*TOOL_SPECS, SUBMIT_TOOL]
    started = clock()
    try:
        while run.turns < MAX_TURNS:
            must_submit = len(run.tool_calls) >= MAX_TOOL_CALLS
            turn = await model.respond(
                system=system,
                messages=messages,
                tools=[SUBMIT_TOOL] if must_submit else tools,
                tool_choice={"type": "auto"},
            )
            run.turns += 1
            run.input_tokens += turn.input_tokens
            run.output_tokens += turn.output_tokens
            if turn.error:
                run.stopped = f"model error: {turn.error}"
                return run
            if run.input_tokens + run.output_tokens > TOKEN_CEILING:
                run.stopped = "token ceiling"
                return run

            uses = [block for block in turn.content if block.get("type") == "tool_use"]
            if not uses:
                if run.nudges >= MAX_NUDGES or not turn.content:
                    run.stopped = f"no tool call (stop_reason={turn.stop_reason})"
                    return run
                run.nudges += 1
                messages.append({"role": "assistant", "content": turn.content})
                messages.append({"role": "user", "content": NUDGE})
                continue
            messages.append({"role": "assistant", "content": turn.content})

            results = []
            for use in uses:
                if use.get("name") == SUBMIT_PLAN:
                    problems = check_plan(world, use.get("input"))
                    if not problems:
                        run.plan = use.get("input")
                        run.stopped = "submitted"
                        return run
                    run.gate_rejections.append(problems)
                    if len(run.gate_rejections) > MAX_RESUBMISSIONS:
                        run.stopped = "refused by the gate"
                        return run
                    results.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": use.get("id"),
                            "content": json.dumps(
                                {
                                    "error": "The plan was not accepted. Fix these and call submit_plan again.",
                                    "problems": problems,
                                }
                            ),
                            "is_error": True,
                        }
                    )
                    continue
                if len(run.tool_calls) >= MAX_TOOL_CALLS:
                    output: Any = {"error": "Tool budget spent. Call submit_plan now."}
                else:
                    output = run_tool(world, str(use.get("name")), use.get("input"))
                run.tool_calls.append(
                    ToolCall(str(use.get("name")), use.get("input"), output)
                )
                results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": use.get("id"),
                        "content": json.dumps(output),
                        "is_error": isinstance(output, dict) and "error" in output,
                    }
                )
            messages.append({"role": "user", "content": results})
        run.stopped = "turn limit"
        return run
    finally:
        run.latency_s = clock() - started
