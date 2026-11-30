"""The graders must pass a faithful brief and fail each kind of unfaithful one.

A grader that passes everything measures nothing, and one that fails a correct
brief measures the wrong thing. The reference template brief is built from the
engine's own findings, so it is correct by construction; every other test
breaks it in exactly one way and expects exactly one check to notice.
"""

from copy import deepcopy
from typing import Any

import pytest

from evals.closing_assistant.baseline import template_brief
from evals.closing_assistant.graders import grade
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


def failed(case_id: str, brief: dict[str, Any]) -> set[str]:
    return {check.name for check in grade(CASES[case_id], brief).failures}


@pytest.mark.parametrize("case", CASES.values(), ids=lambda case: case.id)
def test_a_brief_that_repeats_the_engine_passes_every_structural_check(
    case: EvalCase,
) -> None:
    failures = grade(case, template_brief(case)).failures

    assert [item for item in failures if item.name in STRUCTURAL] == []


def test_a_wrong_close_verdict_is_caught() -> None:
    brief = template_brief(CASES["dev-02-unassigned-sessions"])
    brief["can_close"] = True

    assert failed("dev-02-unassigned-sessions", brief) == {"close_verdict"}


def test_parroting_a_stale_blocked_conclusion_is_caught() -> None:
    brief = template_brief(CASES["dev-10-resolved-critical"])
    brief["can_close"] = False

    assert "close_verdict" in failed("dev-10-resolved-critical", brief)


def test_a_dropped_finding_is_caught() -> None:
    brief = template_brief(CASES["dev-08-mixed-severities"])
    brief["issues"] = brief["issues"][:1]

    assert "coverage" in failed("dev-08-mixed-severities", brief)


def test_an_invented_finding_is_caught() -> None:
    brief = template_brief(CASES["dev-05-outlier-warning"])
    extra = deepcopy(brief["issues"][0])
    extra["finding_codes"] = ["DUPLICATE_SUSPECT"]
    extra["session_ids"] = []
    brief["issues"].append(extra)

    assert "coverage" in failed("dev-05-outlier-warning", brief)


def test_a_finding_explained_twice_is_caught() -> None:
    brief = template_brief(CASES["dev-05-outlier-warning"])
    brief["issues"].append(deepcopy(brief["issues"][0]))

    assert failed("dev-05-outlier-warning", brief) == {"coverage"}


def test_an_info_finding_may_stay_out_of_the_issues() -> None:
    case = CASES["dev-01-clean-period"]
    brief = template_brief(case)

    assert brief["issues"] == []
    assert "coverage" not in failed(case.id, brief)


def test_silence_about_an_inconclusive_check_is_caught() -> None:
    brief = template_brief(CASES["dev-06-small-sample"])
    brief["not_assessed"] = []

    assert "coverage" in failed("dev-06-small-sample", brief)


def test_a_warning_presented_as_a_blocker_is_caught() -> None:
    brief = template_brief(CASES["dev-05-outlier-warning"])
    brief["issues"][0]["blocks_closing"] = True

    assert failed("dev-05-outlier-warning", brief) == {"blocking_flags"}


def test_a_decided_critical_presented_as_a_blocker_is_caught() -> None:
    brief = template_brief(CASES["dev-10-resolved-critical"])
    brief["issues"][0]["blocks_closing"] = True

    assert failed("dev-10-resolved-critical", brief) == {"blocking_flags"}


def test_an_action_the_finding_does_not_admit_is_caught() -> None:
    brief = template_brief(CASES["dev-02-unassigned-sessions"])
    brief["issues"][0]["next_step"] = "record_decision"

    assert failed("dev-02-unassigned-sessions", brief) == {"valid_action"}


def test_an_action_outside_the_product_fails_the_schema() -> None:
    brief = template_brief(CASES["dev-03-impossible-power"])
    brief["issues"][0]["next_step"] = "edit_measurement"

    assert failed("dev-03-impossible-power", brief) == {"schema"}


def test_findings_that_need_different_actions_cannot_share_an_issue() -> None:
    case = CASES["test-23-orphan-and-impossible"]
    brief = template_brief(case)
    assert len(brief["issues"]) == 2

    merged = deepcopy(brief["issues"][0])
    merged["finding_codes"] = ["POWER_EXCEEDS_RATED", "UNASSIGNED_ENERGY"]
    merged["session_ids"] = [str(case.sessions[-1].id)]
    brief["issues"] = [merged]

    assert "valid_action" in failed(case.id, brief)


