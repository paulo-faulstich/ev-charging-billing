"""Start the agent on a month, show its plan, and let the manager decide each entry.

Approving goes through the same use cases as the manual action, under the
manager's identity: an assignment the manager approved is recorded with
origin "proposed", an exclusion and a decision as the manager's own. After each
approval the rules run again, so the closing screen shows the month as it now
is, and the run's checksum moves with it: the rest of the plan stays
approvable. A change made by any other hand makes the pending entries stale.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Protocol
from uuid import UUID

from app.modules.billing.application.ports import BillingRepository
from app.modules.billing.domain.brief import is_current
from app.modules.billing.domain.errors import (
    BillingForbidden,
    OpinionRequired,
    OpinionStale,
)
from app.modules.billing.domain.opinion import analyze_period
from app.modules.closing_agent.application.ports import ClosingWorldSource
from app.modules.closing_agent.application.run_agent import (
    AgentModel,
    AgentRun,
    run_agent,
)
from app.modules.closing_agent.domain.errors import (
    AgentNotConfigured,
    DecisionNoteRequired,
    PeriodNotOpen,
    ProposalNotPending,
    ProposalStale,
)
from app.modules.closing_agent.domain.plan import PROMPT_VERSION
from app.modules.closing_agent.domain.world import ClosingWorld, world_checksum
from app.modules.identity.domain.auth import OrganizationRole, OrganizationScope
from app.modules.sessions.application.ports import SessionRepository


class AgentRunStore(Protocol):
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
    ) -> UUID: ...

    async def latest_run(self, organization_id: UUID, period_id: UUID) -> Any: ...

    async def proposals(
        self, organization_id: UUID, run_id: UUID
    ) -> list[tuple[Any, str | None]]: ...

    async def proposal(
        self, organization_id: UUID, proposal_id: UUID
    ) -> tuple[Any, Any]: ...

    async def mark_pending_stale(self, organization_id: UUID, run_id: UUID) -> None: ...

    async def decide(
        self,
        *,
        organization_id: UUID,
        proposal_id: UUID,
        actor: UUID,
        status: str,
        note: str | None,
        new_checksum: str | None = None,
    ) -> None: ...


def _require_manager(scope: OrganizationScope) -> None:
    if scope.role is not OrganizationRole.MANAGER:
        raise BillingForbidden


@dataclass(frozen=True, slots=True)
class SessionSummary:
    id: UUID
    started_at: datetime
    ended_at: datetime
    energy_kwh: Decimal
    unit_code: str | None
    card_id: str | None
    status: str


@dataclass(frozen=True, slots=True)
class ProposalView:
    id: UUID
    position: int
    code: str
    kind: str
    action: str | None
    reason: str | None
    question: str | None
    explanation: str
    status: str
    session: SessionSummary | None
    target_session: SessionSummary | None
    unit_code: str | None
    decided_by_name: str | None
    decided_at: datetime | None
    decision_note: str | None


@dataclass(frozen=True, slots=True)
class RunView:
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
    proposals: tuple[ProposalView, ...]


def _summary(world: ClosingWorld, session_id: UUID | None) -> SessionSummary | None:
    item = world.session(session_id)
    if item is None:
        return None
    unit = world.unit(item.unit_id)
    return SessionSummary(
        id=item.id,
        started_at=item.started_at,
        ended_at=item.ended_at,
        energy_kwh=item.energy_kwh,
        unit_code=unit.code if unit else None,
        card_id=item.card_id,
        status=item.status,
    )


async def _view(
    store: AgentRunStore, organization_id: UUID, run: Any, world: ClosingWorld
) -> RunView:
    proposals = await store.proposals(organization_id, run.id)
    stale = world_checksum(world) != run.world_checksum
    views = []
    for proposal, decided_by_name in proposals:
        unit = world.unit(proposal.unit_id)
        status = "stale" if stale and proposal.status == "pending" else proposal.status
        views.append(
            ProposalView(
                id=proposal.id,
                position=proposal.position,
                code=proposal.code,
                kind=proposal.kind,
                action=proposal.action,
                reason=proposal.reason,
                question=proposal.question,
                explanation=proposal.explanation,
                status=status,
                session=_summary(world, proposal.session_id),
                target_session=_summary(world, proposal.target_session_id),
                unit_code=unit.code if unit else None,
                decided_by_name=decided_by_name,
                decided_at=proposal.decided_at,
                decision_note=proposal.decision_note,
            )
        )
    transcript = run.transcript or {}
    return RunView(
        id=run.id,
        period_id=run.billing_period_id,
        model=run.model,
        prompt_version=run.prompt_version,
        stopped=run.stopped,
        started_at=run.started_at,
        tool_calls=len(transcript.get("tool_calls", [])),
        input_tokens=run.input_tokens,
        output_tokens=run.output_tokens,
        latency_s=run.latency_s,
        has_plan=run.plan is not None,
        stale=stale,
        proposals=tuple(views),
    )


class StartAgentRun:
    def __init__(
        self,
        billing: BillingRepository,
        worlds: ClosingWorldSource,
        store: AgentRunStore,
        model: AgentModel | None,
        prompt: tuple[str, str],
    ) -> None:
        self.billing, self.worlds, self.store = billing, worlds, store
        self.model, self.prompt = model, prompt

    async def execute(self, scope: OrganizationScope, period_id: UUID) -> RunView:
        _require_manager(scope)
        if self.model is None:
            raise AgentNotConfigured
        period = await self.billing.get_period(scope.organization_id, period_id)
        if period.status != "open":
            raise PeriodNotOpen
        if not await self.billing.has_opinion(scope.organization_id, period_id):
            raise OpinionRequired
        opinion = analyze_period(
            await self.billing.load_opinion_dataset(scope.organization_id, period)
        )
        findings = await self.billing.list_findings(scope.organization_id, period_id)
        if not is_current(opinion, findings):
            raise OpinionStale

        world = await self.worlds.load(scope.organization_id, period_id)
        system, digest = self.prompt
        started_at = datetime.now(UTC)
        run = await run_agent(
            world, self.model, system=system, prompt_version=PROMPT_VERSION
        )
        await self.store.save_run(
            organization_id=scope.organization_id,
            period_id=period_id,
            started_by=scope.profile_id,
            run=run,
            prompt_sha256=digest,
            world_checksum=world_checksum(world),
            started_at=started_at,
        )
        latest = await self.store.latest_run(scope.organization_id, period_id)
        return await _view(self.store, scope.organization_id, latest, world)


class GetLatestAgentRun:
    def __init__(
        self,
        billing: BillingRepository,
        worlds: ClosingWorldSource,
        store: AgentRunStore,
    ) -> None:
        self.billing, self.worlds, self.store = billing, worlds, store

    async def execute(
        self, scope: OrganizationScope, period_id: UUID
    ) -> RunView | None:
        _require_manager(scope)
        await self.billing.get_period(scope.organization_id, period_id)
        run = await self.store.latest_run(scope.organization_id, period_id)
        if run is None:
            return None
        world = await self.worlds.load(scope.organization_id, period_id)
        return await _view(self.store, scope.organization_id, run, world)


class DecideProposal:
    def __init__(
        self,
        billing: BillingRepository,
        sessions: SessionRepository,
        worlds: ClosingWorldSource,
        store: AgentRunStore,
    ) -> None:
        self.billing, self.sessions, self.worlds, self.store = (
            billing,
            sessions,
            worlds,
            store,
        )

    async def execute(
        self,
        scope: OrganizationScope,
        proposal_id: UUID,
        *,
        approve: bool,
        note: str | None,
    ) -> RunView:
        _require_manager(scope)
        org = scope.organization_id
        proposal, run = await self.store.proposal(org, proposal_id)
        if proposal.status != "pending":
            raise ProposalNotPending
        period = await self.billing.get_period(org, run.billing_period_id)
        if period.status != "open":
            raise PeriodNotOpen
        world = await self.worlds.load(org, period.id)
        if world_checksum(world) != run.world_checksum:
            await self.store.mark_pending_stale(org, run.id)
            raise ProposalStale
        note = (note or "").strip() or None

        if not approve:
            await self.store.decide(
                organization_id=org,
                proposal_id=proposal.id,
                actor=scope.profile_id,
                status="rejected",
                note=note,
            )
        else:
            await self._apply(scope, period.id, proposal, note)
            # The rules run again on the month as it now is; decisions on
            # unchanged findings carry over.
            refreshed = await self.billing.get_period(org, period.id)
            await self.billing.save_opinion(
                org,
                refreshed,
                analyze_period(await self.billing.load_opinion_dataset(org, refreshed)),
            )
            after = await self.worlds.load(org, period.id)
            await self.store.decide(
                organization_id=org,
                proposal_id=proposal.id,
                actor=scope.profile_id,
                status="approved",
                note=note,
                new_checksum=world_checksum(after),
            )
        latest = await self.store.latest_run(org, period.id)
        return await _view(
            self.store, org, latest, await self.worlds.load(org, period.id)
        )

    async def _apply(
        self, scope: OrganizationScope, period_id: UUID, proposal: Any, note: str | None
    ) -> None:
        trail = f"Closing agent proposal {proposal.id}, approved by the manager. {proposal.explanation}"
        now = datetime.now(UTC)
        if proposal.action == "assign_unit":
            await self.sessions.assign_session(
                scope,
                proposal.session_id,
                proposal.unit_id,
                trail,
                now,
                origin="proposed",
            )
        elif proposal.action == "exclude_session":
            await self.sessions.exclude_session(
                scope, proposal.target_session_id or proposal.session_id, trail, now
            )
        elif proposal.action == "record_decision":
            if not note:
                raise DecisionNoteRequired
            # One item can stand for the same finding more than once: a
            # session overlapping two others is reported once per pair. The
            # manager's decision covers all of them.
            findings = await self.billing.list_findings(
                scope.organization_id, period_id
            )
            current = [
                item
                for item in findings
                if item.code == proposal.code
                and item.charging_session_id == proposal.session_id
                and item.resolved_at is None
            ]
            if not current:
                raise ProposalStale
            for item in current:
                await self.billing.decide_finding(
                    scope.organization_id, period_id, item.id, scope.profile_id, note
                )
        else:
            raise ProposalNotPending
