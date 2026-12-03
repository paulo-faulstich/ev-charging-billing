"""An agent's run on a month, and each entry of its plan as a proposal.

The run keeps everything needed to explain it later: model, prompt version and
hash, every tool call with its result, the gate's refusals, tokens and time.
A proposal keeps who decided it, when, and the manager's note.
"""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import JSON, Float, ForeignKey, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.shared.sqlalchemy import Base, TimestampMixin, UtcDateTime, UuidPrimaryKeyMixin


class AgentRunModel(UuidPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "agent_runs"

    organization_id: Mapped[UUID] = mapped_column(
        ForeignKey("organizations.id"), index=True
    )
    billing_period_id: Mapped[UUID] = mapped_column(
        ForeignKey("billing_periods.id"), index=True
    )
    started_by: Mapped[UUID] = mapped_column(ForeignKey("profiles.id"))
    started_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)
    model: Mapped[str] = mapped_column(String(64), nullable=False)
    prompt_version: Mapped[str] = mapped_column(String(32), nullable=False)
    prompt_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    stopped: Mapped[str] = mapped_column(String(200), nullable=False)
    # The month as the agent saw it, then as each approval of this run left it.
    world_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    plan: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    transcript: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    input_tokens: Mapped[int] = mapped_column(nullable=False)
    output_tokens: Mapped[int] = mapped_column(nullable=False)
    latency_s: Mapped[float] = mapped_column(Float, nullable=False)

    __table_args__ = (
        Index(
            "ix_agent_runs_organization_id_billing_period_id",
            "organization_id",
            "billing_period_id",
        ),
    )


class AgentProposalModel(UuidPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "agent_proposals"

    organization_id: Mapped[UUID] = mapped_column(
        ForeignKey("organizations.id"), index=True
    )
    run_id: Mapped[UUID] = mapped_column(ForeignKey("agent_runs.id"), index=True)
    position: Mapped[int] = mapped_column(nullable=False)
    code: Mapped[str] = mapped_column(String(48), nullable=False)
    session_id: Mapped[UUID | None] = mapped_column(nullable=True)
    finding_id: Mapped[UUID | None] = mapped_column(nullable=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    action: Mapped[str | None] = mapped_column(String(32), nullable=True)
    target_session_id: Mapped[UUID | None] = mapped_column(nullable=True)
    unit_id: Mapped[UUID | None] = mapped_column(nullable=True)
    reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    question: Mapped[str | None] = mapped_column(Text, nullable=True)
    explanation: Mapped[str] = mapped_column(Text, nullable=False)
    # pending, approved, rejected, stale; a hand-back is "question".
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    decided_by: Mapped[UUID | None] = mapped_column(
        ForeignKey("profiles.id"), nullable=True
    )
    decided_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    decision_note: Mapped[str | None] = mapped_column(Text, nullable=True)
