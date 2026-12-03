"""Everything the closing agent may know about one month, frozen.

The agent investigates through tools, and every tool reads this snapshot and
nothing else. In the product the snapshot is read from the database for the
period on screen; in the evaluation it is read from a case file. Because the
tools are pure functions of the snapshot, the agent meets the same tools in
both places, and what the evaluation measures is what ships.

There is no tariff and no amount of money anywhere in it. The agent proposes
whether a session is billed and to whom, never what it costs.

Unit labels, card labels, decision notes and export rows are text that people
typed. They are carried as data. A tool returns them; nothing here follows them.
"""

import json
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from hashlib import sha256
from uuid import UUID


@dataclass(frozen=True, slots=True)
class WorldUnit:
    id: UUID
    code: str
    label: str


@dataclass(frozen=True, slots=True)
class WorldSession:
    id: UUID
    started_at: datetime
    ended_at: datetime
    energy_kwh: Decimal
    status: str
    unit_id: UUID | None
    card_id: str | None
    charge_port: int | None
    # "card", "manual" or None while nobody has assigned it.
    assignment_origin: str | None
    assignment_justification: str | None
    import_batch: str
    # The row as it came in the charger's export, before any parsing.
    export_row: dict[str, str | None] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class WorldFinding:
    id: UUID
    code: str
    severity: str
    confidence: str
    explanation: str
    evidence: dict[str, str]
    session_id: UUID | None
    decided_by: str | None
    decision_note: str | None

    @property
    def decided(self) -> bool:
        return self.decision_note is not None


@dataclass(frozen=True, slots=True)
class WorldCard:
    card_id: str
    unit_id: UUID
    label: str
    registered_at: datetime
    revoked_at: datetime | None


@dataclass(frozen=True, slots=True)
class PastSession:
    """A session from an earlier month, as it ended up being billed."""

    period: str
    started_at: datetime
    energy_kwh: Decimal
    unit_id: UUID | None
    card_id: str | None
    assignment_origin: str | None


@dataclass(frozen=True, slots=True)
class ClosingWorld:
    period: str
    status: str
    time_zone: str
    rated_power_kw: Decimal
    charger_total_kwh: Decimal | None
    has_tariff: bool
    has_policy: bool
    units: tuple[WorldUnit, ...]
    sessions: tuple[WorldSession, ...]
    findings: tuple[WorldFinding, ...]
    cards: tuple[WorldCard, ...]
    history: tuple[PastSession, ...]
    # The charger's own serial often fills the export's card column. It names
    # the equipment, not a person, so it is never evidence of who charged.
    charger_serials: tuple[str, ...] = ()

    def unit(self, unit_id: UUID | None) -> WorldUnit | None:
        return next((item for item in self.units if item.id == unit_id), None)

    def session(self, session_id: UUID | None) -> WorldSession | None:
        return next((item for item in self.sessions if item.id == session_id), None)

    def finding(self, finding_id: UUID | None) -> WorldFinding | None:
        return next((item for item in self.findings if item.id == finding_id), None)


def world_checksum(world: ClosingWorld) -> str:
    """Pins what the agent relied on: the sessions as billed and the open findings.

    A proposal is approved against the month it was made for. If anything here
    changes by another hand, the proposal is stale and cannot be approved.
    """
    payload = {
        "status": world.status,
        "sessions": sorted(
            [
                str(item.id),
                item.status,
                str(item.unit_id or ""),
                f"{item.energy_kwh.normalize():f}",
                item.started_at.isoformat(),
                item.ended_at.isoformat(),
            ]
            for item in world.sessions
        ),
        "findings": sorted(
            [item.code, str(item.session_id or ""), str(item.decided)]
            for item in world.findings
        ),
        "cards": sorted(
            [item.card_id, str(item.unit_id), str(item.revoked_at)]
            for item in world.cards
        ),
    }
    return sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()
