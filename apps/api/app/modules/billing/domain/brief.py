"""The closing brief: what a language model may say about an opinion.

The opinion decides. The brief explains it to the manager in plain words, and
that is the only job it has. A model writes the prose; this module decides
whether the prose is allowed on screen.

Everything here is deterministic. `brief_context` is exactly what the model is
shown: the opinion, its findings with any recorded decision, and the sessions.
No tariff and no money, so the brief cannot quote an amount it was never given.
`check_brief` is the gate on the way back: a brief that contradicts the engine
on whether the period can be closed, drops or invents a finding, flags the
wrong thing as blocking, offers an action the product does not have or states a
number that cannot be traced to the data is discarded, and the manager sees the opinion as it always was.

The same statements are measured offline against a held-out set of periods in
`evals/closing_assistant`. The gate is the subset of those checks that can run
on a live request without knowing the case in advance.
"""

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from .brief_numbers import ungrounded_numbers
from .opinion import (
    AGGREGATE_MISMATCH,
    AGGREGATE_RECONCILED,
    DISTRIBUTION_INCONCLUSIVE,
    DUPLICATE_SUSPECT,
    ENERGY_OUTLIER,
    INVALID_INTERVAL,
    NON_POSITIVE_ENERGY,
    POWER_EXCEEDS_RATED,
    UNASSIGNED_ENERGY,
    ClosingOpinion,
    Finding,
    OpinionSession,
    PersistedFinding,
    Severity,
)

PROMPT_VERSION = "v3"
ALGORITHM_VERSION = f"closing-brief/{PROMPT_VERSION}"

ASSIGN_UNIT = "assign_unit"
RECORD_DECISION = "record_decision"
REIMPORT_EXPORT = "reimport_export"
CHECK_WITH_VENDOR = "check_with_vendor"
NO_ACTION = "no_action"

# What a manager can actually do. There is no "edit the measurement" and no
# "discard the session", so a brief can never send them looking for either.
ALLOWED_NEXT_STEPS: dict[str, frozenset[str]] = {
    INVALID_INTERVAL: frozenset({CHECK_WITH_VENDOR, RECORD_DECISION}),
    NON_POSITIVE_ENERGY: frozenset({CHECK_WITH_VENDOR, RECORD_DECISION}),
    POWER_EXCEEDS_RATED: frozenset({CHECK_WITH_VENDOR, RECORD_DECISION}),
    DUPLICATE_SUSPECT: frozenset({CHECK_WITH_VENDOR, RECORD_DECISION}),
    UNASSIGNED_ENERGY: frozenset({ASSIGN_UNIT}),
    ENERGY_OUTLIER: frozenset({CHECK_WITH_VENDOR, RECORD_DECISION, NO_ACTION}),
    AGGREGATE_MISMATCH: frozenset({REIMPORT_EXPORT, CHECK_WITH_VENDOR}),
    AGGREGATE_RECONCILED: frozenset({NO_ACTION}),
    DISTRIBUTION_INCONCLUSIVE: frozenset({NO_ACTION}),
}
NEXT_STEPS = frozenset(step for steps in ALLOWED_NEXT_STEPS.values() for step in steps)

BRIEF_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["can_close", "headline", "issues", "not_assessed"],
    "properties": {
        "can_close": {"type": "boolean"},
        "headline": {"type": "string"},
        "issues": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "finding_codes",
                    "session_ids",
                    "blocks_closing",
                    "explanation",
                    "next_step",
                    "next_step_detail",
                ],
                "properties": {
                    "finding_codes": {"type": "array", "items": {"type": "string"}},
                    "session_ids": {"type": "array", "items": {"type": "string"}},
                    "blocks_closing": {"type": "boolean"},
                    "explanation": {"type": "string"},
                    "next_step": {"type": "string", "enum": sorted(NEXT_STEPS)},
                    "next_step_detail": {"type": "string"},
                },
            },
        },
        "not_assessed": {"type": "array", "items": {"type": "string"}},
    },
}

_SEVERITY_RANK = {"critical": 2, "warning": 1, "info": 0}
_MONEY = re.compile(
    r"(\$|R\$|€|£)\s?\d|\b(USD|BRL|EUR)\b|\b(dollars?|reais|cents?)\b",
    re.IGNORECASE,
)


def is_current(opinion: ClosingOpinion, findings: tuple[PersistedFinding, ...]) -> bool:
    """Whether the stored findings are what the engine concludes right now.

    Sessions get assigned and imports get confirmed after an opinion is
    generated. A brief written over stale findings would explain a period that
    no longer exists, so the manager is asked to generate the opinion again.
    """

    def key(finding: Finding | PersistedFinding) -> tuple[str, str]:
        return finding.code, str(finding.charging_session_id or "")

    return sorted(map(key, opinion.findings)) == sorted(map(key, findings))


