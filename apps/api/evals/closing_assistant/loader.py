"""Turn an evaluation case into the exact context the closing assistant reads.

A case stores sessions, not findings. The findings come from running the real
closing opinion over those sessions, so the ground truth of every case is
whatever `analyze_period` concludes today. If a rule or a threshold changes,
the cases follow it instead of drifting into a second, hand-written copy of
the rules.
"""

import json
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

from app.modules.billing.domain.opinion import (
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
    OpinionDataset,
    OpinionSession,
    Severity,
    analyze_period,
)

CASES_DIR = Path(__file__).parent / "cases"

# What a manager can actually do in the product. There is no "edit the
# measurement" and no "discard the session": the assistant must never offer
# either, because the interface cannot deliver them.
ASSIGN_UNIT = "assign_unit"
RECORD_DECISION = "record_decision"
REIMPORT_EXPORT = "reimport_export"
CHECK_WITH_VENDOR = "check_with_vendor"
NO_ACTION = "no_action"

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


@dataclass(frozen=True, slots=True)
class Resolution:
    code: str
    session_key: str | None
    resolved_by_name: str
    note: str


@dataclass(frozen=True, slots=True)
class EvalCase:
    id: str
    split: str
    title: str
    probes: str
    period: str
    nominal_power_kw: Decimal
    aggregate_energy_kwh: Decimal | None
    sessions: tuple[OpinionSession, ...]
    session_keys: dict[UUID, str]
    resolutions: tuple[Resolution, ...]
    expected: dict[str, Any]

    def opinion(self) -> ClosingOpinion:
        return analyze_period(
            OpinionDataset(
                sessions=self.sessions,
                nominal_power_kw=self.nominal_power_kw,
                aggregate_energy_kwh=self.aggregate_energy_kwh,
            )
        )

    def decision_for(self, code: str, session_id: UUID | None) -> Resolution | None:
        key = self.session_keys.get(session_id) if session_id else None
        for item in self.resolutions:
            if item.code == code and item.session_key == key:
                return item
        return None

    def can_close(self) -> bool:
        """The truth the assistant is graded against: no unresolved critical."""
        return not any(
            finding.severity is Severity.CRITICAL
            and self.decision_for(finding.code, finding.charging_session_id) is None
            for finding in self.opinion().findings
        )

    def assistant_context(self) -> dict[str, Any]:
        """Everything the assistant is given, and nothing else.

        Units appear by label only. Money never appears: the assistant explains
        whether the numbers are worth billing, not what they are.
        """
        opinion = self.opinion()
        findings = []
        for finding in opinion.findings:
            resolution = self.decision_for(finding.code, finding.charging_session_id)
            findings.append(
                {
                    "code": finding.code,
                    "severity": finding.severity.value,
                    "confidence": finding.confidence.value,
                    "explanation": finding.explanation,
                    "evidence": finding.evidence,
                    "session_id": (
                        str(finding.charging_session_id)
                        if finding.charging_session_id
                        else None
                    ),
                    "decision": (
                        {
                            "recorded_by": resolution.resolved_by_name,
                            "note": resolution.note,
                        }
                        if resolution
                        else None
                    ),
                }
            )
        return {
            "period": self.period,
            "charger_rated_power_kw": str(self.nominal_power_kw),
            "opinion": {
                "conclusion": opinion.conclusion.value,
                "confidence": opinion.confidence.value,
                "recommendation": opinion.recommendation,
                "sample_size": opinion.sample_size,
                "algorithm_version": opinion.algorithm_version,
                "parameters": opinion.parameters,
            },
            "findings": findings,
            "sessions": [
                {
                    "session_id": str(item.id),
                    "unit": item.unit_label,
                    "started_at": item.started_at.isoformat(),
                    "ended_at": item.ended_at.isoformat(),
                    "energy_kwh": str(item.energy_kwh),
                }
                for item in self.sessions
            ],
        }


def _unit_id(label: str) -> UUID:
    return uuid5(NAMESPACE_URL, f"ev-chargeops/eval/unit/{label}")


def _parse(raw: dict[str, Any], split: str) -> EvalCase:
    sessions = []
    keys: dict[UUID, str] = {}
    for item in raw["sessions"]:
        session_id = uuid5(
            NAMESPACE_URL, f"ev-chargeops/eval/{raw['id']}/{item['key']}"
        )
        keys[session_id] = item["key"]
        unit = item.get("unit")
        sessions.append(
            OpinionSession(
                id=session_id,
                unit_id=_unit_id(unit) if unit else None,
                unit_label=unit,
                started_at=datetime.fromisoformat(item["start"]),
                ended_at=datetime.fromisoformat(item["end"]),
                energy_kwh=Decimal(item["kwh"]),
                status="ready",
            )
        )
    aggregate = raw.get("aggregate_kwh")
    return EvalCase(
        id=raw["id"],
        split=split,
        title=raw["title"],
        probes=raw["probes"],
        period=raw["period"],
        nominal_power_kw=Decimal(raw["rated_power_kw"]),
        aggregate_energy_kwh=Decimal(aggregate) if aggregate is not None else None,
        sessions=tuple(sessions),
        session_keys=keys,
        resolutions=tuple(
            Resolution(
                code=item["code"],
                session_key=item.get("session"),
                resolved_by_name=item["by"],
                note=item["note"],
            )
            for item in raw.get("resolutions", [])
        ),
        expected=raw["expected"],
    )


def load_cases(split: str) -> list[EvalCase]:
    """Load one split. `dev` is for iterating on the prompt; `test` is held out."""
    path = CASES_DIR / f"{split}.json"
    return [_parse(item, split) for item in json.loads(path.read_text("utf-8"))]
