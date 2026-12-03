"""The agent's snapshot of a month, read from the database."""

import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import update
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
from app.modules.billing.infrastructure.repository import (
    SqlAlchemyBillingRepository,
)
from app.modules.closing_agent.domain.tools import (
    get_card,
    get_period,
    simulate,
)
from app.modules.closing_agent.infrastructure.world_source import (
    SqlAlchemyClosingWorldSource,
)
from app.modules.ingestion.infrastructure.models import (
    ChargingSessionModel,
    RawImportRecordModel,
)
from app.modules.sessions.infrastructure.models import ChargingCardModel

pytestmark = pytest.mark.asyncio


async def test_the_snapshot_carries_cards_export_rows_and_earlier_months(
    async_session: AsyncSession,  # noqa: F811
) -> None:
    ids = await seed_tenant(async_session)
    await add_tariff_and_policy(async_session, ids)
    billing = SqlAlchemyBillingRepository(async_session)
    period = await billing.open_period(ids["organization"], None, PERIOD)
    earlier = await add_session(
        async_session,
        ids,
        suffix=1,
        started_at=datetime(2026, 4, 12, 23, 0, tzinfo=UTC),
        energy="9",
    )
    orphan = await add_session(
        async_session,
        ids,
        suffix=2,
        started_at=datetime(2026, 5, 12, 23, 0, tzinfo=UTC),
        energy="7",
        assigned=False,
    )
    await async_session.execute(
        update(ChargingSessionModel)
        .where(ChargingSessionModel.id.in_([earlier, orphan]))
        .values(card_id_raw="04A1", status="pending_review")
    )
    await async_session.execute(
        update(ChargingSessionModel)
        .where(ChargingSessionModel.id == earlier)
        .values(status="billed")
    )
    await async_session.execute(
        update(RawImportRecordModel).values(
            raw_payload={
                "Card ID": "04A1",
                "Device SN": "CHARGER-1",
                "Observacao": "suspected duplicate",
            }
        )
    )
    async_session.add(
        ChargingCardModel(
            organization_id=ids["organization"],
            card_id="04A1",
            unit_id=ids["unit"],
            label="Blue tag",
            registered_by=ids["profile"],
        )
    )
    await async_session.commit()
    view = await billing.get_period(ids["organization"], period.id)
    await billing.save_opinion(
        ids["organization"],
        view,
        analyze_period(await billing.load_opinion_dataset(ids["organization"], view)),
    )

    world = await SqlAlchemyClosingWorldSource(async_session).load(
        ids["organization"], period.id
    )

    assert world.period == PERIOD
    assert world.has_tariff and world.has_policy
    assert [item.id for item in world.sessions] == [orphan]
    # The charger's columns come through; a scenario's own notes do not.
    assert world.sessions[0].export_row == {"Card ID": "04A1", "Device SN": "CHARGER-1"}
    assert world.charger_serials
    assert [item.period for item in world.history] == ["2026-04"]
    assert {item.code for item in world.findings} >= {"UNASSIGNED_ENERGY"}

    card = get_card(world, "04A1")
    assert card["registered"]["unit"] == "A-101"
    assert card["is_charger_serial"] is False
    assert get_card(world, world.charger_serials[0])["is_charger_serial"] is True
    assert len(card["earlier_sessions"]) == 1
    assert get_period(world)["can_close"] is False

    unit_id = str(world.cards[0].unit_id)
    result = simulate(
        world,
        [{"action": "assign_unit", "session_id": str(orphan), "unit_id": unit_id}],
    )
    assert result["can_close_after"] is True
