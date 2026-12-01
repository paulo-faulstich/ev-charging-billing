"""A case's findings in the shape the database holds them.

The product reads findings back from storage with their decisions attached.
Tests that put the product's brief gate in front of the evaluation cases need
the same shape, built the same way everywhere.
"""

from datetime import UTC, datetime
from uuid import NAMESPACE_URL, uuid5

from app.modules.billing.domain.opinion import PersistedFinding

from .loader import EvalCase

DECIDED_AT = datetime(2026, 8, 1, tzinfo=UTC)


def stored_findings(case: EvalCase) -> tuple[PersistedFinding, ...]:
    stored = []
    for index, finding in enumerate(case.opinion().findings):
        decision = case.decision_for(finding.code, finding.charging_session_id)
        stored.append(
            PersistedFinding(
                id=uuid5(NAMESPACE_URL, f"ev-chargeops/eval/{case.id}/finding/{index}"),
                code=finding.code,
                severity=finding.severity.value,
                confidence=finding.confidence.value,
                explanation=finding.explanation,
                evidence=finding.evidence,
                charging_session_id=finding.charging_session_id,
                resolved_at=DECIDED_AT if decision else None,
                resolved_by_name=decision.resolved_by_name if decision else None,
                resolution_note=decision.note if decision else None,
            )
        )
    return tuple(stored)
