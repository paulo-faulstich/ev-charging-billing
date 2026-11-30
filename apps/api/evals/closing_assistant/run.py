"""Run the closing assistant over a split and grade every brief.

    uv run --project apps/api python -m evals.closing_assistant.run \\
        --split dev --model claude-haiku-5-5

`--model template` runs the no-model baseline and needs no key. Any other model
calls the Anthropic Messages API and reads `ANTHROPIC_API_KEY`.

The test split is held out. It runs only with `--held-out`, once per released
prompt version, and its cases are not to be read while a prompt is being
changed: a number tuned on the test set stops measuring anything.
"""

import argparse
import json
import os
import statistics
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Any

from .api import JsonClient
from .baseline import MODEL_NAME as TEMPLATE
from .baseline import template_brief
from .graders import NEXT_STEPS, grade
from .loader import EvalCase, load_cases

HERE = Path(__file__).parent

BRIEF_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["can_close", "headline", "issues", "not_assessed"],
    "properties": {
        "can_close": {"type": "boolean"},
        "headline": {"type": "string"},
        "issues": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "finding_codes",
                    "session_ids",
                    "blocks_closing",
                    "explanation",
                    "next_step",
                    "next_step_detail",
                ],
                "properties": {
                    "finding_codes": {"type": "array", "items": {"type": "string"}},
                    "session_ids": {"type": "array", "items": {"type": "string"}},
                    "blocks_closing": {"type": "boolean"},
                    "explanation": {"type": "string"},
                    "next_step": {"type": "string", "enum": sorted(NEXT_STEPS)},
                    "next_step_detail": {"type": "string"},
                },
            },
        },
        "not_assessed": {"type": "array", "items": {"type": "string"}},
    },
}


@dataclass(frozen=True, slots=True)
class Completion:
    brief: dict[str, Any] | None
    latency_s: float
    input_tokens: int = 0
    output_tokens: int = 0
    error: str | None = None


Complete = Callable[[EvalCase], Completion]


def load_prompt(version: str) -> str:
    return (HERE / "prompts" / f"{version}.md").read_text("utf-8")


def load_prices() -> dict[str, dict[str, float]]:
    prices: dict[str, dict[str, float]] = json.loads(
        (HERE / "models.json").read_text("utf-8")
    )["models"]
    return prices


def cost_usd(model: str, input_tokens: int, output_tokens: int) -> float | None:
    """What one brief cost, or `None` when the model has no listed price."""
    price = load_prices().get(model)
    if price is None:
        return None
    return (
        input_tokens * price["input_per_mtok"]
        + output_tokens * price["output_per_mtok"]
    ) / 1_000_000


def template_complete(case: EvalCase) -> Completion:
    started = time.perf_counter()
    brief = template_brief(case)
    return Completion(brief=brief, latency_s=time.perf_counter() - started)


def anthropic_complete(model: str, prompt: str, api_key: str) -> Complete:
    client = JsonClient(api_key)

    def complete(case: EvalCase) -> Completion:
        reply = client.ask(
            model=model,
            system=prompt,
            user=json.dumps(case.assistant_context()),
            schema=BRIEF_SCHEMA,
        )
        if reply.data is not None:
            for issue in reply.data.get("issues", []):
                # The API may return an enum value in different capitalisation.
                if isinstance(issue.get("next_step"), str):
                    issue["next_step"] = issue["next_step"].lower()
        return Completion(
            brief=reply.data,
            latency_s=reply.latency_s,
            input_tokens=reply.input_tokens,
            output_tokens=reply.output_tokens,
            error=reply.error,
        )

    return complete


def _percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(fraction * (len(ordered) - 1)))]


