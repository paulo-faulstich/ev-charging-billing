from datetime import datetime
from decimal import Decimal
from uuid import UUID

from pydantic import Field

from app.modules.ingestion.presentation.schemas import ApiSchema
from app.modules.sessions.domain.models import (
    AssignmentResult,
    AssignmentUnitView,
    ChargingCardView,
    SessionAssignment,
    SessionView,
)


class SessionResponse(ApiSchema):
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
    assignment_origin: str | None
    excluded_at: datetime | None
    excluded_by_name: str | None
    exclusion_reason: str | None

    @classmethod
    def from_view(cls, view: SessionView) -> "SessionResponse":
        return cls.model_validate(view, from_attributes=True)


class SessionListResponse(ApiSchema):
    items: list[SessionResponse]


class AssignmentUnitResponse(ApiSchema):
    id: UUID
    code: str
    display_name: str
    resident_name: str | None

    @classmethod
    def from_view(cls, view: AssignmentUnitView) -> "AssignmentUnitResponse":
        return cls.model_validate(view, from_attributes=True)


class AssignmentUnitListResponse(ApiSchema):
    items: list[AssignmentUnitResponse]


class ChargingCardResponse(ApiSchema):
    """A card and the unit it answers for, with what it has already decided."""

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

    @classmethod
    def from_view(cls, view: ChargingCardView) -> "ChargingCardResponse":
        return cls.model_validate(view, from_attributes=True)


class ChargingCardListResponse(ApiSchema):
    items: list[ChargingCardResponse]


class RegisterChargingCardRequest(ApiSchema):
    card_id: str = Field(min_length=3, max_length=128)
    unit_id: UUID
    label: str = Field(min_length=2, max_length=160)


class SessionExclusionRequest(ApiSchema):
    """Why the session is being left out of billing, or brought back."""

    reason: str


class SessionAssignmentRequest(ApiSchema):
    unit_id: UUID
    justification: str


class SessionAssignmentDetailResponse(ApiSchema):
    id: UUID
    session_id: UUID
    unit_id: UUID
    assigned_by: UUID
    justification: str
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_assignment(
        cls,
        assignment: SessionAssignment,
    ) -> "SessionAssignmentDetailResponse":
        return cls.model_validate(assignment, from_attributes=True)


class SessionAssignmentResponse(ApiSchema):
    assignment: SessionAssignmentDetailResponse
    session: SessionResponse
    created: bool

    @classmethod
    def from_result(cls, result: AssignmentResult) -> "SessionAssignmentResponse":
        return cls(
            assignment=SessionAssignmentDetailResponse.from_assignment(
                result.assignment
            ),
            session=SessionResponse.from_view(result.session),
            created=result.created,
        )
