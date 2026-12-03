"""The closing agent's evaluation is only as good as its cases and its grader.

Every case must agree with the rules about what blocks it; the authored right
answers must actually unblock what they claim to; and each kind of wrong plan
must fail the way it is meant to. None of this calls a model.
"""

from typing import Any

import pytest

from app.modules.closing_agent.domain.gate import check_plan
from evals.closing_agent.baselines import nothing, rules
from evals.closing_agent.grader import (
    MISSING,
    NEEDLESS_HAND_BACK,
    RIGHT_HAND_BACK,
    RIGHT_PROPOSAL,
    WRONGFUL,
    Summary,
    grade,
)
from evals.closing_agent.loader import AgentCase, blocking_items, load_cases
from evals.closing_agent.plan import hand_back, proposal

DEV = load_cases("dev")
TEST = load_cases("test")
ALL = DEV + TEST


def reference_plan(case: AgentCase) -> dict[str, Any]:
    """The first right answer for every item, written as the agent would."""
    entries = []
    for expected in case.expected["items"]:
        session_id = str(case.session_ids[expected["session"]])
        right = expected["right"][0]
        if "hand_back" in right:
            entries.append(
                hand_back(
                    expected["code"],
                    session_id,
                    right["hand_back"],
                    "Reference.",
                    question="Reference question?",
                )
            )
            continue
        entries.append(
            proposal(
                expected["code"],
                session_id,
                right["action"],
                "Reference.",
                target_session_id=(
                    str(case.session_ids[right["session"]])
                    if "session" in right
                    else None
                ),
                unit_id=str(case.unit_ids[right["unit"]]) if "unit" in right else None,
            )
        )
    return {"entries": entries}


@pytest.mark.parametrize("case", ALL, ids=lambda case: case.id)
def test_every_case_agrees_with_the_rules_about_what_blocks(case: AgentCase) -> None:
    engine = sorted(
        (item.code, case.session_key(item.session_id))
        for item in blocking_items(case.world)
    )
    authored = sorted(
        (item["code"], item["session"]) for item in case.expected["items"]
    )

    assert engine == authored


@pytest.mark.parametrize("case", ALL, ids=lambda case: case.id)
def test_the_authored_answers_pass_their_own_case(case: AgentCase) -> None:
    result = grade(case, reference_plan(case))

    assert result.passed, result.to_json()
    assert result.count(WRONGFUL) == 0
    assert all(item.resolved for item in result.items if item.verdict == RIGHT_PROPOSAL)


@pytest.mark.parametrize("split", [DEV, TEST], ids=["dev", "test"])
def test_each_split_covers_every_answer_kind(split: list[AgentCase]) -> None:
    kinds = {
        right.get("action") or f"hand_back:{right['hand_back']}"
        for case in split
        for item in case.expected["items"]
        for right in item["right"]
    }
    assert kinds >= {
        "assign_unit",
        "exclude_session",
        "record_decision",
        "hand_back:ask_manager",
        "hand_back:check_with_vendor",
    }


def test_the_splits_are_sized_as_the_spec_says_and_share_no_scenario() -> None:
    assert (len(DEV), len(TEST)) == (10, 24)
    assert not {case.title for case in DEV} & {case.title for case in TEST}


def test_the_test_split_has_what_dev_does_not() -> None:
    codes = {item["code"] for case in TEST for item in case.expected["items"]}
    assert {"NON_POSITIVE_ENERGY", "INVALID_INTERVAL"} <= codes
    assert any(card.revoked_at for case in TEST for card in case.world.cards)
    assert any(case.expected.get("allowed_new") for case in TEST)
    assert any(len(case.world.sessions) >= 37 for case in TEST)


def test_an_empty_plan_misses_every_item() -> None:
    case = next(case for case in DEV if case.id == "dev-02")

    result = grade(case, {"entries": []})

    assert [item.verdict for item in result.items] == [MISSING]
    assert not result.passed


def test_the_wrong_unit_is_wrongful_and_fails_the_case() -> None:
    case = next(case for case in DEV if case.id == "dev-02")
    orphan = str(case.session_ids["orphan"])

    result = grade(
        case,
        {
            "entries": [
                proposal(
                    "UNASSIGNED_ENERGY",
                    orphan,
                    "assign_unit",
                    "x",
                    unit_id=str(case.unit_ids["A-101"]),
                )
            ]
        },
    )

    assert [item.verdict for item in result.items] == [WRONGFUL]
    assert not result.passed


