"""The rubric grader, exercised with a judge that needs no network."""

import json
from pathlib import Path
from typing import Any

import pytest

from evals.closing_assistant.loader import EvalCase, load_cases
from evals.closing_assistant.rubric import (
    CRITERIA,
    VERDICT_SCHEMA,
    judge_input,
    main,
    render,
    review_sheet,
    score,
)
from evals.closing_assistant.run import run, template_complete

DEV = load_cases("dev")


def verdict(**failed: str) -> dict[str, Any]:
    return {
        name: {"reasoning": failed.get(name, "Fine."), "passed": name not in failed}
        for name in CRITERIA
    }


def a_run() -> dict[str, Any]:
    return run(DEV, template_complete, model="template", prompt_version="v1")


def test_a_run_every_judge_verdict_passes_is_counted_whole() -> None:
    report = score(a_run(), lambda case, brief: verdict(), judge_model="fake")
    rubric = report["summary"]["rubric"]

    assert rubric["judged"] == rubric["all_criteria"] == len(DEV)
    assert set(rubric["by_criterion"].values()) == {len(DEV)}
    assert rubric["passed_code_and_rubric"] == report["summary"]["passed"]


def test_one_failed_criterion_fails_the_brief_and_keeps_the_reason() -> None:
    def judge(case: EvalCase, brief: dict[str, Any]) -> dict[str, Any]:
        if case.id == "dev-02-unassigned-sessions":
            return verdict(plain_language="Reads like a rule engine.")
        return verdict()

    report = score(a_run(), judge, judge_model="fake")
    rubric = report["summary"]["rubric"]

    assert rubric["by_criterion"]["plain_language"] == len(DEV) - 1
    assert rubric["all_criteria"] == len(DEV) - 1
    assert "dev-02-unassigned-sessions · plain_language: Reads like" in render(report)


def test_the_rubric_never_rescues_a_failed_code_check() -> None:
    report = a_run()
    assert report["summary"]["passed"] < len(DEV)

    score(report, lambda case, brief: verdict(), judge_model="fake")

    assert report["summary"]["rubric"]["all_criteria"] == len(DEV)
    assert report["summary"]["rubric"]["passed_code_and_rubric"] < len(DEV)


def test_a_brief_the_judge_could_not_read_is_not_counted_as_passing() -> None:
    report = score(a_run(), lambda case, brief: None, judge_model="fake")

    assert report["summary"]["rubric"]["judged"] == 0
    assert report["summary"]["rubric"]["all_criteria"] == 0


def test_the_judge_sees_what_the_author_saw_and_the_case_rubric() -> None:
    case = DEV[3]
    sent = json.loads(judge_input(case, {"headline": "x"}))

    assert sent["context"] == json.loads(json.dumps(case.assistant_context()))
    assert sent["case_rubric"] == case.expected["rubric"]
    assert "expected" not in sent and "must_not" not in json.dumps(sent)


def test_the_verdict_schema_asks_for_the_reason_before_the_verdict() -> None:
    for name in CRITERIA:
        assert VERDICT_SCHEMA["properties"][name]["required"] == ["reasoning", "passed"]


def test_the_review_sheet_shows_each_brief_beside_its_verdicts() -> None:
    report = score(a_run(), lambda case, brief: verdict(), judge_model="fake")
    sheet = review_sheet(report)

    assert sheet.count("## dev-") == len(DEV)
    assert "| plain_language | pass | Fine. | |" in sheet


def test_a_held_out_run_is_judged_once(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    report = score(
        run(
            load_cases("test")[:2],
            template_complete,
            model="template",
            prompt_version="v1",
        ),
        lambda case, brief: verdict(),
        judge_model="fake",
    )
    path = tmp_path / "test-run.json"
    path.write_text(json.dumps(report), "utf-8")

    assert main([str(path)]) == 2
    assert "already judged" in capsys.readouterr().err
