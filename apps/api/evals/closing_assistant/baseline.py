"""A brief with no model behind it: the engine's findings, regrouped.

It exists for two reasons. It is the floor a model has to beat, since it gets
the structure right for free and reads like the rule engine it came from. And
it is correct by construction, which makes it the fixture the graders are
tested against.
"""

from typing import Any

from app.modules.billing.domain.opinion import Confidence, Finding, Severity

from .graders import allowed_steps
from .loader import EvalCase

MODEL_NAME = "template"


def template_brief(case: EvalCase) -> dict[str, Any]:
    groups: dict[str, list[Finding]] = {}
    not_assessed = []
    for finding in case.opinion().findings:
        if finding.severity is Severity.INFO:
            if finding.confidence is Confidence.INCONCLUSIVE:
                not_assessed.append(finding.explanation)
            continue
        key = str(finding.charging_session_id or finding.code)
        groups.setdefault(key, []).append(finding)

    issues = []
    for group in groups.values():
        # Findings that need different actions cannot share an issue.
        parts = [group] if allowed_steps(case, group) else [[item] for item in group]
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
            preferred = {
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
                    "next_step": min(preferred or steps),
                    "next_step_detail": "See the finding.",
                }
            )
    issues.sort(key=lambda issue: not issue["blocks_closing"])
    return {
        "can_close": case.can_close(),
        "headline": (
            "The period can be closed."
            if case.can_close()
            else "The period cannot be closed yet."
        ),
        "issues": issues,
        "not_assessed": not_assessed,
    }
