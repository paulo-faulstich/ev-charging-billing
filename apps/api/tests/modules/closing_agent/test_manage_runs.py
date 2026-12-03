"""Approving a decision needs the manager's reason; approving an exclusion closes the month."""

import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

sys.path.insert(0, str(Path(__file__).parents[1] / "billing" / "infrastructure"))
from test_close_period import (
    PERIOD,
    add_session,
    add_tariff_and_policy,
    async_session,  # noqa: F401
    seed_tenant,
)

from app.modules.billing.domain.opinion import analyze_period
from app.modules.billing.infrastructure.repository import SqlAlchemyBillingRepository
from app.modules.closing_agent.application.manage_runs import (
    DecideProposal,
    StartAgentRun,
)
from app.modules.closing_agent.application.run_agent import ModelTurn
from app.modules.closing_agent.domain.errors import DecisionNoteRequired
from app.modules.closing_agent.infrastructure import models as _models  # noqa: F401
from app.modules.closing_agent.infrastructure.repository import (
    SqlAlchemyAgentRunRepository,
)
from app.modules.closing_agent.infrastructure.world_source import (
    SqlAlchemyClosingWorldSource,
)
from app.modules.identity.domain.auth import OrganizationRole, OrganizationScope
from app.modules.sessions.infrastructure.repository import SqlAlchemySessionRepository

pytestmark = pytest.mark.asyncio


class OneEntry:
    model = "scripted"

    def __init__(self, action: str) -> None:
        self.action = action

    async def respond(self, *, messages: list[dict[str, Any]], **_: Any) -> ModelTurn:
        line = next(
            row
            for row in messages[0]["content"].splitlines()
            if "DUPLICATE_SUSPECT" in row
        )
        session = line.split("session_id=")[1].split(" ")[0]
        entry = {
            "code": "DUPLICATE_SUSPECT",
            "session_id": session,
            "kind": "proposal",
            "action": self.action,
            "explanation": "Same charge in two files.",
        }
        use = {
            "type": "tool_use",
            "id": "p",
            "name": "submit_plan",
            "input": {"entries": [entry]},
        }
        return ModelTurn([use], "tool_use", 10, 10)


async def overlap_month(
    session: AsyncSession,
) -> tuple[dict[str, Any], OrganizationScope, Any]:
    ids = await seed_tenant(session)
    await add_tariff_and_policy(session, ids)
    billing = SqlAlchemyBillingRepository(session)
    period = await billing.open_period(ids["organization"], None, PERIOD)
    night = datetime(2026, 5, 10, 12, 0, tzinfo=UTC)
    await add_session(session, ids, suffix=1, started_at=night, energy="10.5")
    await add_session(session, ids, suffix=2, started_at=night, energy="10.5")
    await session.commit()
    view = await billing.get_period(ids["organization"], period.id)
    await billing.save_opinion(
        ids["organization"],
        view,
        analyze_period(await billing.load_opinion_dataset(ids["organization"], view)),
    )
    scope = OrganizationScope(
        auth_user_id=ids["profile"],
        profile_id=ids["profile"],
        organization_id=ids["organization"],
        role=OrganizationRole.MANAGER,
        unit_id=None,
    )
    return ids, scope, period


def use_cases(
    session: AsyncSession, action: str
) -> tuple[StartAgentRun, DecideProposal]:
    billing = SqlAlchemyBillingRepository(session)
    worlds = SqlAlchemyClosingWorldSource(session)
    store = SqlAlchemyAgentRunRepository(session)
    return (
        StartAgentRun(billing, worlds, store, OneEntry(action), ("prompt", "0" * 64)),
        DecideProposal(billing, SqlAlchemySessionRepository(session), worlds, store),
    )


