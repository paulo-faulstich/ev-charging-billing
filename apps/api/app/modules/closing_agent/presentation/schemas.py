from datetime import datetime
from decimal import Decimal
from uuid import UUID

from pydantic import Field

from app.modules.closing_agent.application.manage_runs import (
    ProposalView,
    RunView,
    SessionSummary,
)
from app.modules.ingestion.presentation.schemas import ApiSchema


class AgentSessionResponse(ApiSchema):
    id: UUID
    started_at: datetime
    ended_at: datetime
    energy_kwh: Decimal
    unit_code: str | None
    card_id: str | None
    status: str

    @classmethod
    def from_view(cls, view: SessionSummary | None) -> "AgentSessionResponse | None":
        return cls.model_validate(view, from_attributes=True) if view else None


class AgentProposalResponse(ApiSchema):
    id: UUID
    position: int
    code: str
    kind: str
    action: str | None
    reason: str | None
    question: str | None
    explanation: str
    status: str
    session: AgentSessionResponse | None
    target_session: AgentSessionResponse | None
    unit_code: str | None
    decided_by_name: str | None
    decided_at: datetime | None
    decision_note: str | None

    @classmethod
    def from_view(cls, view: ProposalView) -> "AgentProposalResponse":
        return cls(
            id=view.id,
            position=view.position,
            code=view.code,
            kind=view.kind,
            action=view.action,
            reason=view.reason,
            question=view.question,
            explanation=view.explanation,
            status=view.status,
            session=AgentSessionResponse.from_view(view.session),
            target_session=AgentSessionResponse.from_view(view.target_session),
            unit_code=view.unit_code,
            decided_by_name=view.decided_by_name,
            decided_at=view.decided_at,
            decision_note=view.decision_note,
        )


class AgentRunResponse(ApiSchema):
    id: UUID
    period_id: UUID
    model: str
    prompt_version: str
    stopped: str
    started_at: datetime
    tool_calls: int
    input_tokens: int
    output_tokens: int
    latency_s: float
    has_plan: bool
    stale: bool
    proposals: list[AgentProposalResponse]

    @classmethod
    def from_view(cls, view: RunView) -> "AgentRunResponse":
        return cls(
            id=view.id,
            period_id=view.period_id,
            model=view.model,
            prompt_version=view.prompt_version,
            stopped=view.stopped,
            started_at=view.started_at,
            tool_calls=view.tool_calls,
            input_tokens=view.input_tokens,
            output_tokens=view.output_tokens,
            latency_s=view.latency_s,
            has_plan=view.has_plan,
            stale=view.stale,
            proposals=[
                AgentProposalResponse.from_view(item) for item in view.proposals
            ],
        )


class ProposalDecisionRequest(ApiSchema):
    note: str | None = Field(default=None, max_length=1000)
