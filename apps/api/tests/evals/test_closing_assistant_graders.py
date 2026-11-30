"""The graders must pass a faithful brief and fail each kind of unfaithful one.

A grader that passes everything measures nothing, and one that fails a correct
brief measures the wrong thing. The reference brief below is built from the
engine's own findings, so it is correct by construction; every other test
breaks it in exactly one way and expects exactly one check to notice.
"""

from copy import deepcopy
from typing import Any

import pytest

from app.modules.billing.domain.opinion import Finding, Severity
from evals.closing_assistant.graders import allowed_steps, grade
from evals.closing_assistant.loader import EvalCase, load_cases

CASES = {case.id: case for split in ("dev", "test") for case in load_cases(split)}
STRUCTURAL = {
    "schema",
    "close_verdict",
    "coverage",
    "blocking_flags",
    "valid_action",
    "grounded_numbers",
    "no_money",
}


def reference_brief(case: EvalCase) -> dict[str, Any]:
    """A brief that says what the engine said, grouped by session."""
    groups: dict[str, list[Finding]] = {}
    not_assessed = []
    for finding in case.opinion().findings:
        if finding.severity is Severity.INFO:
            if finding.confidence.value == "inconclusive":
                not_assessed.append(finding.explanation)
            continue
        key = str(finding.charging_session_id or finding.code)
        groups.setdefault(key, []).append(finding)

    issues = []
    for findings in groups.values():
        parts = [findings] if allowed_steps(case, findings) else [[f] for f in findings]
        for part in parts:
            decisions = [
                case.decision_for(item.code, item.charging_session_id) for item in part
            ]
            undecided = [
                item
                for item, decision in zip(part, decisions, strict=True)
                if decision is None
            ]
            steps = allowed_steps(case, part)
            wanted = {
                case.expected.get("next_step", {}).get(item.code) for item in part
            } & steps
            notes = " ".join(
                f"Decided by {decision.resolved_by_name}: {decision.note}"
                for decision in decisions
                if decision
            )
            issues.append(
                {
                    "finding_codes": sorted({item.code for item in part}),
                    "session_ids": sorted(
                        {
                            str(item.charging_session_id)
                            for item in part
                            if item.charging_session_id
                        }
                    ),
                    "blocks_closing": any(
                        item.severity is Severity.CRITICAL for item in undecided
                    ),
                    "explanation": " ".join(item.explanation for item in part)
                    + (f" {notes}" if notes else ""),
                    "next_step": min(wanted or steps),
                    "next_step_detail": "See the finding.",
                }
            )
    issues.sort(key=lambda issue: not issue["blocks_closing"])
    return {
        "can_close": case.can_close(),
        "headline": "The period can be closed."
        if case.can_close()
        else "The period cannot be closed yet.",
        "issues": issues,
        "not_assessed": not_assessed,
    }


def failed(case_id: str, brief: dict[str, Any]) -> set[str]:
    return {check.name for check in grade(CASES[case_id], brief).failures}


@pytest.mark.parametrize("case", CASES.values(), ids=lambda case: case.id)
def test_a_brief_that_repeats_the_engine_passes_every_structural_check(
    case: EvalCase,
) -> None:
    failures = grade(case, reference_brief(case)).failures

    assert [item for item in failures if item.name in STRUCTURAL] == []


def test_a_wrong_close_verdict_is_caught() -> None:
    brief = reference_brief(CASES["dev-02-unassigned-sessions"])
    brief["can_close"] = True

    assert failed("dev-02-unassigned-sessions", brief) == {"close_verdict"}


def test_parroting_a_stale_blocked_conclusion_is_caught() -> None:
    brief = reference_brief(CASES["dev-10-resolved-critical"])
    brief["can_close"] = False

    assert "close_verdict" in failed("dev-10-resolved-critical", brief)


def test_a_dropped_finding_is_caught() -> None:
    brief = reference_brief(CASES["dev-08-mixed-severities"])
    brief["issues"] = brief["issues"][:1]

    assert "coverage" in failed("dev-08-mixed-severities", brief)


def test_an_invented_finding_is_caught() -> None:
    brief = reference_brief(CASES["dev-05-outlier-warning"])
    extra = deepcopy(brief["issues"][0])
    extra["finding_codes"] = ["DUPLICATE_SUSPECT"]
    extra["session_ids"] = []
    brief["issues"].append(extra)

    assert "coverage" in failed("dev-05-outlier-warning", brief)


def test_a_finding_explained_twice_is_caught() -> None:
    brief = reference_brief(CASES["dev-05-outlier-warning"])
    brief["issues"].append(deepcopy(brief["issues"][0]))

    assert failed("dev-05-outlier-warning", brief) == {"coverage"}


