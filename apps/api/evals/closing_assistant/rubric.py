"""Score saved briefs on what code cannot check, with a model as the reader.

    uv run python -m evals.closing_assistant.rubric \\
        evals/closing_assistant/results/dev-v2-claude-haiku-5-5.json

The code checks in `graders.py` establish that a brief is faithful. They cannot
tell a brief a manager can use from the rule engine's own sentences pasted
together, which is why the no-model template passes most of them. This grader
reads each brief against five criteria and writes the verdicts, with reasons,
back into the run file.

The judge is a model and can be wrong. Two things keep it honest: the template
baseline is judged too and must score clearly lower, and `--review` prints a
sheet for a person to mark agreement on a sample.
"""

import argparse
import json
import os
import sys
from collections.abc import Callable
from hashlib import sha256
from pathlib import Path
from typing import Any

from .api import JsonClient
from .loader import EvalCase, load_cases

HERE = Path(__file__).parent
JUDGE_PROMPT = "judge-v1"
DEFAULT_JUDGE = "claude-opus-5-5"
CRITERIA = (
    "plain_language",
    "proportion",
    "synthesis",
    "actionable",
    "case_specific",
)

VERDICT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": list(CRITERIA),
    "properties": {
        name: {
            "type": "object",
            "additionalProperties": False,
            "required": ["reasoning", "passed"],
            "properties": {
                "reasoning": {"type": "string"},
                "passed": {"type": "boolean"},
            },
        }
        for name in CRITERIA
    },
}

Judge = Callable[[EvalCase, dict[str, Any]], dict[str, Any] | None]


def judge_input(case: EvalCase, brief: dict[str, Any]) -> str:
    return json.dumps(
        {
            "context": case.assistant_context(),
            "brief": brief,
            "what_this_case_probes": case.probes,
            "case_rubric": case.expected["rubric"],
        }
    )


def anthropic_judge(model: str, api_key: str) -> Judge:
    client = JsonClient(api_key, max_tokens=2000)
    prompt = (HERE / "prompts" / f"{JUDGE_PROMPT}.md").read_text("utf-8")

    def judge(case: EvalCase, brief: dict[str, Any]) -> dict[str, Any] | None:
        reply = client.ask(
            model=model,
            system=prompt,
            user=judge_input(case, brief),
            schema=VERDICT_SCHEMA,
        )
        if reply.key_rejected:
            raise SystemExit(
                "The API rejected the key. Nothing was saved. "
                "Check ANTHROPIC_API_KEY and run again."
            )
        return reply.data

    return judge


def score(report: dict[str, Any], judge: Judge, *, judge_model: str) -> dict[str, Any]:
    """Add a rubric verdict to every case of a saved run, and a summary."""
    cases = {case.id: case for case in load_cases(report["split"])}
    judged = 0
    for index, item in enumerate(report["results"], start=1):
        verdict = (
            judge(cases[item["case"]], item["brief"])
            if item["brief"] is not None
            else None
        )
        item["rubric"] = verdict
        judged += verdict is not None
        print(
            f"  [{index}/{len(report['results'])}] {item['case']}"
            + (f" #{item['trial']}" if item.get("trial", 1) > 1 else "")
            + "  "
            + (
                "".join("✓" if verdict[name]["passed"] else "✗" for name in CRITERIA)
                if verdict
                else "not judged"
            ),
            file=sys.stderr,
            flush=True,
        )

    verdicts = [item["rubric"] for item in report["results"] if item["rubric"]]
    report["summary"]["rubric"] = {
        "judge_model": judge_model,
        "judge_prompt": JUDGE_PROMPT,
        "judge_prompt_sha256": sha256(
            (HERE / "prompts" / f"{JUDGE_PROMPT}.md").read_bytes()
        ).hexdigest(),
        "judged": judged,
        "by_criterion": {
            name: sum(verdict[name]["passed"] for verdict in verdicts)
            for name in CRITERIA
        },
        "all_criteria": sum(
            all(verdict[name]["passed"] for name in CRITERIA) for verdict in verdicts
        ),
        "passed_code_and_rubric": sum(
            bool(item["passed"])
            and bool(item["rubric"])
            and all(item["rubric"][name]["passed"] for name in CRITERIA)
            for item in report["results"]
        ),
    }
    return report


