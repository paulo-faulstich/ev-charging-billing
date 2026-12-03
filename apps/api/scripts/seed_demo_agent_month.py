"""Seed November 2026, a month for showing the closing agent at work.

May 2026 (`seed_demo_scenario.py`) has no card ids and no earlier months, so an
agent looking at it can only ask: nothing in the data says who charged. A real
building has cards, a registry and history. This script builds that:

- October 2026, a quiet month that is only history: every session carries a
  card and ends up on a unit, by the registry or by the manager's hand.
- November 2026, the month to close, with five things in the way, each the
  kind of problem the agent was built for:

  1. A session on a card registered to A-103 on 12 November. The session is
     from the 6th and was imported before the card was registered.
  2. A session on a card nobody registered, which the manager put on A-102
     every time in October.
  3. A session whose card column holds the charger's own serial. Nothing in the
     data says whose car it was.
  4. One charge sent twice: the portal's resend of the 18th has the same card
     and start, with the energy rounded differently. The charger counted it
     once.
  5. Two cars handing over at nine in the evening: the sessions overlap by
     about a minute, on different cards, and the charger counted both.

Everything is labelled `simulated`, as in the May scenario. The generator is
deterministic and the script can be run again.

Usage (after seed_operational_foundation.py, with the API's environment):
    uv run --project apps/api python apps/api/scripts/seed_demo_agent_month.py
"""

import asyncio
import sys
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from random import Random
from uuid import UUID, uuid5
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).parents[1]))

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.billing.infrastructure.models import (
    ChargerEnergyReadingModel,
)
from app.modules.ingestion.domain.session import (
    IdentityConfidence,
    SessionCandidate,
    SourceKind,
)
from app.modules.ingestion.infrastructure.models import (
    ChargingSessionModel,
    ImportBatchModel,
    RawImportRecordModel,
)
from app.modules.organizations.infrastructure.models import ProfileModel, UnitModel
from app.modules.sessions.infrastructure.models import (
    ChargingCardModel,
    SessionAssignmentModel,
)
from app.shared.config import get_settings
from app.shared.database import (
    create_engine_from_settings,
    create_session_factory,
)
from scripts.seed_demo_scenario import (
    ensure_tariff_and_policy,
    month_days,
)
from scripts.seed_operational_foundation import (
    DEMO_CHARGER_ID,
    DEMO_ORGANIZATION_ID,
    DEMO_SITE_ID,
    seed_operational_foundation,
)

NAMESPACE = UUID("00000000-0000-0000-0000-0000000a6e11")
SITE_ZONE = ZoneInfo("America/Sao_Paulo")
CHARGER_SERIAL = "STN00DEMO0000001"
RANDOM_SEED = 20261101
UNMETERED_KWH_PER_ACTIVE_DAY = Decimal("0.08")


@dataclass(frozen=True, slots=True)
class Resident:
    unit_code: str
    card_id: str
    registered: date | None  # None: the card was never registered
    sessions_per_week: int
    earliest_hour: int
    latest_hour: int
    min_energy: Decimal
    max_energy: Decimal
    power_kw: Decimal


RESIDENTS = (
    Resident(
        "A-101",
        "RFID-A101-0001",
        date(2026, 6, 20),
        2,
        22,
        23,
        Decimal(18),
        Decimal(24),
        Decimal("7.0"),
    ),
    Resident(
        "A-102",
        "RFID-A102-7781",
        None,
        2,
        19,
        20,
        Decimal(12),
        Decimal(20),
        Decimal("7.0"),
    ),
    Resident(
        "A-103",
        "RFID-A103-0003",
        date(2026, 11, 12),
        2,
        23,
        23,
        Decimal(24),
        Decimal(30),
        Decimal("7.2"),
    ),
    Resident(
        "A-104",
        "RFID-A104-0004",
        date(2026, 6, 20),
        2,
        8,
        10,
        Decimal(14),
        Decimal(18),
        Decimal("7.1"),
    ),
    Resident(
        "S-01",
        "RFID-S01-0005",
        date(2026, 6, 20),
        2,
        13,
        15,
        Decimal(8),
        Decimal(12),
        Decimal("7.0"),
    ),
)
BY_UNIT = {item.unit_code: item for item in RESIDENTS}


@dataclass(frozen=True, slots=True)
class Row:
    started_at: datetime
    ended_at: datetime
    energy_kwh: Decimal
    card_id: str
    unit_code: str | None  # where the session already sits; None: no unit yet
    origin: str  # "card" or "manual" when unit_code is set
    batch: str
    counted_by_charger: bool = True


