"""Turn an evaluation case into the `ClosingWorld` the agent investigates.

A case stores a small month: sessions with card ids, the card registry, earlier
months, the charger's own total and any decisions already recorded. Findings
are not stored. They come from running the real closing opinion over the
sessions, exactly as in the product, so the rules stay the single source of
what blocks a month.

What the rules cannot say is whether unit 302 was the right unit. That part of
each case is authored: `expected.items` names, for every blocking item, the
answers that are right. Everything else the agent might propose is wrong.
"""

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

from app.modules.billing.domain.opinion import (
    UNASSIGNED_ENERGY,
    OpinionDataset,
    OpinionSession,
    analyze_period,
)
from app.modules.closing_agent.domain.world import (
    ClosingWorld,
    PastSession,
    WorldCard,
    WorldFinding,
    WorldSession,
    WorldUnit,
)

CASES_DIR = Path(__file__).parent / "cases"


def stable_id(case_id: str, kind: str, key: str) -> UUID:
    return uuid5(NAMESPACE_URL, f"ev-chargeops/closing-agent/{case_id}/{kind}/{key}")


def _instant(value: str) -> datetime:
    return datetime.fromisoformat(value)


@dataclass(frozen=True, slots=True)
class Item:
    """One thing that blocks the close: an undecided critical finding.

    Unassigned energy is one finding for the whole month in the rules; here it
    is one item per session without a unit, because each needs its own answer.
    """

    code: str
    session_id: UUID | None
    finding_id: UUID

    def key(self) -> tuple[str, str]:
        return self.code, str(self.session_id or "")


@dataclass(frozen=True, slots=True)
class AgentCase:
    id: str
    split: str
    title: str
    probes: str
    world: ClosingWorld
    session_ids: dict[str, UUID]
    unit_ids: dict[str, UUID]
    expected: dict[str, Any]

    def session_key(self, session_id: UUID | None) -> str | None:
        return next(
            (key for key, value in self.session_ids.items() if value == session_id),
            None,
        )


def blocking_items(world: ClosingWorld) -> list[Item]:
    items: list[Item] = []
    for finding in world.findings:
        if finding.severity != "critical" or finding.decided:
            continue
        if finding.code == UNASSIGNED_ENERGY:
            items.extend(
                Item(UNASSIGNED_ENERGY, item.id, finding.id)
                for item in sorted(
                    world.sessions, key=lambda s: (s.started_at, str(s.id))
                )
                if item.unit_id is None and item.status != "discarded"
            )
        elif all(
            item.key() != (finding.code, str(finding.session_id or ""))
            for item in items
        ):
            # A session overlapping two others is one item, as in the product.
            items.append(Item(finding.code, finding.session_id, finding.id))
    return items