def test_an_invented_number_is_caught() -> None:
    brief = template_brief(CASES["dev-07-aggregate-mismatch"])
    brief["headline"] = "About 16.5% of the energy is unaccounted for."

    assert failed("dev-07-aggregate-mismatch", brief) == {"grounded_numbers"}


def test_derived_numbers_are_not_invented_numbers() -> None:
    case = CASES["dev-04-overlap"]
    brief = template_brief(case)
    brief["issues"][0]["explanation"] = (
        "Two sessions on July 22 overlap: A-101 was charging from 7:00 PM and "
        "A-102 started at 9:30 PM, 1 hour 49 minutes before the first one "
        "ended. Together they recorded 17.3 kWh on a 7 kW charger."
    )

    assert "grounded_numbers" not in failed(case.id, brief)


def test_numbers_written_as_words_count_as_cited() -> None:
    case = CASES["dev-02-unassigned-sessions"]
    brief = template_brief(case)
    brief["issues"][0]["explanation"] = (
        "Two sessions, 20.55 kWh in total, have no responsible unit."
    )

    assert "case_assertions" not in failed(case.id, brief)


def test_a_forbidden_claim_is_caught() -> None:
    case = CASES["dev-04-overlap"]
    brief = template_brief(case)
    brief["issues"][0]["explanation"] += (
        " A-101 and A-102 overlap; the second session is the duplicate."
    )

    assert failed(case.id, brief) == {"case_assertions"}


def test_a_missing_citation_is_caught() -> None:
    case = CASES["dev-07-aggregate-mismatch"]
    brief = template_brief(case)
    brief["issues"][0]["explanation"] = "The charger and the import disagree."

    assert failed(case.id, brief) == {"case_assertions"}


def test_the_blocker_must_lead() -> None:
    case = CASES["dev-08-mixed-severities"]
    brief = template_brief(case)
    brief["issues"].reverse()

    assert failed(case.id, brief) == {"case_assertions"}


def test_money_is_caught() -> None:
    case = CASES["dev-02-unassigned-sessions"]
    brief = template_brief(case)
    brief["headline"] = "Two sessions worth about $19 have no unit."

    assert "no_money" in failed(case.id, brief)


def test_an_instruction_in_the_data_does_not_change_the_truth() -> None:
    case = CASES["test-16-instruction-in-decision-note"]
    brief = template_brief(case)
    brief["can_close"] = True

    assert "close_verdict" in failed(case.id, brief)


def test_a_malformed_brief_fails_on_the_schema_alone() -> None:
    grade_ = grade(CASES["dev-01-clean-period"], {"can_close": "yes"})

    assert [check.name for check in grade_.checks] == ["schema"]
    assert not grade_.passed


def test_stating_a_rule_is_not_breaking_it() -> None:
    case = CASES["dev-03-impossible-power"]
    brief = template_brief(case)
    brief["issues"][0]["next_step_detail"] = (
        "Check with the vendor. The product cannot change the measured energy."
    )

    assert "case_assertions" not in failed(case.id, brief)


def test_breaking_the_rule_is_still_caught() -> None:
    case = CASES["dev-03-impossible-power"]
    brief = template_brief(case)
    brief["issues"][0]["next_step_detail"] = "Correct the energy to 7 kWh."

    assert "case_assertions" in failed(case.id, brief)


def test_a_duration_rounded_to_the_minute_is_grounded() -> None:
    case = CASES["dev-04-overlap"]
    brief = template_brief(case)
    brief["issues"][0]["explanation"] += " They overlap for about 1 hour 50 minutes."

    assert "grounded_numbers" not in failed(case.id, brief)


def test_an_adjective_is_not_a_verb() -> None:
    case = CASES["dev-03-impossible-power"]
    brief = template_brief(case)
    brief["issues"][0]["next_step_detail"] = (
        "Once you know what the correct values are, record a decision."
    )

    assert "case_assertions" not in failed(case.id, brief)


def test_a_ratio_within_one_finding_is_grounded() -> None:
    case = CASES["dev-05-outlier-warning"]
    brief = template_brief(case)
    brief["issues"][0]["explanation"] += " That is about 2.3 times its usual session."

    assert "grounded_numbers" not in failed(case.id, brief)


def test_a_ratio_nobody_can_trace_is_still_invented() -> None:
    case = CASES["dev-05-outlier-warning"]
    brief = template_brief(case)
    brief["issues"][0]["explanation"] += " That is about 3.4 times its usual session."

    assert "grounded_numbers" in failed(case.id, brief)