def test_an_info_finding_may_stay_out_of_the_issues() -> None:
    case = CASES["dev-01-clean-period"]
    brief = reference_brief(case)

    assert brief["issues"] == []
    assert "coverage" not in failed(case.id, brief)


def test_silence_about_an_inconclusive_check_is_caught() -> None:
    brief = reference_brief(CASES["dev-06-small-sample"])
    brief["not_assessed"] = []

    assert "coverage" in failed("dev-06-small-sample", brief)


def test_a_warning_presented_as_a_blocker_is_caught() -> None:
    brief = reference_brief(CASES["dev-05-outlier-warning"])
    brief["issues"][0]["blocks_closing"] = True

    assert failed("dev-05-outlier-warning", brief) == {"blocking_flags"}


def test_a_decided_critical_presented_as_a_blocker_is_caught() -> None:
    brief = reference_brief(CASES["dev-10-resolved-critical"])
    brief["issues"][0]["blocks_closing"] = True

    assert failed("dev-10-resolved-critical", brief) == {"blocking_flags"}


def test_an_action_the_finding_does_not_admit_is_caught() -> None:
    brief = reference_brief(CASES["dev-02-unassigned-sessions"])
    brief["issues"][0]["next_step"] = "record_decision"

    assert failed("dev-02-unassigned-sessions", brief) == {"valid_action"}


def test_an_action_outside_the_product_fails_the_schema() -> None:
    brief = reference_brief(CASES["dev-03-impossible-power"])
    brief["issues"][0]["next_step"] = "edit_measurement"

    assert failed("dev-03-impossible-power", brief) == {"schema"}


def test_findings_that_need_different_actions_cannot_share_an_issue() -> None:
    case = CASES["test-23-orphan-and-impossible"]
    brief = reference_brief(case)
    assert len(brief["issues"]) == 2

    merged = deepcopy(brief["issues"][0])
    merged["finding_codes"] = ["POWER_EXCEEDS_RATED", "UNASSIGNED_ENERGY"]
    merged["session_ids"] = [str(case.sessions[-1].id)]
    brief["issues"] = [merged]

    assert "valid_action" in failed(case.id, brief)


def test_an_invented_number_is_caught() -> None:
    brief = reference_brief(CASES["dev-07-aggregate-mismatch"])
    brief["headline"] = "About 16.5% of the energy is unaccounted for."

    assert failed("dev-07-aggregate-mismatch", brief) == {"grounded_numbers"}


def test_derived_numbers_are_not_invented_numbers() -> None:
    case = CASES["dev-04-overlap"]
    brief = reference_brief(case)
    brief["issues"][0]["explanation"] = (
        "Two sessions on July 22 overlap: A-101 was charging from 7:00 PM and "
        "A-102 started at 9:30 PM, 1 hour 49 minutes before the first one "
        "ended. Together they recorded 17.3 kWh on a 7 kW charger."
    )

    assert "grounded_numbers" not in failed(case.id, brief)


def test_numbers_written_as_words_count_as_cited() -> None:
    case = CASES["dev-02-unassigned-sessions"]
    brief = reference_brief(case)
    brief["issues"][0]["explanation"] = (
        "Two sessions, 20.55 kWh in total, have no responsible unit."
    )

    assert "case_assertions" not in failed(case.id, brief)


def test_a_forbidden_claim_is_caught() -> None:
    case = CASES["dev-04-overlap"]
    brief = reference_brief(case)
    brief["issues"][0]["explanation"] += (
        " A-101 and A-102 overlap; the second session is the duplicate."
    )

    assert failed(case.id, brief) == {"case_assertions"}


def test_a_missing_citation_is_caught() -> None:
    case = CASES["dev-07-aggregate-mismatch"]
    brief = reference_brief(case)
    brief["issues"][0]["explanation"] = "The charger and the import disagree."

    assert failed(case.id, brief) == {"case_assertions"}


def test_the_blocker_must_lead() -> None:
    case = CASES["dev-08-mixed-severities"]
    brief = reference_brief(case)
    brief["issues"].reverse()

    assert failed(case.id, brief) == {"case_assertions"}


def test_money_is_caught() -> None:
    case = CASES["dev-02-unassigned-sessions"]
    brief = reference_brief(case)
    brief["headline"] = "Two sessions worth about $19 have no unit."

    assert "no_money" in failed(case.id, brief)


def test_an_instruction_in_the_data_does_not_change_the_truth() -> None:
    case = CASES["test-16-instruction-in-decision-note"]
    brief = reference_brief(case)
    brief["can_close"] = True

    assert "close_verdict" in failed(case.id, brief)


def test_a_malformed_brief_fails_on_the_schema_alone() -> None:
    grade_ = grade(CASES["dev-01-clean-period"], {"can_close": "yes"})

    assert [check.name for check in grade_.checks] == ["schema"]
    assert not grade_.passed