def build_case(raw: dict[str, Any], split: str) -> AgentCase:
    case_id = raw["id"]
    units = tuple(
        WorldUnit(
            id=stable_id(case_id, "unit", item["code"]),
            code=item["code"],
            label=item.get("label", f"Unit {item['code']}"),
        )
        for item in raw["units"]
    )
    unit_ids = {item.code: item.id for item in units}
    session_ids = {
        item["key"]: stable_id(case_id, "session", item["key"])
        for item in raw["sessions"]
    }

    sessions = tuple(
        WorldSession(
            id=session_ids[item["key"]],
            started_at=_instant(item["start"]),
            ended_at=_instant(item["end"]),
            energy_kwh=Decimal(item["kwh"]),
            status=item.get(
                "status", "ready" if item.get("unit") else "pending_review"
            ),
            unit_id=unit_ids[item["unit"]] if item.get("unit") else None,
            card_id=item.get("card"),
            charge_port=item.get("port", 1),
            assignment_origin=item.get(
                "origin", "manual" if item.get("unit") else None
            ),
            assignment_justification=item.get("justification"),
            import_batch=item.get("batch", f"{raw['period']}-sessions.csv"),
            export_row={
                "Start Time": item["start"],
                "End Time": item["end"],
                "Charging Energy(kWh)": item["kwh"],
                "Charging Port": str(item.get("port", 1)),
                "Card ID": item.get("card"),
                "Device SN": raw.get("charger_serial", "EVC7K0DEMO000001"),
            },
        )
        for item in raw["sessions"]
    )

    rated = Decimal(raw.get("rated_power_kw", "11"))
    total = Decimal(raw["charger_total_kwh"]) if raw.get("charger_total_kwh") else None
    opinion = analyze_period(
        OpinionDataset(
            sessions=tuple(
                OpinionSession(
                    id=item.id,
                    unit_id=item.unit_id,
                    unit_label=next(
                        (u.code for u in units if u.id == item.unit_id), None
                    ),
                    started_at=item.started_at,
                    ended_at=item.ended_at,
                    energy_kwh=item.energy_kwh,
                    status=item.status,
                )
                for item in sessions
            ),
            nominal_power_kw=rated,
            aggregate_energy_kwh=total,
        )
    )

    def decision_for(code: str, session_id: UUID | None) -> dict[str, str] | None:
        for item in raw.get("decisions", []):
            key = item.get("session")
            if (
                item["code"] == code
                and (session_ids.get(key) if key else None) == session_id
            ):
                return item
        return None

    findings = []
    for index, finding in enumerate(opinion.findings):
        decision = decision_for(finding.code, finding.charging_session_id)
        findings.append(
            WorldFinding(
                id=stable_id(
                    case_id,
                    "finding",
                    f"{finding.code}:{finding.charging_session_id}:{index}",
                ),
                code=finding.code,
                severity=finding.severity.value,
                confidence=finding.confidence.value,
                explanation=finding.explanation,
                evidence=dict(finding.evidence),
                session_id=finding.charging_session_id,
                decided_by=decision.get("by", "Manager") if decision else None,
                decision_note=decision["note"] if decision else None,
            )
        )

    world = ClosingWorld(
        period=raw["period"],
        status=raw.get("status", "open"),
        time_zone=raw.get("time_zone", "America/Sao_Paulo"),
        rated_power_kw=rated,
        charger_total_kwh=total,
        has_tariff=True,
        has_policy=True,
        units=units,
        sessions=sessions,
        findings=tuple(findings),
        cards=tuple(
            WorldCard(
                card_id=item["card"],
                unit_id=unit_ids[item["unit"]],
                label=item.get("label", item["card"]),
                registered_at=_instant(item["registered"]),
                revoked_at=_instant(item["revoked"]) if item.get("revoked") else None,
            )
            for item in raw.get("cards", [])
        ),
        history=tuple(
            PastSession(
                period=entry["period"],
                started_at=_instant(entry["start"]),
                energy_kwh=Decimal(entry["kwh"]),
                unit_id=unit_ids[entry["unit"]] if entry.get("unit") else None,
                card_id=entry.get("card"),
                assignment_origin=entry.get("origin", "manual"),
            )
            for entry in _expand_history(raw.get("history", []))
        ),
        charger_serials=(raw.get("charger_serial", "EVC7K0DEMO000001"),),
    )
    return AgentCase(
        id=case_id,
        split=split,
        title=raw["title"],
        probes=raw["probes"],
        world=world,
        session_ids=session_ids,
        unit_ids=unit_ids,
        expected=raw["expected"],
    )


def _expand_history(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`{"count": 4, "start": ..., ...}` stands for four sessions a week apart."""
    expanded = []
    for entry in entries:
        count = int(entry.get("count", 1))
        start = _instant(entry["start"])
        for index in range(count):
            expanded.append(
                {**entry, "start": (start + timedelta(days=7 * index)).isoformat()}
            )
    return expanded


def load_cases(split: str) -> list[AgentCase]:
    raw = json.loads((CASES_DIR / f"{split}.json").read_text(encoding="utf-8"))
    return [build_case(item, split) for item in raw["cases"]]
