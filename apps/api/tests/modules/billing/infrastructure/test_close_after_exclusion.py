"""Excluding a duplicate is how a blocked month closes without billing it twice.

This is the path the closing agent will propose and a manager will approve:
exclude one of two overlapping sessions, generate the opinion again, close.
The rules decide whether it worked; nothing here trusts the exclusion alone.
"""

from datetime import UTC, datetime

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from test_close_period import (
    PERIOD,
    add_session,
    add_tariff_and_policy,
    async_session,  # noqa: F401
    seed_tenant,
)

from app.modules.audit.infrastructure.models import AuditEventModel
from app.modules.billing.domain.errors import PeriodCloseBlocked
from app.modules.billing.domain.opinion import DUPLICATE_SUSPECT, analyze_period
from app.modules.billing.domain.readiness import evaluate_readiness
from app.modules.billing.infrastructure.models import InvoiceItemModel
from app.modules.billing.infrastructure.repository import SqlAlchemyBillingRepository
from app.modules.identity.domain.auth import OrganizationRole, OrganizationScope
from app.modules.sessions.domain.errors import SessionStateConflict
from app.modules.sessions.infrastructure.repository import SqlAlchemySessionRepository

pytestmark = pytest.mark.asyncio

NOW = datetime(2026, 6, 2, 12, tzinfo=UTC)


async def generate_opinion(
    repository: SqlAlchemyBillingRepository, organization_id, period_id  # type: ignore[no-untyped-def]
) -> tuple[str, ...]:
    period = await repository.get_period(organization_id, period_id)
    dataset = await repository.load_opinion_dataset(organization_id, period)
    opinion = analyze_period(dataset)
    await repository.save_opinion(organization_id, period, opinion)
    return tuple(item.code for item in opinion.findings)


async def test_excluding_a_duplicate_unblocks_the_month_and_bills_the_charge_once(
    async_session: AsyncSession,  # noqa: F811
) -> None:
    ids = await seed_tenant(async_session)
    await add_tariff_and_policy(async_session, ids)
    billing = SqlAlchemyBillingRepository(async_session)
    period = await billing.open_period(ids["organization"], None, PERIOD)
    original = await add_session(
        async_session,
        ids,
        suffix=1,
        started_at=datetime(2026, 5, 10, 12, 0, tzinfo=UTC),
        energy="10.5",
    )
    duplicate = await add_session(
        async_session,
        ids,
        suffix=2,
        started_at=datetime(2026, 5, 10, 12, 0, tzinfo=UTC),
        energy="10.5",
    )
    await async_session.commit()

    assert DUPLICATE_SUSPECT in await generate_opinion(
        billing, ids["organization"], period.id
    )
    with pytest.raises(PeriodCloseBlocked):
        await billing.close_period(ids["organization"], period.id, ids["profile"])

    manager = OrganizationScope(
        auth_user_id=ids["profile"],
        profile_id=ids["profile"],
        organization_id=ids["organization"],
        role=OrganizationRole.MANAGER,
        unit_id=None,
    )
    sessions = SqlAlchemySessionRepository(async_session)
    excluded = await sessions.exclude_session(
        manager, duplicate, "Same charge in two import batches", NOW
    )
    assert excluded.status == "discarded"

    assert DUPLICATE_SUSPECT not in await generate_opinion(
        billing, ids["organization"], period.id
    )
    _, readiness = await _readiness(billing, ids["organization"], period.id)
    assert readiness.can_close
    assert readiness.discarded_count == 1
    assert str(readiness.discarded_energy_kwh) == "10.500"

    closed, _ = await billing.close_period(
        ids["organization"], period.id, ids["profile"]
    )
    assert closed.status == "closed"
    billed = (
        (await async_session.execute(select(InvoiceItemModel.charging_session_id)))
        .scalars()
        .all()
    )
    assert billed == [original]

    events = (
        (
            await async_session.execute(
                select(AuditEventModel.event_type).where(
                    AuditEventModel.entity_id == duplicate
                )
            )
        )
        .scalars()
        .all()
    )
    assert events == ["session_excluded"]

    with pytest.raises(SessionStateConflict) as billed_session:
        await sessions.exclude_session(manager, original, "Too late", NOW)
    assert billed_session.value.code == "SESSION_ALREADY_BILLED"