def run(
    cases: list[EvalCase],
    complete: Complete,
    *,
    model: str,
    prompt_version: str,
    trials: int = 1,
) -> dict[str, Any]:
    """Ask for a brief `trials` times per case and grade each one.

    A model does not answer the same way twice. One sample per case cannot
    tell a better prompt from a lucky draw, so the number worth reporting is a
    rate over several samples, with the cases that fail only sometimes named.
    """
    results: list[dict[str, Any]] = []
    plan = [(case, trial) for case in cases for trial in range(1, trials + 1)]
    for index, (case, trial) in enumerate(plan, start=1):
        completion = complete(case)
        print(
            f"  [{index}/{len(plan)}] {case.id}"
            + (f" #{trial}" if trials > 1 else "")
            + f"  {completion.latency_s:.1f}s"
            + (f"  {completion.error}" if completion.error else ""),
            file=sys.stderr,
            flush=True,
        )
        if completion.error and completion.error.startswith(("HTTP 401", "HTTP 403")):
            raise SystemExit(
                "The API rejected the key. Nothing was saved. "
                "Check ANTHROPIC_API_KEY and run again."
            )
        if completion.brief is None:
            checks = [
                {"name": "response", "passed": False, "detail": completion.error or ""}
            ]
        else:
            checks = [
                {"name": item.name, "passed": item.passed, "detail": item.detail}
                for item in grade(case, completion.brief).checks
            ]
        results.append(
            {
                "case": case.id,
                "trial": trial,
                "passed": all(item["passed"] for item in checks),
                "failed_checks": [item for item in checks if not item["passed"]],
                "checks": {item["name"]: item["passed"] for item in checks},
                "latency_s": round(completion.latency_s, 3),
                "input_tokens": completion.input_tokens,
                "output_tokens": completion.output_tokens,
                "cost_usd": cost_usd(
                    model, completion.input_tokens, completion.output_tokens
                ),
                "brief": completion.brief,
            }
        )

    check_names = sorted({name for item in results for name in item["checks"]})
    latencies = [item["latency_s"] for item in results]
    costs = [item["cost_usd"] for item in results if item["cost_usd"] is not None]
    return {
        "split": cases[0].split if cases else None,
        "model": model,
        "prompt_version": prompt_version,
        "prompt_sha256": (
            None
            if model == TEMPLATE
            else sha256(load_prompt(prompt_version).encode("utf-8")).hexdigest()
        ),
        "algorithm_version": cases[0].opinion().algorithm_version if cases else None,
        "ran_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "summary": {
            "cases": len(results),
            "distinct_cases": len(cases),
            "trials": trials,
            "cases_passing_every_trial": sum(
                all(item["passed"] for item in results if item["case"] == case.id)
                for case in cases
            ),
            "passed": sum(item["passed"] for item in results),
            "pass_rate": (
                round(sum(item["passed"] for item in results) / len(results), 4)
                if results
                else None
            ),
            "by_check": {
                name: sum(item["checks"].get(name, False) for item in results)
                for name in check_names
            },
            "cost_per_brief_usd": (
                round(statistics.fmean(costs), 6)
                if costs and model != TEMPLATE
                else None
            ),
            "latency_p50_s": round(_percentile(latencies, 0.5), 3)
            if latencies
            else None,
            "latency_p95_s": round(_percentile(latencies, 0.95), 3)
            if latencies
            else None,
        },
        "results": results,
    }


def regrade(report: dict[str, Any]) -> dict[str, Any]:
    """Grade saved briefs again with the current graders, without new calls.

    A grader fix must not cost another paid run, and must not be an excuse to
    sample the model again until it passes. The briefs, tokens and latencies
    are the ones recorded; only the verdicts are recomputed.
    """
    saved: dict[str, list[dict[str, Any]]] = {}
    for item in report["results"]:
        saved.setdefault(item["case"], []).append(item)
    trials = max((len(items) for items in saved.values()), default=1)
    queue = {case_id: iter(items) for case_id, items in saved.items()}

    def replay(case: EvalCase) -> Completion:
        item = next(queue[case.id])
        return Completion(
            brief=item["brief"],
            latency_s=item["latency_s"],
            input_tokens=item["input_tokens"],
            output_tokens=item["output_tokens"],
            error=None if item["brief"] is not None else "no brief was saved",
        )

    cases = [case for case in load_cases(report["split"]) if case.id in saved]
    fresh = run(
        cases,
        replay,
        model=report["model"],
        prompt_version=report["prompt_version"],
        trials=trials,
    )
    for old, new in zip(report["results"], fresh["results"], strict=True):
        if "rubric" in old:
            new["rubric"] = old["rubric"]
    if "rubric" in report["summary"]:
        fresh["summary"]["rubric"] = report["summary"]["rubric"]
    fresh["prompt_sha256"] = report["prompt_sha256"]
    fresh["regraded_at"] = fresh["ran_at"]
    fresh["ran_at"] = report["ran_at"]
    return fresh