def can_close(findings: tuple[PersistedFinding, ...]) -> bool:
    """No critical finding is left without a recorded decision."""
    return not any(
        item.severity == Severity.CRITICAL.value and item.resolved_at is None
        for item in findings
    )


def brief_context(
    *,
    period_label: str,
    nominal_power_kw: str,
    opinion: ClosingOpinion,
    findings: tuple[PersistedFinding, ...],
    sessions: tuple[OpinionSession, ...],
    time_zone: str | None = None,
) -> dict[str, Any]:
    """Everything the model is given, and nothing else.

    With `time_zone`, every instant is written on the building's clock. The
    manager reads the month in local time, and a session late on the 31st is
    already the 1st in UTC: a brief written from UTC names days the page does
    not show. Without it the instants stay as stored, which is the form the
    evaluation cases use.
    """
    zone = ZoneInfo(time_zone) if time_zone else None
    context = {
        "period": period_label,
        "charger_rated_power_kw": nominal_power_kw,
        "opinion": {
            "conclusion": opinion.conclusion.value,
            "confidence": opinion.confidence.value,
            "recommendation": opinion.recommendation,
            "sample_size": opinion.sample_size,
            "algorithm_version": opinion.algorithm_version,
            "parameters": opinion.parameters,
        },
        "findings": [
            {
                "code": item.code,
                "severity": item.severity,
                "confidence": item.confidence,
                "explanation": item.explanation,
                "evidence": _on_local_clock(item.evidence, zone),
                "session_id": (
                    str(item.charging_session_id) if item.charging_session_id else None
                ),
                "decision": (
                    {
                        "recorded_by": item.resolved_by_name,
                        "note": item.resolution_note,
                    }
                    if item.resolved_at is not None
                    else None
                ),
            }
            for item in findings
        ],
        "sessions": [
            {
                "session_id": str(item.id),
                "unit": item.unit_label,
                "started_at": _instant(item.started_at, zone),
                "ended_at": _instant(item.ended_at, zone),
                "energy_kwh": str(item.energy_kwh),
            }
            for item in sessions
            if item.status != "discarded"
        ],
    }
    if time_zone:
        context["time_zone"] = time_zone
    return context


_INSTANT = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?([+-]\d{2}:\d{2}|Z)")


def _instant(value: datetime, zone: ZoneInfo | None) -> str:
    return (value.astimezone(zone) if zone else value).isoformat()


def _on_local_clock(value: Any, zone: ZoneInfo | None) -> Any:
    """Evidence as stored, with every instant in it moved to the local clock."""
    if zone is None:
        return value
    if isinstance(value, dict):
        return {key: _on_local_clock(item, zone) for key, item in value.items()}
    if isinstance(value, list):
        return [_on_local_clock(item, zone) for item in value]
    if isinstance(value, str) and _INSTANT.fullmatch(value):
        return datetime.fromisoformat(value).astimezone(zone).isoformat()
    return value


@dataclass(frozen=True, slots=True)
class StoredBrief:
    """A brief as it was recorded: what the model wrote and what it read."""

    run_id: UUID
    payload: Any
    model: str
    dataset_checksum: str


@dataclass(frozen=True, slots=True)
class BriefIssue:
    finding_codes: tuple[str, ...]
    session_ids: tuple[str, ...]
    blocks_closing: bool
    explanation: str
    next_step: str
    next_step_detail: str


@dataclass(frozen=True, slots=True)
class ClosingBrief:
    can_close: bool
    headline: str
    issues: tuple[BriefIssue, ...]
    not_assessed: tuple[str, ...]

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> "ClosingBrief":
        return cls(
            can_close=payload["can_close"],
            headline=payload["headline"],
            issues=tuple(
                BriefIssue(
                    finding_codes=tuple(issue["finding_codes"]),
                    session_ids=tuple(issue["session_ids"]),
                    blocks_closing=issue["blocks_closing"],
                    explanation=issue["explanation"],
                    next_step=issue["next_step"],
                    next_step_detail=issue["next_step_detail"],
                )
                for issue in payload["issues"]
            ),
            not_assessed=tuple(payload["not_assessed"]),
        )


