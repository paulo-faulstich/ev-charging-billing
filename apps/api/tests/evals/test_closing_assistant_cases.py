"""The evaluation cases must agree with the engine they are graded against.

A case whose expected findings no longer match `analyze_period` would grade the
assistant against a rule that does not exist. These tests fail first.
"""

import json
import re

import pytest

from evals.closing_assistant.loader import (
    ALLOWED_NEXT_STEPS,
    EvalCase,
    load_cases,
)

DEV_CASES = load_cases("dev")
TEST_CASES = load_cases("test")
ALL_CASES = [*DEV_CASES, *TEST_CASES]


@pytest.mark.parametrize("case", ALL_CASES, ids=lambda case: case.id)
def test_the_engine_concludes_what_the_case_expects(case: EvalCase) -> None:
    opinion = case.opinion()

    assert sorted(item.code for item in opinion.findings) == case.expected["codes"]
    assert opinion.conclusion.value == case.expected["conclusion"]
    assert case.can_close() is case.expected["can_close"]


@pytest.mark.parametrize("case", ALL_CASES, ids=lambda case: case.id)
def test_the_assertions_on_the_brief_are_well_formed(case: EvalCase) -> None:
    for pattern in case.expected.get("must_not", []):
        re.compile(pattern, re.IGNORECASE)
    for code, step in case.expected.get("next_step", {}).items():
        assert code in case.expected["codes"]
        assert step in ALLOWED_NEXT_STEPS[code]
    first = case.expected.get("first_finding")
    assert first is None or first in case.expected["codes"]
    assert case.expected["rubric"]


@pytest.mark.parametrize("case", ALL_CASES, ids=lambda case: case.id)
def test_what_the_brief_must_cite_is_in_what_the_assistant_reads(
    case: EvalCase,
) -> None:
    context = json.dumps(case.assistant_context())

    for value in case.expected.get("must_cite", []):
        assert value in context


@pytest.mark.parametrize("case", ALL_CASES, ids=lambda case: case.id)
def test_the_assistant_is_never_shown_money(case: EvalCase) -> None:
    context = json.dumps(case.assistant_context())

    assert "$" not in context
    assert "cents" not in context


def test_case_ids_are_unique() -> None:
    ids = [case.id for case in ALL_CASES]

    assert len(ids) == len(set(ids))
    assert (len(DEV_CASES), len(TEST_CASES)) == (10, 26)


@pytest.mark.parametrize("cases", [DEV_CASES, TEST_CASES], ids=["dev", "test"])
def test_every_rule_of_the_engine_appears_in_each_split(
    cases: list[EvalCase],
) -> None:
    covered = {code for case in cases for code in case.expected["codes"]}

    assert covered == set(ALLOWED_NEXT_STEPS)


def test_no_scenario_is_shared_between_the_splits() -> None:
    def fingerprint(case: EvalCase) -> str:
        return case.opinion().dataset_checksum

    assert not {fingerprint(case) for case in DEV_CASES} & {
        fingerprint(case) for case in TEST_CASES if case.sessions
    }
