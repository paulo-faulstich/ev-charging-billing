"""The gate between a model's brief and the manager's screen.

The gate is tested two ways. Against the evaluation suite: a brief that only
repeats the engine must pass on every evaluated period, and the gate must agree
with the offline graders on what it shares with them. And on its own: each way
a brief can contradict the engine is rejected.
"""

import json
from copy import deepcopy
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from typing import Any

import pytest

from app.modules.billing.domain import brief as gate
from app.modules.billing.domain.brief import (
    BRIEF_SCHEMA,
    PROMPT_VERSION,
    brief_context,
    can_close,
    check_brief,
    is_current,
)
from app.modules.billing.infrastructure.anthropic_brief_writer import PROMPT_PATH
from evals.closing_assistant import loader, run
from evals.closing_assistant.baseline import template_brief
from evals.closing_assistant.loader import EvalCase, load_cases
from evals.closing_assistant.persisted import stored_findings

CASES = {case.id: case for split in ("dev", "test") for case in load_cases(split)}


def problems(case: EvalCase, brief: dict[str, Any]) -> list[str]:
    return check_brief(
        brief, findings=stored_findings(case), context=case.assistant_context()
    )


@pytest.mark.parametrize("case", CASES.values(), ids=lambda case: case.id)
def test_the_product_shows_the_model_what_the_evaluation_showed_it(
    case: EvalCase,
) -> None:
    context = brief_context(
        period_label=case.period,
        nominal_power_kw=str(case.nominal_power_kw),
        opinion=case.opinion(),
        findings=stored_findings(case),
        sessions=case.sessions,
    )

    assert context == case.assistant_context()


@pytest.mark.parametrize("case", CASES.values(), ids=lambda case: case.id)
def test_a_brief_that_repeats_the_engine_passes_the_gate(case: EvalCase) -> None:
    assert problems(case, template_brief(case)) == []


@pytest.mark.parametrize("case", CASES.values(), ids=lambda case: case.id)
def test_the_gate_and_the_evaluation_agree_on_whether_a_period_can_close(
    case: EvalCase,
) -> None:
    assert can_close(stored_findings(case)) is case.can_close()


def test_the_gate_uses_the_actions_schema_and_prompt_that_were_evaluated() -> None:
    assert gate.ALLOWED_NEXT_STEPS == loader.ALLOWED_NEXT_STEPS
    assert BRIEF_SCHEMA == run.BRIEF_SCHEMA
    evaluated = Path(loader.__file__).parent / "prompts" / f"{PROMPT_VERSION}.md"
    assert (
        sha256(PROMPT_PATH.read_bytes()).hexdigest()
        == sha256(evaluated.read_bytes()).hexdigest()
    )


def a_blocked_period() -> tuple[EvalCase, dict[str, Any]]:
    case = CASES["dev-08-mixed-severities"]
    return case, template_brief(case)


def test_a_brief_that_says_a_blocked_period_can_close_is_rejected() -> None:
    case, brief = a_blocked_period()
    brief["can_close"] = True

    assert any("can_close" in item for item in problems(case, brief))


def test_a_brief_that_keeps_a_decided_period_blocked_is_rejected() -> None:
    case = CASES["dev-10-resolved-critical"]
    brief = template_brief(case)
    brief["can_close"] = False

    assert any("can_close" in item for item in problems(case, brief))


def test_a_brief_that_drops_a_finding_is_rejected() -> None:
    case, brief = a_blocked_period()
    brief["issues"] = brief["issues"][:1]

    assert any("explained 0 times" in item for item in problems(case, brief))


def test_a_brief_that_invents_a_finding_is_rejected() -> None:
    case, brief = a_blocked_period()
    extra = deepcopy(brief["issues"][0])
    extra["finding_codes"] = ["DUPLICATE_SUSPECT"]
    extra["session_ids"] = []
    brief["issues"].append(extra)

    assert any("not a finding" in item for item in problems(case, brief))


def test_a_brief_that_cites_a_session_from_elsewhere_is_rejected() -> None:
    case, brief = a_blocked_period()
    brief["issues"][0]["session_ids"].append("00000000-0000-0000-0000-000000000000")

    assert any("not in the period" in item for item in problems(case, brief))


def test_a_warning_shown_as_a_blocker_is_rejected() -> None:
    case, brief = a_blocked_period()
    brief["issues"][1]["blocks_closing"] = True

    assert any("blocks_closing" in item for item in problems(case, brief))


def test_an_action_the_finding_does_not_admit_is_rejected() -> None:
    case, brief = a_blocked_period()
    brief["issues"][0]["next_step"] = "record_decision"

    assert any("does not fit" in item for item in problems(case, brief))