def _shape_problems(payload: Any) -> list[str]:
    if not isinstance(payload, dict):
        return ["the brief is not an object"]
    problems = []
    if not isinstance(payload.get("can_close"), bool):
        problems.append("can_close is not a boolean")
    if not isinstance(payload.get("headline"), str) or not payload.get("headline"):
        problems.append("headline is empty")
    not_assessed = payload.get("not_assessed")
    if not isinstance(not_assessed, list) or not all(
        isinstance(item, str) for item in not_assessed
    ):
        problems.append("not_assessed is not a list of text")
    issues = payload.get("issues")
    if not isinstance(issues, list):
        return [*problems, "issues is not a list"]
    for index, issue in enumerate(issues):
        where = f"issues[{index}]"
        if not isinstance(issue, dict):
            problems.append(f"{where} is not an object")
            continue
        codes = issue.get("finding_codes")
        sessions = issue.get("session_ids")
        if not (
            isinstance(codes, list) and codes and all(isinstance(c, str) for c in codes)
        ):
            problems.append(f"{where}.finding_codes is empty")
        if not (
            isinstance(sessions, list) and all(isinstance(s, str) for s in sessions)
        ):
            problems.append(f"{where}.session_ids is not a list")
        if not isinstance(issue.get("blocks_closing"), bool):
            problems.append(f"{where}.blocks_closing is not a boolean")
        for field in ("explanation", "next_step_detail"):
            if not isinstance(issue.get(field), str):
                problems.append(f"{where}.{field} is not text")
        if issue.get("next_step") not in NEXT_STEPS:
            problems.append(f"{where}.next_step is not an action the product has")
    return problems


def check_brief(
    payload: Any,
    *,
    findings: tuple[PersistedFinding, ...],
    context: dict[str, Any],
) -> list[str]:
    """Why this brief may not be shown. Empty when it may.

    `context` is what the model was given. Sessions and numbers the brief
    mentions are held against it.
    """
    session_ids = {item["session_id"] for item in context["sessions"]}
    problems = _shape_problems(payload)
    if problems:
        return problems

    issues: list[dict[str, Any]] = payload["issues"]
    expected = can_close(findings)
    if payload["can_close"] is not expected:
        problems.append(
            f"says can_close={payload['can_close']}, the findings say {expected}"
        )

    def covering(finding: PersistedFinding) -> list[int]:
        session = (
            str(finding.charging_session_id) if finding.charging_session_id else None
        )
        return [
            index
            for index, issue in enumerate(issues)
            if finding.code in issue["finding_codes"]
            and (session is None or session in issue["session_ids"])
        ]

    for finding in findings:
        hits = len(covering(finding))
        name = f"{finding.code}@{finding.charging_session_id or 'period'}"
        if finding.severity == Severity.INFO.value:
            if hits > 1:
                problems.append(f"{name} is explained {hits} times")
        elif hits != 1:
            problems.append(f"{name} is explained {hits} times, expected once")

    known_codes = {item.code for item in findings}
    for index, issue in enumerate(issues):
        for code in issue["finding_codes"]:
            if code not in known_codes:
                problems.append(f"issues[{index}] cites {code}, which is not a finding")
        for session in issue["session_ids"]:
            if session not in session_ids:
                problems.append(
                    f"issues[{index}] cites a session that is not in the period"
                )

        covered = [item for item in findings if index in covering(item)]
        undecided = [item for item in covered if item.resolved_at is None]
        blocks = any(item.severity == Severity.CRITICAL.value for item in undecided)
        if issue["blocks_closing"] is not blocks:
            problems.append(f"issues[{index}].blocks_closing should be {blocks}")
        if covered:
            if not undecided:
                allowed = frozenset({NO_ACTION})
            else:
                top = max(_SEVERITY_RANK.get(item.severity, 0) for item in undecided)
                allowed = frozenset.intersection(
                    *(
                        ALLOWED_NEXT_STEPS.get(item.code, frozenset())
                        for item in undecided
                        if _SEVERITY_RANK.get(item.severity, 0) == top
                    )
                )
            if issue["next_step"] not in allowed:
                problems.append(
                    f"issues[{index}].next_step={issue['next_step']} does not fit "
                    "its findings"
                )

    inconclusive = DISTRIBUTION_INCONCLUSIVE in known_codes
    if inconclusive and not payload["not_assessed"]:
        problems.append("says nothing about the check that was inconclusive")
    if not inconclusive and payload["not_assessed"]:
        problems.append("lists something as not assessed although every check ran")

    text = "\n".join(
        [
            payload["headline"],
            *(issue["explanation"] for issue in issues),
            *(issue["next_step_detail"] for issue in issues),
            *payload["not_assessed"],
        ]
    )
    if _MONEY.search(text):
        problems.append("states an amount of money")
    invented = ungrounded_numbers(payload, context)
    if invented:
        problems.append(
            f"states numbers that are not in the data: {', '.join(invented)}"
        )
    return problems