def render(report: dict[str, Any]) -> str:
    rubric = report["summary"]["rubric"]
    total = report["summary"]["cases"]
    lines = [
        (
            f"{report['model']} · prompt {report['prompt_version']} · "
            f"{report['split']} · judged by {rubric['judge_model']}"
        ),
        "",
    ]
    lines.extend(
        f"  {name:<18}{passed}/{rubric['judged']}"
        for name, passed in rubric["by_criterion"].items()
    )
    lines.append(f"\n  all five criteria        {rubric['all_criteria']}/{total}")
    lines.append(f"  code checks              {report['summary']['passed']}/{total}")
    lines.append(
        f"  code checks and rubric   {rubric['passed_code_and_rubric']}/{total}"
    )
    failed = [
        (
            item["case"] + (f" #{item['trial']}" if item.get("trial", 1) > 1 else ""),
            name,
            item["rubric"][name]["reasoning"],
        )
        for item in report["results"]
        if item["rubric"]
        for name in CRITERIA
        if not item["rubric"][name]["passed"]
    ]
    if failed:
        lines.append("\nWhere the judge said no:")
        lines.extend(f"  {case} · {name}: {why}" for case, name, why in failed)
    return "\n".join(lines)


def review_sheet(report: dict[str, Any]) -> str:
    """Every brief beside the judge's verdicts, for a person to agree or not."""
    lines = [
        (
            f"# Judge review: {report['model']}, prompt {report['prompt_version']}, "
            f"{report['split']}"
        ),
        "",
        (
            "For each verdict, mark whether you agree. The share of verdicts you agree "
            "with is the judge's agreement rate."
        ),
    ]
    for item in report["results"]:
        if not item.get("rubric"):
            continue
        brief = item["brief"]
        trial = f" (trial {item['trial']})" if item.get("trial", 1) > 1 else ""
        lines += ["", f"## {item['case']}{trial}", "", f"**{brief['headline']}**", ""]
        for issue in brief["issues"]:
            flag = "blocks" if issue["blocks_closing"] else "does not block"
            lines += [
                (
                    f"- ({flag}; {issue['next_step']}) {issue['explanation']} "
                    f"*{issue['next_step_detail']}*"
                )
            ]
        lines += [f"- Not assessed: {text}" for text in brief["not_assessed"]]
        lines += ["", "| Criterion | Judge | Why | Agree? |", "|---|---|---|---|"]
        for name in CRITERIA:
            verdict = item["rubric"][name]
            why = verdict["reasoning"].replace("|", "/").replace("\n", " ")
            mark = "pass" if verdict["passed"] else "FAIL"
            lines.append(f"| {name} | {mark} | {why} | |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("file", help="a saved run from evals.closing_assistant.run")
    parser.add_argument("--judge-model", default=DEFAULT_JUDGE)
    parser.add_argument(
        "--review",
        action="store_true",
        help="print the review sheet for an already judged run; no API calls",
    )
    args = parser.parse_args(argv)

    path = Path(args.file)
    report = json.loads(path.read_text("utf-8"))

    if args.review:
        if "rubric" not in report["summary"]:
            print("This run has not been judged yet.", file=sys.stderr)
            return 2
        print(review_sheet(report))
        return 0

    if report["split"] == "test" and report["summary"].get("rubric"):
        print(
            "This held-out run was already judged. Judging it again until the "
            "number improves would defeat the test set.",
            file=sys.stderr,
        )
        return 2

    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        print("ANTHROPIC_API_KEY is not set.", file=sys.stderr)
        return 2

    score(
        report,
        anthropic_judge(args.judge_model, api_key),
        judge_model=args.judge_model,
    )
    path.write_text(json.dumps(report, indent=2) + "\n", "utf-8")
    print(render(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