async def test_a_decision_is_applied_only_with_the_managers_reason(
    async_session: AsyncSession,  # noqa: F811
) -> None:
    ids, scope, period = await overlap_month(async_session)
    start, decide = use_cases(async_session, "record_decision")
    run = await start.execute(scope, period.id)
    proposal = run.proposals[0]

    with pytest.raises(DecisionNoteRequired):
        await decide.execute(scope, proposal.id, approve=True, note="  ")
    after = await decide.execute(
        scope, proposal.id, approve=True, note="Two cars; the charger total shows both."
    )

    assert after.proposals[0].status == "approved"
    billing = SqlAlchemyBillingRepository(async_session)
    findings = await billing.list_findings(ids["organization"], period.id)
    decided = next(item for item in findings if item.code == "DUPLICATE_SUSPECT")
    assert decided.resolution_note == "Two cars; the charger total shows both."
    closed, _ = await billing.close_period(
        ids["organization"], period.id, ids["profile"]
    )
    assert closed.status == "closed"


async def test_an_approved_exclusion_unblocks_the_month(
    async_session: AsyncSession,  # noqa: F811
) -> None:
    ids, scope, period = await overlap_month(async_session)
    start, decide = use_cases(async_session, "exclude_session")
    run = await start.execute(scope, period.id)

    after = await decide.execute(scope, run.proposals[0].id, approve=True, note=None)

    assert after.proposals[0].status == "approved"
    assert after.proposals[0].session is not None
    assert after.proposals[0].session.status == "discarded"
    billing = SqlAlchemyBillingRepository(async_session)
    closed, invoices = await billing.close_period(
        ids["organization"], period.id, ids["profile"]
    )
    assert closed.status == "closed"
    # One invoice per unit; across them, the charge is billed once.
    assert sum(len(invoice.items) for invoice in invoices) == 1


class DecideEvery:
    """A decision for every overlap item listed in the opening message."""

    model = "scripted"

    async def respond(self, *, messages: list[dict[str, Any]], **_: Any) -> ModelTurn:
        rows = [
            row
            for row in messages[0]["content"].splitlines()
            if "DUPLICATE_SUSPECT" in row
        ]
        entries = [
            {
                "code": "DUPLICATE_SUSPECT",
                "session_id": row.split("session_id=")[1].split(" ")[0],
                "kind": "proposal",
                "action": "record_decision",
                "explanation": "Cars back to back; the charger counted all of them.",
            }
            for row in rows
        ]
        use = {
            "type": "tool_use",
            "id": "p",
            "name": "submit_plan",
            "input": {"entries": entries},
        }
        return ModelTurn([use], "tool_use", 10, 10)


async def test_three_overlapping_sessions_are_two_items_and_close_with_two_decisions(
    async_session: AsyncSession,  # noqa: F811
) -> None:
    """The third session overlaps both others: two findings, one question."""
    ids = await seed_tenant(async_session)
    await add_tariff_and_policy(async_session, ids)
    billing = SqlAlchemyBillingRepository(async_session)
    period = await billing.open_period(ids["organization"], None, PERIOD)
    for suffix, minute in ((1, 0), (2, 30), (3, 59)):
        await add_session(
            async_session,
            ids,
            suffix=suffix,
            started_at=datetime(2026, 5, 21, 12, minute, tzinfo=UTC),
            energy="10",
        )
    await async_session.commit()
    view = await billing.get_period(ids["organization"], period.id)
    opinion = analyze_period(
        await billing.load_opinion_dataset(ids["organization"], view)
    )
    assert [item.code for item in opinion.findings].count("DUPLICATE_SUSPECT") == 3
    await billing.save_opinion(ids["organization"], view, opinion)
    scope = OrganizationScope(
        auth_user_id=ids["profile"],
        profile_id=ids["profile"],
        organization_id=ids["organization"],
        role=OrganizationRole.MANAGER,
        unit_id=None,
    )
    worlds = SqlAlchemyClosingWorldSource(async_session)
    store = SqlAlchemyAgentRunRepository(async_session)
    start = StartAgentRun(billing, worlds, store, DecideEvery(), ("prompt", "0" * 64))
    decide = DecideProposal(
        billing, SqlAlchemySessionRepository(async_session), worlds, store
    )

    run = await start.execute(scope, period.id)

    assert run.stopped == "submitted"
    assert len(run.proposals) == 2
    for proposal in run.proposals:
        await decide.execute(
            scope, proposal.id, approve=True, note="Three cars, one after another."
        )
    closed, _ = await billing.close_period(
        ids["organization"], period.id, ids["profile"]
    )
    assert closed.status == "closed"
