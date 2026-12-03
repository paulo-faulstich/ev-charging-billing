from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from .errors import InvalidJustification


@dataclass(frozen=True, slots=True)
class SessionView:
    id: UUID
    started_at: datetime
    ended_at: datetime
    energy_kwh: Decimal
    charger_serial: str
    source: str
    provenance: str
    identity_confidence: str
    status: str
    unit_id: UUID | None
    unit_code: str | None
    unit_name: str | None
    resident_name: str | None
    # "card" when a registered card decided it, "manual" when a manager did,
    # None while nobody has. The screen must not make them look alike.
    assignment_origin: str | None
    # Present while the session is left out of billing.
    excluded_at: datetime | None = None
    excluded_by_name: str | None = None
    exclusion_reason: str | None = None


@dataclass(frozen=True, slots=True)
class AssignmentUnitView:
    id: UUID
    code: str
    display_name: str
    resident_name: str | None


@dataclass(frozen=True, slots=True)
class ChargingCardView:
    """A card the administration registered, and the unit it answers for."""

    id: UUID
    card_id: str
    label: str
    unit_id: UUID
    unit_code: str
    unit_name: str
    registered_by_name: str | None
    registered_at: datetime
    revoked_at: datetime | None
    attributed_sessions: int


@dataclass(frozen=True, slots=True)
class SessionAssignment:
    id: UUID
    session_id: UUID
    unit_id: UUID
    assigned_by: UUID
    justification: str
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class AssignmentResult:
    assignment: SessionAssignment
    session: SessionView
    created: bool


# Session statuses. A session arrives pending review, becomes ready once a unit
# answers for it, and is billed when its period closes. Excluded sits beside
# the first two: the session stays on record, with its finding, and is left out
# of the opinion, the readiness check and the invoices.
PENDING_REVIEW = "pending_review"
READY = "ready"
BILLED = "billed"
EXCLUDED = "discarded"

ALREADY_EXCLUDED = "SESSION_ALREADY_EXCLUDED"
NOT_EXCLUDED = "SESSION_NOT_EXCLUDED"
ALREADY_BILLED = "SESSION_ALREADY_BILLED"


def normalize_justification(value: str, field: str = "justification") -> str:
    normalized = value.strip()
    if not normalized:
        raise InvalidJustification(field=field)
    return normalized


def status_after_restore(*, assigned: bool) -> str:
    """Where a restored session goes back to: where it would be had it never left."""
    return READY if assigned else PENDING_REVIEW