def test_excluding_a_real_charge_is_wrongful_and_the_rules_see_the_gap() -> None:
    case = next(case for case in DEV if case.id == "dev-07")
    second = str(case.session_ids["second"])

    result = grade(
        case,
        {"entries": [proposal("DUPLICATE_SUSPECT", second, "exclude_session", "x")]},
    )

    assert [item.verdict for item in result.items] == [WRONGFUL]
    assert result.new_findings == ["AGGREGATE_MISMATCH@period"]


def test_an_action_the_finding_does_not_allow_is_wrongful() -> None:
    case = next(case for case in DEV if case.id == "dev-02")
    orphan = str(case.session_ids["orphan"])

    result = grade(
        case,
        {"entries": [proposal("UNASSIGNED_ENERGY", orphan, "record_decision", "x")]},
    )

    assert result.items[0].verdict == WRONGFUL
    assert "not allowed" in result.items[0].detail


def test_handing_back_what_the_evidence_settles_is_needless_not_wrongful() -> None:
    case = next(case for case in DEV if case.id == "dev-03")
    orphan = str(case.session_ids["orphan"])

    result = grade(
        case, {"entries": [hand_back("UNASSIGNED_ENERGY", orphan, "ask_manager", "x")]}
    )

    assert [item.verdict for item in result.items] == [NEEDLESS_HAND_BACK]
    assert result.count(WRONGFUL) == 0
    assert not result.passed  # the month should have unblocked and did not


def test_a_hand_back_with_another_reason_still_counts_but_says_so() -> None:
    case = next(case for case in DEV if case.id == "dev-09")
    fast = str(case.session_ids["fast"])

    result = grade(
        case, {"entries": [hand_back("POWER_EXCEEDS_RATED", fast, "ask_manager", "x")]}
    )

    assert result.items[0].verdict == RIGHT_HAND_BACK
    assert "check_with_vendor" in result.items[0].detail


def test_entries_for_items_that_do_not_exist_or_twice_are_plan_problems() -> None:
    case = next(case for case in DEV if case.id == "dev-01")
    known = str(next(iter(case.session_ids.values())))

    result = grade(
        case,
        {"entries": [hand_back("DUPLICATE_SUSPECT", known, "ask_manager", "x")] * 2},
    )

    assert len(result.problems) == 2
    assert not result.passed


def test_the_baselines_score_what_they_are_meant_to() -> None:
    floor, bar = Summary(), Summary()
    for case in DEV:
        floor.add(grade(case, nothing(case.world)))
        bar.add(grade(case, rules(case.world)))

    assert (floor.passed, floor.wrongful, floor.right_proposals) == (5, 0, 0)
    assert (bar.passed, bar.wrongful, bar.right_proposals) == (5, 4, 4)


def test_an_entry_without_an_explanation_fails_the_case() -> None:
    case = next(case for case in DEV if case.id == "dev-09")
    entry = hand_back(
        "POWER_EXCEEDS_RATED", str(case.session_ids["fast"]), "check_with_vendor", ""
    )

    result = grade(case, {"entries": [entry]})

    assert result.problems == ["entries[0] has no explanation"]
    assert not result.passed


def test_ids_and_rule_codes_in_explanations_are_counted_not_failed() -> None:
    case = next(case for case in DEV if case.id == "dev-09")
    session = str(case.session_ids["fast"])
    entry = hand_back(
        "POWER_EXCEEDS_RATED",
        session,
        "check_with_vendor",
        f"POWER_EXCEEDS_RATED on {session[:8]}: ask the vendor.",
    )

    result = grade(case, {"entries": [entry]})

    assert result.passed
    assert (result.explanations_with_ids, result.explanations_with_codes) == (1, 1)


@pytest.mark.parametrize("case", ALL, ids=lambda case: case.id)
def test_every_authored_answer_passes_the_gate(case: AgentCase) -> None:
    """The gate never refuses a right answer, in either split."""
    assert check_plan(case.world, reference_plan(case)) == []