def at(day: date, hour: int, minute: int = 0, second: int = 0) -> datetime:
    return datetime(
        day.year, day.month, day.day, hour, minute, second, tzinfo=SITE_ZONE
    )


def ends(start: datetime, energy: Decimal, power: Decimal) -> datetime:
    return start + timedelta(minutes=max(int(energy / power * 60), 5))


def origin_for(resident: Resident, day: date) -> str:
    return "card" if resident.registered and resident.registered <= day else "manual"


def habitual(month: str, rng: Random, batch: str, skip: set[date]) -> list[Row]:
    days = [day for day in month_days(month) if day not in skip]
    rows: list[Row] = []
    for resident in RESIDENTS:
        for start in range(0, len(days), 7):
            week = days[start : start + 7]
            for day in rng.sample(week, min(resident.sessions_per_week, len(week))):
                hour = rng.randint(resident.earliest_hour, resident.latest_hour)
                minute = rng.choice((0, 10, 15, 25, 30, 40, 45, 50))
                energy = Decimal(
                    rng.randint(
                        int(resident.min_energy * 10), int(resident.max_energy * 10)
                    )
                ) / Decimal(10)
                begin = at(day, hour, minute)
                rows.append(
                    Row(
                        begin,
                        ends(begin, energy, resident.power_kw),
                        energy,
                        resident.card_id,
                        resident.unit_code,
                        origin_for(resident, day),
                        batch,
                    )
                )
    # One connector: two residents drawn onto the same evening would overlap,
    # and an overlap nobody planned is noise in a month built to show five.
    kept: list[Row] = []
    for row in sorted(rows, key=lambda item: item.started_at):
        if kept and row.started_at < kept[-1].ended_at:
            continue
        kept.append(row)
    return kept


def plan() -> list[Row]:
    rng = Random(RANDOM_SEED)
    october = habitual("2026-10", rng, "2026-10-sessions.csv", set())

    file = "2026-11-sessions.csv"
    resend = "2026-11-sessions-resend.csv"
    special_days = {date(2026, 11, day) for day in (6, 11, 18, 21, 24)}
    november = habitual("2026-11", rng, file, special_days)

    a101, a102, a103, a104 = (
        BY_UNIT[code] for code in ("A-101", "A-102", "A-103", "A-104")
    )

    # 1. Imported before the card was registered on the 12th.
    begin = at(date(2026, 11, 6), 23, 10)
    november.append(
        Row(
            begin,
            ends(begin, Decimal("27.4"), a103.power_kw),
            Decimal("27.4"),
            a103.card_id,
            None,
            "",
            file,
        )
    )

    # 2. The unregistered card the manager always put on A-102.
    begin = at(date(2026, 11, 11), 19, 40)
    november.append(
        Row(
            begin,
            ends(begin, Decimal("15.6"), a102.power_kw),
            Decimal("15.6"),
            a102.card_id,
            None,
            "",
            file,
        )
    )

    # 3. No card presented: the exporter wrote the charger's serial.
    begin = at(date(2026, 11, 24), 14, 5)
    november.append(
        Row(
            begin,
            ends(begin, Decimal("11.8"), Decimal("7.0")),
            Decimal("11.8"),
            CHARGER_SERIAL,
            None,
            "",
            file,
        )
    )

    # 4. One charge, two files. The resend rounds the energy differently, so
    #    the import did not recognise it; the charger counted it once.
    begin = at(date(2026, 11, 18), 22, 15)
    first_end = ends(begin, Decimal("21.0"), a101.power_kw)
    november.append(
        Row(begin, first_end, Decimal("21.0"), a101.card_id, "A-101", "card", file)
    )
    november.append(
        Row(
            begin,
            first_end + timedelta(minutes=1),
            Decimal("21.04"),
            a101.card_id,
            "A-101",
            "card",
            resend,
            counted_by_charger=False,
        )
    )

    # 5. A handover at nine: A-104's car leaves a minute after A-102's plugs in.
    day = date(2026, 11, 21)
    november.append(
        Row(
            at(day, 18, 20),
            at(day, 21, 0, 50),
            Decimal("18.2"),
            a104.card_id,
            "A-104",
            "card",
            file,
        )
    )
    november.append(
        Row(
            at(day, 20, 59, 40),
            at(day, 23, 10),
            Decimal("15.1"),
            a102.card_id,
            "A-102",
            "manual",
            file,
        )
    )

    return sorted(october + november, key=lambda row: row.started_at)


