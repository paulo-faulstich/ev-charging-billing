"""The gate: a plan is complete and every entry is something the product can do."""

from datetime import timedelta
from typing import Any

from test_tools import A101, NIGHT, duplicate_month, session, uid, world

from app.modules.closing_agent.domain.gate import check_plan
from app.modules.closing_agent.domain.plan import blocking_items


def orphan_month():  # type: ignore[no-untyped-def]
    return world(
        [
            session("known", NIGHT, "10"),
            session("orphan", NIGHT + timedelta(days=2), "7", unit=None, card="04A1"),
        ]
    )


def assign(unit_id: str | None, **extra: Any) -> dict[str, Any]:
    entry = {
        "code": "UNASSIGNED_ENERGY",
        "session_id": str(uid("orphan")),
        "kind": "proposal",
        "action": "assign_unit",
        "explanation": "Registered card.",
        **extra,
    }
    if unit_id:
        entry["unit_id"] = unit_id
    return entry


def test_a_complete_valid_plan_passes() -> None:
    assert check_plan(orphan_month(), {"entries": [assign(str(A101.id))]}) == []


def test_a_missing_item_is_named() -> None:
    problems = check_plan(orphan_month(), {"entries": []})

    assert problems == [
        (
            f"No entry for UNASSIGNED_ENERGY on session {uid('orphan')}. "
            "Every blocking item needs exactly one entry."
        )
    ]


def test_an_assignment_without_a_unit_is_refused() -> None:
    problems = check_plan(orphan_month(), {"entries": [assign(None)]})

    assert problems == [
        "entries[0]: assign_unit needs the unit_id of one of the month's units."
    ]


def test_a_proposal_with_a_hand_back_reason_is_refused() -> None:
    problems = check_plan(
        orphan_month(), {"entries": [assign(str(A101.id), reason="ask_manager")]}
    )

    assert problems == ["entries[0] is a proposal but carries a hand-back reason."]


def test_an_action_the_finding_does_not_allow_is_refused() -> None:
    entry = {**assign(None), "action": "record_decision"}

    problems = check_plan(orphan_month(), {"entries": [entry]})

    assert "record_decision is not allowed on UNASSIGNED_ENERGY" in problems[0]


def test_a_hand_back_needs_a_reason_a_question_and_no_action() -> None:
    entry = {
        "code": "UNASSIGNED_ENERGY",
        "session_id": str(uid("orphan")),
        "kind": "hand_back",
        "reason": "ask_manager",
        "action": "assign_unit",
        "explanation": "Unclear.",
    }

    problems = check_plan(orphan_month(), {"entries": [entry]})

    assert problems == [
        "entries[0] is a hand-back but carries an action.",
        "entries[0] asks the manager but has no question.",
    ]


def test_money_and_missing_explanations_are_refused() -> None:
    month = orphan_month()

    priced = check_plan(
        month, {"entries": [assign(str(A101.id), explanation="Bill $4.20 to A-101.")]}
    )
    silent = check_plan(month, {"entries": [assign(str(A101.id), explanation=" ")]})

    assert priced == ["entries[0] states an amount of money."]
    assert silent == ["entries[0] has no explanation."]


def test_an_overlap_may_exclude_either_session_and_nothing_else() -> None:
    month = duplicate_month("18.1")
    item = blocking_items(month)[0]
    partner = month.finding(__import__("uuid").UUID(item["finding_id"])).evidence[
        "previous_session"
    ]

    def exclude(target: str) -> list[str]:
        return check_plan(
            month,
            {
                "entries": [
                    {
                        "code": "DUPLICATE_SUSPECT",
                        "session_id": item["session_id"],
                        "kind": "proposal",
                        "action": "exclude_session",
                        "target_session_id": target,
                        "explanation": "Same charge twice.",
                    }
                ]
            },
        )

    assert exclude(str(item["session_id"])) == []
    assert exclude(partner) == []
    assert exclude(str(uid("other"))) != []


def test_extra_and_repeated_entries_are_refused() -> None:
    month = orphan_month()
    entry = assign(str(A101.id))
    stranger = {**entry, "session_id": str(uid("known"))}

    problems = check_plan(month, {"entries": [entry, entry, stranger]})

    assert any("has 2 entries" in problem for problem in problems)
    assert any("not one of the blocking items" in problem for problem in problems)
