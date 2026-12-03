"""Runs and proposals, stored with an audit event for every change."""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.audit.infrastructure.models import AuditEventModel
from app.modules.closing_agent.application.run_agent import AgentRun
from app.modules.closing_agent.domain.errors import ProposalNotFound
from app.modules.organizations.infrastructure.models import ProfileModel

from .models import AgentProposalModel, AgentRunModel

PENDING = "pending"
QUESTION = "question"


def _uuid(value: Any) -> UUID | None:
    try:
        return UUID(str(value)) if value else None
    except ValueError:
        return None


class SqlAlchemyAgentRunRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def save_run(
        self,
        *,
        organization_id: UUID,
        period_id: UUID,
        started_by: UUID,
        run: AgentRun,
        prompt_sha256: str,
        world_checksum: str,
        started_at: datetime,
    ) -> UUID:
        run_id = uuid4()
        self.session.add(
            AgentRunModel(
                id=run_id,
                organization_id=organization_id,
                billing_period_id=period_id,
                started_by=started_by,
                started_at=started_at,
                model=run.model,
                prompt_version=run.prompt_version,
                prompt_sha256=prompt_sha256,
                stopped=run.stopped[:200],
                world_checksum=world_checksum,
                plan=run.plan,
                transcript={
                    "items": run.items,
                    "tool_calls": [vars(call) for call in run.tool_calls],
                    "gate_rejections": run.gate_rejections,
                    "turns": run.turns,
                    "nudges": run.nudges,
                },
                input_tokens=run.input_tokens,
                output_tokens=run.output_tokens,
                latency_s=round(run.latency_s, 2),
            )
        )
        await self.session.flush()
        for position, entry in enumerate((run.plan or {}).get("entries", [])):
            self.session.add(
                AgentProposalModel(
                    id=uuid4(),
                    organization_id=organization_id,
                    run_id=run_id,
                    position=position,
                    code=str(entry.get("code")),
                    session_id=_uuid(entry.get("session_id")),
                    finding_id=_uuid(entry.get("finding_id")),
                    kind=str(entry.get("kind")),
                    action=entry.get("action"),
                    target_session_id=_uuid(entry.get("target_session_id")),
                    unit_id=_uuid(entry.get("unit_id")),
                    reason=entry.get("reason"),
                    question=entry.get("question") or None,
                    explanation=str(entry.get("explanation") or ""),
                    status=PENDING if entry.get("kind") == "proposal" else QUESTION,
                )
            )
        self.session.add(
            AuditEventModel(
                organization_id=organization_id,
                actor_profile_id=started_by,
                occurred_at=started_at,
                event_type="agent_run_completed",
                entity_type="agent_run",
                entity_id=run_id,
                metadata_json={
                    "billing_period_id": str(period_id),
                    "model": run.model,
                    "prompt_version": run.prompt_version,
                    "stopped": run.stopped[:200],
                    "entries": len((run.plan or {}).get("entries", [])),
                },
            )
        )
        await self.session.commit()
        return run_id

    async def latest_run(
        self, organization_id: UUID, period_id: UUID
    ) -> AgentRunModel | None:
        return await self.session.scalar(
            select(AgentRunModel)
            .where(
                AgentRunModel.organization_id == organization_id,
                AgentRunModel.billing_period_id == period_id,
            )
            .order_by(AgentRunModel.started_at.desc())
            .limit(1)
        )

    async def proposals(
        self, organization_id: UUID, run_id: UUID
    ) -> list[tuple[AgentProposalModel, str | None]]:
        rows = (
            await self.session.execute(
                select(AgentProposalModel, ProfileModel.display_name)
                .outerjoin(
                    ProfileModel, ProfileModel.id == AgentProposalModel.decided_by
                )
                .where(
                    AgentProposalModel.organization_id == organization_id,
                    AgentProposalModel.run_id == run_id,
                )
                .order_by(AgentProposalModel.position)
            )
        ).all()
        return [(proposal, name) for proposal, name in rows]

    async def proposal(
        self, organization_id: UUID, proposal_id: UUID
    ) -> tuple[AgentProposalModel, AgentRunModel]:
        row = (
            await self.session.execute(
                select(AgentProposalModel, AgentRunModel)
                .join(AgentRunModel, AgentRunModel.id == AgentProposalModel.run_id)
                .where(
                    AgentProposalModel.id == proposal_id,
                    AgentProposalModel.organization_id == organization_id,
                )
            )
        ).one_or_none()
        if row is None:
            raise ProposalNotFound
        return row[0], row[1]

    async def mark_pending_stale(self, organization_id: UUID, run_id: UUID) -> None:
        await self.session.execute(
            update(AgentProposalModel)
            .where(
                AgentProposalModel.organization_id == organization_id,
                AgentProposalModel.run_id == run_id,
                AgentProposalModel.status == PENDING,
            )
            .values(status="stale")
        )
        await self.session.commit()

    async def decide(
        self,
        *,
        organization_id: UUID,
        proposal_id: UUID,
        actor: UUID,
        status: str,
        note: str | None,
        new_checksum: str | None = None,
    ) -> None:
        proposal, run = await self.proposal(organization_id, proposal_id)
        now = datetime.now(UTC)
        proposal.status = status
        proposal.decided_by = actor
        proposal.decided_at = now
        proposal.decision_note = note
        if new_checksum:
            run.world_checksum = new_checksum
        self.session.add(
            AuditEventModel(
                organization_id=organization_id,
                actor_profile_id=actor,
                occurred_at=now,
                event_type=f"agent_proposal_{status}",
                entity_type="agent_proposal",
                entity_id=proposal_id,
                metadata_json={
                    "run_id": str(run.id),
                    "code": proposal.code,
                    "action": proposal.action,
                    "note": note,
                },
            )
        )
        await self.session.commit()
