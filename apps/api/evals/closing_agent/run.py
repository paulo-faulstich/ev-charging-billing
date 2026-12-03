"""Run a split against a planner and record every plan and every verdict.

    uv run python -m evals.closing_agent.run --split dev --baseline rules
    export ANTHROPIC_API_KEY=...        # in your own shell, never in a file
    uv run python -m evals.closing_agent.run --split dev --model claude-haiku-5-5
    uv run python -m evals.closing_agent.run --split dev --model claude-sonnet-5-5 --trials 3

The test split runs only with `--held-out`, once per released prompt version.
A grader change is applied to saved runs with `--regrade FILE`, never by
sampling the model again.
Every model run records the prompt version and its hash, each case's full
transcript of tool calls, tokens, cost and latency.
"""

import argparse
import asyncio
import json
import os
import statistics
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.modules.closing_agent.application.run_agent import run_agent
from app.modules.closing_agent.domain.plan import PROMPT_VERSION
from app.modules.closing_agent.infrastructure.anthropic_agent_model import (
    AnthropicAgentModel,
)
from app.modules.closing_agent.infrastructure.prompt import load_prompt

from .baselines import BASELINES
from .grader import Summary, grade
from .loader import load_cases

RESULTS = Path(__file__).parent / "results"
PRICES = Path(__file__).parents[1] / "closing_assistant" / "models.json"


def _cost(model: str, input_tokens: int, output_tokens: int) -> float | None:
    prices = json.loads(PRICES.read_text("utf-8"))["models"].get(model)
    if prices is None:
        return None
    return (
        input_tokens * prices["input_per_mtok"]
        + output_tokens * prices["output_per_mtok"]
    ) / 1_000_000


def _percentile(values: list[float], share: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(round(share * (len(ordered) - 1))))]


