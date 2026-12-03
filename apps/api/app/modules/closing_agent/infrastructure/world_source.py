"""The agent's snapshot of a month, read from the database.

What the billing module already knows (the period, its findings and their
decisions, the charger's total, whether a tariff and a policy apply) is read
through the billing repository, so the agent sees exactly what the closing
screen sees. The rest is what only an investigation needs: card ids and ports,
the export row behind each session, the card registry and earlier months.
"""

from collections.abc import Sequence
from datetime import UTC, datetime
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.billing.domain.period import period_bounds
from app.modules.billing.infrastructure.repository import SqlAlchemyBillingRepository
from app.modules.closing_agent.domain.world import (
    ClosingWorld,
    PastSession,
    WorldCard,
    WorldFinding,
    WorldSession,
    WorldUnit,
)
from app.modules.ingestion.infrastructure.models import (
    ChargingSessionModel,
    ImportBatchModel,
    RawImportRecordModel,
)
from app.modules.ingestion.infrastructure.sems_csv_source import SEMS_V1_COLUMNS
from app.modules.organizations.infrastructure.models import ChargerModel, UnitModel

# Only what the charger's export format carries. A demonstration file may add
# columns that describe its own scenario ("suspected duplicate"); handing those
# to the agent would let it read the answer instead of investigating.
from app.modules.sessions.infrastructure.models import (
    ChargingCardModel,
    SessionAssignmentModel,
)


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


class SqlAlchemyClosingWorldSource:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.billing = SqlAlchemyBillingRepository(session)

    async def load(self, organization_id: UUID, period_id: UUID) -> ClosingWorld:
        period = await self.billing.get_period(organization_id, period_id)
        dataset = await self.billing.load_dataset(organization_id, period)
        opinion_dataset = await self.billing.load_opinion_dataset(
            organization_id, period
        )
        findings = await self.billing.list_findings(organization_id, period_id)
        start, end = period_bounds(period.period_value, period.timezone)

        current = await self._sessions(
            organization_id,
            period.site_id,
            ChargingSessionModel.started_at >= start,
            ChargingSessionModel.started_at < end,
        )
        earlier = await self._sessions(
            organization_id,
            period.site_id,
            ChargingSessionModel.started_at < start,
            ChargingSessionModel.status != "discarded",
        )
        units = (
            (
                await self.session.execute(
                    select(UnitModel)
                    .where(UnitModel.organization_id == organization_id)
                    .order_by(UnitModel.code)
                )
            )
            .scalars()
            .all()
        )
        cards = (
            (
                await self.session.execute(
                    select(ChargingCardModel).where(
                        ChargingCardModel.organization_id == organization_id
                    )
                )
            )
            .scalars()
            .all()
        )
        serials = (
            (
                await self.session.execute(
                    select(ChargerModel.serial).where(
                        ChargerModel.organization_id == organization_id,
                        ChargerModel.site_id == period.site_id,
                    )
                )
            )
            .scalars()
            .all()
        )
        zone = ZoneInfo(period.timezone)

        return ClosingWorld(
            period=period.period_value,
            status=period.status,
            time_zone=period.timezone,
            rated_power_kw=opinion_dataset.nominal_power_kw,
            charger_total_kwh=dataset.aggregate_energy_kwh,
            has_tariff=dataset.has_effective_tariff,
            has_policy=dataset.has_effective_policy,
            units=tuple(
                WorldUnit(id=unit.id, code=unit.code, label=unit.display_name)
                for unit in units
            ),
            sessions=tuple(
                WorldSession(
                    id=row.id,
                    started_at=_utc(row.started_at),
                    ended_at=_utc(row.ended_at),
                    energy_kwh=row.energy_kwh,
                    status=row.status,
                    unit_id=unit_id,
                    card_id=row.card_id_raw,
                    charge_port=row.charge_port,
                    assignment_origin=origin,
                    assignment_justification=justification,
                    import_batch=filename,
                    export_row={
                        key: (None if value is None else str(value))
                        for key, value in (payload or {}).items()
                        if key in SEMS_V1_COLUMNS
                    },
                )
                for row, unit_id, origin, justification, filename, payload in current
            ),
            findings=tuple(
                WorldFinding(
                    id=item.id,
                    code=item.code,
                    severity=item.severity,
                    confidence=item.confidence,
                    explanation=item.explanation,
                    evidence=dict(item.evidence),
                    session_id=item.charging_session_id,
                    decided_by=item.resolved_by_name,
                    decision_note=item.resolution_note,
                )
                for item in findings
            ),
            cards=tuple(
                WorldCard(
                    card_id=card.card_id,
                    unit_id=card.unit_id,
                    label=card.label,
                    registered_at=_utc(card.created_at),
                    revoked_at=_utc(card.revoked_at) if card.revoked_at else None,
                )
                for card in cards
            ),
            history=tuple(
                PastSession(
                    period=_utc(row.started_at).astimezone(zone).strftime("%Y-%m"),
                    started_at=_utc(row.started_at),
                    energy_kwh=row.energy_kwh,
                    unit_id=unit_id,
                    card_id=row.card_id_raw,
                    assignment_origin=origin,
                )
                for row, unit_id, origin, _, _, _ in earlier
            ),
            charger_serials=tuple(serials),
        )

    async def _sessions(
        self, organization_id: UUID, site_id: UUID, *conditions: object
    ) -> Sequence[
        tuple[
            ChargingSessionModel,
            UUID | None,
            str | None,
            str | None,
            str,
            dict[str, str | None] | None,
        ]
    ]:
        rows = (
            await self.session.execute(
                select(
                    ChargingSessionModel,
                    SessionAssignmentModel.unit_id,
                    SessionAssignmentModel.origin,
                    SessionAssignmentModel.justification,
                    ImportBatchModel.filename,
                    RawImportRecordModel.raw_payload,
                )
                .outerjoin(
                    SessionAssignmentModel,
                    and_(
                        SessionAssignmentModel.organization_id == organization_id,
                        SessionAssignmentModel.charging_session_id
                        == ChargingSessionModel.id,
                    ),
                )
                .join(
                    ImportBatchModel,
                    ImportBatchModel.id == ChargingSessionModel.import_batch_id,
                )
                .outerjoin(
                    RawImportRecordModel,
                    and_(
                        RawImportRecordModel.organization_id == organization_id,
                        RawImportRecordModel.id == ChargingSessionModel.raw_record_id,
                    ),
                )
                .where(
                    ChargingSessionModel.organization_id == organization_id,
                    ChargingSessionModel.site_id == site_id,
                    *conditions,  # type: ignore[arg-type]
                )
                .order_by(ChargingSessionModel.started_at, ChargingSessionModel.id)
            )
        ).all()
        return [tuple(row) for row in rows]  # type: ignore[misc]