def render(report: dict[str, Any]) -> str:
    summary = report["summary"]
    lines = [
        (
            f"{report['model']} · prompt {report['prompt_version']} · "
            f"{report['split']} · {summary['passed']}/{summary['cases']} briefs pass"
            + (
                f" · {summary['cases_passing_every_trial']}/"
                f"{summary['distinct_cases']} cases pass every one of "
                f"{summary['trials']} trials"
                if summary.get("trials", 1) > 1
                else ""
            )
        ),
        "",
    ]
    lines.extend(
        f"  {name:<18}{passed}/{summary['cases']}"
        for name, passed in summary["by_check"].items()
    )
    if summary["cost_per_brief_usd"] is not None:
        lines.append(f"\n  cost per brief    ${summary['cost_per_brief_usd']:.5f}")
    lines.append(
        f"  latency p50/p95   {summary['latency_p50_s']}s / {summary['latency_p95_s']}s"
    )
    failures = [item for item in report["results"] if not item["passed"]]
    if failures:
        lines.append("\nFailures:")
        for item in failures:
            for check in item["failed_checks"]:
                trial = f" #{item['trial']}" if summary.get("trials", 1) > 1 else ""
                lines.append(
                    f"  {item['case']}{trial}: {check['name']}: {check['detail']}"
                )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--split", choices=["dev", "test"], default="dev")
    parser.add_argument("--model", default=TEMPLATE)
    parser.add_argument("--prompt", default="v3")
    parser.add_argument(
        "--held-out",
        action="store_true",
        help="required to run the test split; once per released prompt version",
    )
    parser.add_argument(
        "--trials", type=int, default=1, help="briefs to request per case"
    )
    parser.add_argument("--no-save", action="store_true")
    parser.add_argument(
        "--regrade",
        metavar="FILE",
        help="grade a saved run again with the current graders; no API calls",
    )
    args = parser.parse_args(argv)

    if args.regrade:
        path = Path(args.regrade)
        report = regrade(json.loads(path.read_text("utf-8")))
        print(render(report))
        if not args.no_save:
            path.write_text(json.dumps(report, indent=2) + "\n", "utf-8")
        return 0

    if args.split == "test" and not args.held_out:
        print(
            "The test split is held out. Pass --held-out to run it, once per "
            "released prompt version.",
            file=sys.stderr,
        )
        return 2

    if args.model == TEMPLATE:
        complete: Complete = template_complete
    else:
        api_key = os.environ.get("ANTHROPIC_API_KEY")
        if not api_key:
            print("ANTHROPIC_API_KEY is not set.", file=sys.stderr)
            return 2
        complete = anthropic_complete(args.model, load_prompt(args.prompt), api_key)

    name = (
        f"{args.split}-{TEMPLATE}.json"
        if args.model == TEMPLATE
        else f"{args.split}-{args.prompt}-{args.model}.json"
    )
    path = HERE / "results" / name
    if args.split == "test" and path.exists() and not args.no_save:
        print(
            f"{name} already exists. The held-out split runs once per prompt "
            "version and model; a second draw would be picking the better sample.",
            file=sys.stderr,
        )
        return 2

    report = run(
        load_cases(args.split),
        complete,
        model=args.model,
        prompt_version=args.prompt,
        trials=args.trials,
    )
    print(render(report))
    if not args.no_save:
        path.write_text(json.dumps(report, indent=2) + "\n", "utf-8")
        print(f"\nSaved to {path.relative_to(HERE.parents[1])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