def regrade(path: Path) -> None:
    """Grade saved plans again with the current grader. No model is called."""
    target = path if path.is_absolute() or path.exists() else RESULTS / path
    saved = json.loads(target.read_text("utf-8"))
    cases = {case.id: case for case in load_cases(saved["split"])}
    summary = Summary()
    for record in saved["cases"]:
        plan = record["run"]["plan"] if "run" in record else record.get("plan")
        result = grade(cases[record["case"]], plan)
        summary.add(result)
        record.update(result.to_json())
    saved["summary"] = vars(summary)
    saved["regraded_at"] = datetime.now(UTC).isoformat()
    target.write_text(json.dumps(saved, indent=2) + "\n", encoding="utf-8")
    print(
        f"{target.name}: {summary.passed}/{summary.cases} passed, "
        f"{summary.wrongful} wrongful, {summary.plan_problems} plan problems, "
        f"{summary.explanations_with_ids} explanations with ids, "
        f"{summary.explanations_with_codes} with rule codes"
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--split", choices=["dev", "test"], default="dev")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--baseline", choices=sorted(BASELINES))
    group.add_argument("--model")
    group.add_argument("--regrade", type=Path, help="re-grade a saved results file")
    parser.add_argument("--trials", type=int, default=1)
    parser.add_argument("--prompt", default=PROMPT_VERSION)
    parser.add_argument("--case", help="run one case only, by id")
    parser.add_argument("--held-out", action="store_true")
    args = parser.parse_args()
    if args.regrade:
        regrade(args.regrade)
        return
    if args.split == "test" and not args.held_out:
        parser.error("the test split runs only with --held-out")

    cases = [
        case for case in load_cases(args.split) if not args.case or case.id == args.case
    ]
    summary = Summary()
    records: list[dict[str, Any]] = []
    meta: dict[str, Any]

    if args.baseline:
        planner_name = f"baseline:{args.baseline}"
        meta = {"planner": planner_name}
        for case in cases:
            plan = BASELINES[args.baseline](case.world)
            result = grade(case, plan)
            summary.add(result)
            records.append({"plan": plan, **result.to_json()})
    else:
        key = os.environ.get("ANTHROPIC_API_KEY")
        if not key:
            sys.exit("Set ANTHROPIC_API_KEY in your shell first.")
        system, digest = load_prompt(args.prompt)
        model = AnthropicAgentModel(key, args.model)
        planner_name = f"{args.prompt}-{args.model}"
        meta = {
            "planner": planner_name,
            "model": args.model,
            "prompt_version": args.prompt,
            "prompt_sha256": digest,
            "trials": args.trials,
        }
        costs: list[float] = []
        latencies: list[float] = []
        calls: list[int] = []
        no_plan = 0
        sent_back = 0
        dropped = 0
        for trial in range(1, args.trials + 1):
            for case in cases:
                run = asyncio.run(
                    run_agent(
                        case.world, model, system=system, prompt_version=args.prompt
                    )
                )
                if run.stopped.startswith(
                    ("model error: HTTP 401", "model error: HTTP 403")
                ):
                    sys.exit(f"The API refused the key ({run.stopped}).")
                if run.stopped.startswith("model error: HTTP 4"):
                    sys.exit(f"The API rejected the request: {run.stopped}")
                result = grade(case, run.plan)
                summary.add(result)
                cost = _cost(args.model, run.input_tokens, run.output_tokens)
                if cost is not None:
                    costs.append(cost)
                latencies.append(run.latency_s)
                calls.append(len(run.tool_calls))
                no_plan += run.plan is None
                sent_back += bool(run.gate_rejections)
                dropped += run.stopped == "refused by the gate"
                records.append(
                    {
                        "trial": trial,
                        "run": run.to_json(),
                        "cost_usd": cost,
                        **result.to_json(),
                    }
                )
                mark = "pass" if result.passed else "FAIL"
                print(
                    f"  {trial}/{case.id} {mark}  {run.stopped}  calls={len(run.tool_calls)}  {run.latency_s:.1f}s",
                    flush=True,
                )
        meta.update(
            {
                "runs_without_plan": no_plan,
                "plans_sent_back_by_gate": sent_back,
                "plans_dropped_by_gate": dropped,
                "cost_usd_total": round(sum(costs), 4) if costs else None,
                "cost_usd_per_run": round(statistics.mean(costs), 4) if costs else None,
                "latency_s_p50": round(_percentile(latencies, 0.5), 1)
                if latencies
                else None,
                "latency_s_p95": round(_percentile(latencies, 0.95), 1)
                if latencies
                else None,
                "tool_calls_mean": round(statistics.mean(calls), 1) if calls else None,
            }
        )

    RESULTS.mkdir(exist_ok=True)
    suffix = f"-{args.case}" if args.case else ""
    target = RESULTS / f"{args.split}-{planner_name.replace(':', '-')}{suffix}.json"
    target.write_text(
        json.dumps(
            {
                "split": args.split,
                "run_at": datetime.now(UTC).isoformat(),
                **meta,
                "summary": vars(summary),
                "cases": records,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print(f"{args.split} · {planner_name}")
    print(f"  cases passed        {summary.passed}/{summary.cases}")
    print(
        f"  right proposals     {summary.right_proposals}/{summary.items} (resolved {summary.resolved})"
    )
    print(f"  wrongful actions    {summary.wrongful}")
    print(f"  right hand-backs    {summary.right_hand_backs}")
    print(f"  needless hand-backs {summary.needless_hand_backs}")
    print(f"  missing             {summary.missing}")
    print(f"  new findings        {summary.new_findings}")
    for key in (
        "runs_without_plan",
        "plans_sent_back_by_gate",
        "plans_dropped_by_gate",
        "cost_usd_per_run",
        "latency_s_p50",
        "latency_s_p95",
        "tool_calls_mean",
    ):
        if key in meta:
            print(f"  {key:<19} {meta[key]}")
    print(f"  written to {target.name}")


if __name__ == "__main__":
    main()