async def resolve_manager(session: AsyncSession) -> UUID:
    """The local manager's profile, the one fixture sign-in uses."""
    email = get_settings().demo_manager_email
    found = (
        (
            await session.execute(
                select(ProfileModel.id)
                .where(ProfileModel.email == email)
                .order_by(ProfileModel.created_at)
            )
        )
        .scalars()
        .first()
    )
    if found is None:
        raise SystemExit(
            f"No profile for {email}. Start the API and open the app once first."
        )
    return found


async def ensure_units(session: AsyncSession) -> dict[str, UUID]:
    """The building's units by code; adds the shop if this database has none."""
    rows = await session.execute(
        select(UnitModel).where(UnitModel.organization_id == DEMO_ORGANIZATION_ID)
    )
    units = {unit.code: unit.id for unit in rows.scalars()}
    if "S-01" not in units:
        unit = UnitModel(
            id=uuid5(NAMESPACE, "unit-S-01"),
            organization_id=DEMO_ORGANIZATION_ID,
            code="S-01",
            display_name="Shop S-01",
        )
        session.add(unit)
        await session.flush()
        units["S-01"] = unit.id
    return units


async def ensure_cards(
    session: AsyncSession, units: dict[str, UUID], actor: UUID
) -> None:
    for resident in RESIDENTS:
        if resident.registered is None:
            continue
        existing = (
            await session.execute(
                select(ChargingCardModel).where(
                    ChargingCardModel.organization_id == DEMO_ORGANIZATION_ID,
                    ChargingCardModel.card_id == resident.card_id,
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            continue
        registered_at = datetime.combine(
            resident.registered, datetime.min.time(), tzinfo=SITE_ZONE
        ).replace(hour=10)
        session.add(
            ChargingCardModel(
                id=uuid5(NAMESPACE, f"card-{resident.card_id}"),
                organization_id=DEMO_ORGANIZATION_ID,
                card_id=resident.card_id,
                unit_id=units[resident.unit_code],
                label=f"Card of unit {resident.unit_code}",
                registered_by=actor,
                created_at=registered_at.astimezone(UTC),
                updated_at=registered_at.astimezone(UTC),
            )
        )
    await session.flush()


async def clear_previous(session: AsyncSession, batch_ids: list[UUID]) -> None:
    sessions = (
        (
            await session.execute(
                select(ChargingSessionModel.id).where(
                    ChargingSessionModel.import_batch_id.in_(batch_ids)
                )
            )
        )
        .scalars()
        .all()
    )
    if sessions:
        await session.execute(
            delete(SessionAssignmentModel).where(
                SessionAssignmentModel.charging_session_id.in_(sessions)
            )
        )
        await session.execute(
            delete(ChargingSessionModel).where(ChargingSessionModel.id.in_(sessions))
        )
    await session.execute(
        delete(RawImportRecordModel).where(
            RawImportRecordModel.import_batch_id.in_(batch_ids)
        )
    )
    await session.execute(
        delete(ChargerEnergyReadingModel).where(
            ChargerEnergyReadingModel.import_batch_id.in_(batch_ids)
        )
    )
    await session.flush()


async def seed_demo_agent_month(session: AsyncSession) -> dict[str, int]:
    await seed_operational_foundation(session)
    actor = await resolve_manager(session)
    units = await ensure_units(session)
    await ensure_tariff_and_policy(session)
    await ensure_cards(session, units, actor)

    rows = plan()
    files = sorted({row.batch for row in rows})
    batch_ids = {name: uuid5(NAMESPACE, f"batch-{name}") for name in files}
    await clear_previous(session, list(batch_ids.values()))

    for name in files:
        members = [row for row in rows if row.batch == name]
        checksum = sha256(
            (
                "agent-demo|"
                + "|".join(
                    f"{row.started_at.isoformat()}:{row.energy_kwh}" for row in members
                )
            ).encode()
        ).hexdigest()
        batch = await session.get(ImportBatchModel, batch_ids[name])
        if batch is None:
            session.add(
                ImportBatchModel(
                    id=batch_ids[name],
                    organization_id=DEMO_ORGANIZATION_ID,
                    source=SourceKind.SIMULATED.value,
                    checksum=checksum,
                    filename=name,
                    storage_path=None,
                    status="completed",
                    total_count=len(members),
                    valid_count=len(members),
                    invalid_count=0,
                    duplicate_count=0,
                    created_by=actor,
                )
            )
        else:
            batch.checksum = checksum
            batch.total_count = batch.valid_count = len(members)
    await session.flush()

    counts = {"sessions": 0, "assigned": 0, "unassigned": 0}
    row_numbers: dict[str, int] = {}
    for row in rows:
        row_numbers[row.batch] = row_numbers.get(row.batch, 0) + 1
        number = row_numbers[row.batch]
        key = f"{row.batch}-{number}"
        candidate = SessionCandidate.create(
            source=SourceKind.SIMULATED,
            external_id=f"agent-demo-{key}",
            charger_serial=CHARGER_SERIAL,
            started_at=row.started_at,
            ended_at=row.ended_at,
            energy_kwh=row.energy_kwh,
            charge_port=1,
            card_id_raw=row.card_id,
        )
        raw_id = uuid5(NAMESPACE, f"raw-{key}")
        session.add(
            RawImportRecordModel(
                id=raw_id,
                organization_id=DEMO_ORGANIZATION_ID,
                import_batch_id=batch_ids[row.batch],
                row_number=number,
                raw_payload={
                    "Start Time": row.started_at.astimezone(UTC).isoformat(),
                    "End Time": row.ended_at.astimezone(UTC).isoformat(),
                    "Charging Energy(kWh)": str(row.energy_kwh),
                    "Charging Port": "1",
                    "Card ID": row.card_id,
                    "Device SN": CHARGER_SERIAL,
                },
                classification="valid",
            )
        )
        session_id = uuid5(NAMESPACE, f"session-{key}")
        unit_id = units[row.unit_code] if row.unit_code else None
        session.add(
            ChargingSessionModel(
                id=session_id,
                organization_id=DEMO_ORGANIZATION_ID,
                site_id=DEMO_SITE_ID,
                charger_id=DEMO_CHARGER_ID,
                import_batch_id=batch_ids[row.batch],
                raw_record_id=raw_id,
                source=candidate.source.value,
                external_id=candidate.external_id,
                deduplication_key=candidate.deduplication_key,
                started_at=candidate.started_at,
                ended_at=candidate.ended_at,
                energy_kwh=candidate.energy_kwh,
                charge_port=candidate.charge_port,
                card_id_raw=candidate.card_id_raw,
                identity_confidence=(
                    IdentityConfidence.ASSIGNED.value
                    if unit_id
                    else IdentityConfidence.UNKNOWN.value
                ),
                provenance=candidate.provenance.value,
                status="ready" if unit_id else "pending_review",
            )
        )
        counts["sessions"] += 1
        if unit_id is None:
            counts["unassigned"] += 1
            continue
        counts["assigned"] += 1
        session.add(
            SessionAssignmentModel(
                id=uuid5(NAMESPACE, f"assignment-{key}"),
                organization_id=DEMO_ORGANIZATION_ID,
                charging_session_id=session_id,
                unit_id=unit_id,
                assigned_by=actor,
                origin=row.origin,
                justification=(
                    f"Card {row.card_id} is registered to {row.unit_code}."
                    if row.origin == "card"
                    else f"Card {row.card_id} is the car parked at {row.unit_code}'s spot."
                ),
            )
        )

    counts["readings"] = await seed_readings(session, rows, batch_ids)
    await session.commit()
    return counts


async def seed_readings(
    session: AsyncSession, rows: list[Row], batch_ids: dict[str, UUID]
) -> int:
    """The charger's own daily totals: every charge once, plus standby draw."""
    by_day: dict[tuple[str, str], Decimal] = {}
    for row in rows:
        if not row.counted_by_charger:
            continue
        day = row.started_at.astimezone(SITE_ZONE).date().isoformat()
        key = (day, row.batch)
        by_day[key] = by_day.get(key, Decimal(0)) + row.energy_kwh
    for (day, batch), energy in by_day.items():
        session.add(
            ChargerEnergyReadingModel(
                id=uuid5(NAMESPACE, f"reading-{day}-{batch}"),
                organization_id=DEMO_ORGANIZATION_ID,
                charger_id=DEMO_CHARGER_ID,
                import_batch_id=batch_ids[batch],
                period_type="day",
                period_value=day,
                energy_kwh=energy + UNMETERED_KWH_PER_ACTIVE_DAY,
                source=SourceKind.SIMULATED.value,
                provenance="simulated",
                captured_at=datetime(2026, 12, 1, tzinfo=UTC),
            )
        )
    return len(by_day)


async def main() -> None:
    engine = create_engine_from_settings(get_settings())
    try:
        async with create_session_factory(engine)() as session:
            counts = await seed_demo_agent_month(session)
    finally:
        await engine.dispose()
    print("Closing agent demo: October 2026 (history) and November 2026 (to close)")
    print(f"  sessions ...... {counts['sessions']}")
    print(f"  assigned ...... {counts['assigned']}")
    print(f"  without a unit  {counts['unassigned']}")
    print(f"  charger days .. {counts['readings']}")


if __name__ == "__main__":
    asyncio.run(main())