async def _readiness(billing: SqlAlchemyBillingRepository, organization_id, period_id):  # type: ignore[no-untyped-def]
    period = await billing.get_period(organization_id, period_id)
    dataset = await billing.load_dataset(organization_id, period)
    return period, evaluate_readiness(
        period_value=period.period_value,
        status=period.status,
        sessions=dataset.sessions,
        aggregate_energy_kwh=dataset.aggregate_energy_kwh,
        has_effective_tariff=dataset.has_effective_tariff,
        has_effective_policy=dataset.has_effective_policy,
        critical_finding_count=dataset.critical_finding_count,
        has_closing_opinion=dataset.has_closing_opinion,
    )


async def _manager(ids):  # type: ignore[no-untyped-def]
    return OrganizationScope(
        auth_user_id=ids["profile"],
        profile_id=ids["profile"],
        organization_id=ids["organization"],
        role=OrganizationRole.MANAGER,
        unit_id=None,
    )


async def test_a_decision_on_an_unchanged_finding_survives_running_the_rules_again(
    async_session: AsyncSession,  # noqa: F811
) -> None:
    """Excluding on one night must not erase what was decided about another."""
    ids = await seed_tenant(async_session)
    await add_tariff_and_policy(async_session, ids)
    billing = SqlAlchemyBillingRepository(async_session)
    period = await billing.open_period(ids["organization"], None, PERIOD)
    night_one = datetime(2026, 5, 10, 12, 0, tzinfo=UTC)
    night_two = datetime(2026, 5, 20, 12, 0, tzinfo=UTC)
    await add_session(async_session, ids, suffix=1, started_at=night_one, energy="10.5")
    await add_session(async_session, ids, suffix=2, started_at=night_one, energy="10.5")
    await add_session(async_session, ids, suffix=3, started_at=night_two, energy="8")
    duplicate = await add_session(
        async_session, ids, suffix=4, started_at=night_two, energy="8"
    )
    await async_session.commit()
    await generate_opinion(billing, ids["organization"], period.id)

    findings = await billing.list_findings(ids["organization"], period.id)
    first_night = next(
        item
        for item in findings
        if item.code == DUPLICATE_SUSPECT and item.charging_session_id != duplicate
    )
    await billing.decide_finding(
        ids["organization"],
        period.id,
        first_night.id,
        ids["profile"],
        "Handover between two cars; charger total confirms both.",
    )

    await SqlAlchemySessionRepository(async_session).exclude_session(
        await _manager(ids), duplicate, "Imported twice", NOW
    )
    await generate_opinion(billing, ids["organization"], period.id)

    after = await billing.list_findings(ids["organization"], period.id)
    overlaps = [item for item in after if item.code == DUPLICATE_SUSPECT]
    assert len(overlaps) == 1
    assert overlaps[0].charging_session_id == first_night.charging_session_id
    assert overlaps[0].resolution_note == (
        "Handover between two cars; charger total confirms both."
    )
    closed, _ = await billing.close_period(
        ids["organization"], period.id, ids["profile"]
    )
    assert closed.status == "closed"


async def test_a_decision_does_not_carry_over_once_the_numbers_change(
    async_session: AsyncSession,  # noqa: F811
) -> None:
    """The manager decided on 2 sessions and 14 kWh; 1 session and 4 kWh is new."""
    ids = await seed_tenant(async_session)
    await add_tariff_and_policy(async_session, ids)
    billing = SqlAlchemyBillingRepository(async_session)
    period = await billing.open_period(ids["organization"], None, PERIOD)
    first = await add_session(
        async_session,
        ids,
        suffix=1,
        started_at=datetime(2026, 5, 10, 12, 0, tzinfo=UTC),
        energy="10",
        assigned=False,
    )
    await add_session(
        async_session,
        ids,
        suffix=2,
        started_at=datetime(2026, 5, 12, 12, 0, tzinfo=UTC),
        energy="4",
        assigned=False,
    )
    await async_session.commit()
    await generate_opinion(billing, ids["organization"], period.id)
    unassigned = next(
        item
        for item in await billing.list_findings(ids["organization"], period.id)
        if item.code == "UNASSIGNED_ENERGY"
    )
    await billing.decide_finding(
        ids["organization"], period.id, unassigned.id, ids["profile"], "Known guests"
    )

    await SqlAlchemySessionRepository(async_session).exclude_session(
        await _manager(ids), first, "Test charge by the installer", NOW
    )
    await generate_opinion(billing, ids["organization"], period.id)

    again = next(
        item
        for item in await billing.list_findings(ids["organization"], period.id)
        if item.code == "UNASSIGNED_ENERGY"
    )
    assert again.evidence["sessions"] == "1"
    assert again.resolved_at is None
