"""Run a split against a planner and record every plan and every verdict.

    uv run python -m evals.closing_agent.run --split dev --baseline rules
    uv run python -m evals.closing_agent.run --split dev --baseline nothing

The test split runs only with `--held-out`, once per released prompt version.
A model planner is added with the agent's prompt; the baselines need no key.
"""

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path

from .baselines import BASELINES
from .grader import Summary, grade
from .loader import load_cases

RESULTS = Path(__file__).parent / "results"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--split", choices=["dev", "test"], default="dev")
    parser.add_argument("--baseline", choices=sorted(BASELINES), required=True)
    parser.add_argument("--held-out", action="store_true")
    args = parser.parse_args()
    if args.split == "test" and not args.held_out:
        parser.error("the test split runs only with --held-out")

    planner = BASELINES[args.baseline]
    summary = Summary()
    runs = []
    for case in load_cases(args.split):
        plan = planner(case.world)
        result = grade(case, plan)
        summary.add(result)
        runs.append({"plan": plan, **result.to_json()})

    RESULTS.mkdir(exist_ok=True)
    target = RESULTS / f"{args.split}-baseline-{args.baseline}.json"
    target.write_text(
        json.dumps(
            {
                "split": args.split,
                "planner": f"baseline:{args.baseline}",
                "run_at": datetime.now(UTC).isoformat(),
                "summary": vars(summary),
                "cases": runs,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print(f"{args.split} · baseline:{args.baseline}")
    print(f"  cases passed       {summary.passed}/{summary.cases}")
    print(
        f"  right proposals    {summary.right_proposals}/{summary.items} (resolved {summary.resolved})"
    )
    print(f"  wrongful actions   {summary.wrongful}")
    print(f"  right hand-backs   {summary.right_hand_backs}")
    print(f"  needless hand-backs {summary.needless_hand_backs}")
    print(f"  new findings       {summary.new_findings}")
    print(
        f"  written to {target.relative_to(Path.cwd()) if target.is_relative_to(Path.cwd()) else target}"
    )


if __name__ == "__main__":
    main()