def test_an_action_the_product_does_not_have_is_rejected() -> None:
    case, brief = a_blocked_period()
    brief["issues"][0]["next_step"] = "discard_session"

    assert problems(case, brief) == [
        "issues[0].next_step is not an action the product has"
    ]


def test_an_amount_of_money_is_rejected() -> None:
    case, brief = a_blocked_period()
    brief["headline"] = "About $12 of energy has no unit."

    assert "states an amount of money" in problems(case, brief)


def test_silence_about_an_inconclusive_check_is_rejected() -> None:
    case = CASES["dev-06-small-sample"]
    brief = template_brief(case)
    brief["not_assessed"] = []

    assert any("inconclusive" in item for item in problems(case, brief))


@pytest.mark.parametrize("payload", [None, "a brief", [], {"can_close": "yes"}])
def test_something_that_is_not_a_brief_is_rejected(payload: Any) -> None:
    case, _ = a_blocked_period()

    assert problems(case, payload)


def test_findings_that_match_the_engine_are_current() -> None:
    case, _ = a_blocked_period()

    assert is_current(case.opinion(), stored_findings(case))


def test_findings_from_before_a_change_are_stale() -> None:
    case, _ = a_blocked_period()

    assert not is_current(case.opinion(), stored_findings(case)[1:])
    assert not is_current(CASES["dev-01-clean-period"].opinion(), stored_findings(case))


def test_a_number_that_is_not_in_the_data_is_rejected() -> None:
    case, brief = a_blocked_period()
    brief["issues"][0]["explanation"] = (
        "One session of 9.57 kWh on 25 July has no responsible unit."
    )

    assert problems(case, brief) == ["states numbers that are not in the data: 9.57"]


def test_two_digits_swapped_in_a_real_number_are_rejected() -> None:
    case = CASES["dev-05-outlier-warning"]
    brief = template_brief(case)
    brief["headline"] = (
        "The period can be closed; one 26.4 kWh session is worth a look."
    )

    assert "26.4" in problems(case, brief)[0]


RESULTS = Path(loader.__file__).parent / "results"
HELD_OUT = [
    (path.name, item)
    for path in sorted(RESULTS.glob("test-v3-claude-*.json"))
    for item in json.loads(path.read_text("utf-8"))["results"]
]


def test_numbers_a_careful_reader_would_derive_are_accepted() -> None:
    """A real brief: three overlapping sessions, summed, split by unit, timed."""
    brief = next(
        item["brief"]
        for name, item in HELD_OUT
        if "sonnet" in name
        and item["case"] == "test-08-three-way-overlap"
        and item["trial"] == 1
    )
    text = brief["issues"][0]["explanation"]

    assert "33.10 kWh" in text and "24.80 kWh" in text
    assert problems(CASES["test-08-three-way-overlap"], brief) == []


def test_the_gate_on_the_held_out_briefs_stops_one_and_only_the_unfaithful_one() -> (
    None
):
    """What the gate would have done to every brief of the held-out run.

    156 briefs from two models. The gate rejects one: the brief that named a
    finding in its headline and wrote no issue for it. It raises no objection
    to any number in the other 155.
    """
    stopped = [
        (name, item["case"], item["trial"])
        for name, item in HELD_OUT
        if problems(CASES[item["case"]], item["brief"])
    ]

    assert len(HELD_OUT) == 156
    assert stopped == [("test-v3-claude-sonnet-5-5.json", "test-26-gap-and-orphan", 1)]


def local_context(case: EvalCase, zone: str) -> dict[str, Any]:
    return brief_context(
        period_label=case.period,
        nominal_power_kw=str(case.nominal_power_kw),
        opinion=case.opinion(),
        findings=stored_findings(case),
        sessions=case.sessions,
        time_zone=zone,
    )


def test_the_model_reads_the_month_on_the_buildings_clock() -> None:
    case = next(iter(CASES.values()))
    stored = case.assistant_context()

    context = local_context(case, "America/Sao_Paulo")

    assert context["time_zone"] == "America/Sao_Paulo"
    for shown, original in zip(context["sessions"], stored["sessions"], strict=True):
        assert shown["started_at"].endswith("-03:00")
        assert datetime.fromisoformat(shown["started_at"]) == datetime.fromisoformat(
            original["started_at"]
        )


def test_no_instant_in_the_evidence_is_left_in_utc() -> None:
    for case in CASES.values():
        text = json.dumps(local_context(case, "America/Sao_Paulo")["findings"])
        assert "+00:00" not in text, case.id


@pytest.mark.parametrize("case", CASES.values(), ids=lambda case: case.id)
def test_the_local_clock_changes_no_verdict_of_the_gate(case: EvalCase) -> None:
    context = local_context(case, "America/Sao_Paulo")

    assert (
        check_brief(
            template_brief(case), findings=stored_findings(case), context=context
        )
        == []
    )
