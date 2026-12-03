"""The closing agent's tools: what it can look at, and nothing it can change.

Six read-only functions of a `ClosingWorld`. Each returns plain JSON-ready data
so the same result can be handed to a model, stored in the run's audit trail
and replayed in the evaluation. None returns money. None writes.

`simulate` is the one that answers "what if": it applies proposed actions to a
copy of the month and runs the same deterministic rules the product runs, so a
proposal arrives with the rules' own verdict on it rather than the model's.

A bad argument (an unknown id, an action the product does not have) comes back
as `{"error": ...}`, never as an exception: the model reads it and corrects.
"""

from collections import Counter
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from statistics import median
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from app.modules.billing.domain.opinion import (
    AGGREGATE_TOLERANCE_RATIO,
    ClosingOpinion,
    OpinionDataset,
    OpinionSession,
    analyze_period,
    finding_identity,
)
from app.modules.billing.domain.readiness import PeriodSession, evaluate_readiness

from .world import ClosingWorld, WorldFinding, WorldSession

EXCLUDED = "discarded"
BILLED = "billed"

ASSIGN_UNIT = "assign_unit"
EXCLUDE_SESSION = "exclude_session"
RECORD_DECISION = "record_decision"
ACTIONS = (ASSIGN_UNIT, EXCLUDE_SESSION, RECORD_DECISION)

Json = dict[str, Any]


def _kwh(value: Decimal) -> str:
    return f"{value.normalize():f}"


def _local(world: ClosingWorld, value: Any) -> str:
    return value.astimezone(ZoneInfo(world.time_zone)).isoformat()


def _uuid(value: Any) -> UUID | None:
    try:
        return UUID(str(value))
    except (TypeError, ValueError):
        return None


def _unit_code(world: ClosingWorld, unit_id: UUID | None) -> str | None:
    unit = world.unit(unit_id)
    return unit.code if unit else None


def _period_sessions(world: ClosingWorld) -> tuple[WorldSession, ...]:
    return tuple(
        sorted(world.sessions, key=lambda item: (item.started_at, str(item.id)))
    )


def _evidence(world: ClosingWorld, evidence: dict[str, str]) -> dict[str, str]:
    """Evidence with instants moved to the building's clock, as the manager reads it."""
    zone = ZoneInfo(world.time_zone)
    out = {}
    for key, value in evidence.items():
        if (
            isinstance(value, str)
            and len(value) >= 19
            and value[4] == "-"
            and "T" in value
        ):
            try:
                out[key] = datetime.fromisoformat(value).astimezone(zone).isoformat()
                continue
            except ValueError:
                pass
        out[key] = value
    return out


def _finding_json(world: ClosingWorld, finding: WorldFinding) -> Json:
    return {
        "finding_id": str(finding.id),
        "code": finding.code,
        "severity": finding.severity,
        "confidence": finding.confidence,
        "session_id": str(finding.session_id) if finding.session_id else None,
        "explanation": finding.explanation,
        "evidence": _evidence(world, finding.evidence),
        "decision": (
            {"recorded_by": finding.decided_by, "note": finding.decision_note}
            if finding.decided
            else None
        ),
    }


def _readiness(
    world: ClosingWorld,
    sessions: tuple[WorldSession, ...],
    undecided_critical: int,
) -> Json:
    readiness = evaluate_readiness(
        period_value=world.period,
        status=world.status,
        sessions=tuple(
            PeriodSession(
                id=item.id,
                unit_id=item.unit_id,
                started_at=item.started_at,
                ended_at=item.ended_at,
                energy_kwh=item.energy_kwh,
                status=item.status,
            )
            for item in sessions
        ),
        aggregate_energy_kwh=world.charger_total_kwh,
        has_effective_tariff=world.has_tariff,
        has_effective_policy=world.has_policy,
        critical_finding_count=undecided_critical,
        has_closing_opinion=True,
        tariff=None,
    )
    return {
        "can_close": readiness.can_close,
        "blockers": [
            {"code": item.code, "detail": item.detail, "count": item.count}
            for item in readiness.blockers
        ],
        "sessions_kwh": _kwh(readiness.period_energy_kwh),
        "billable_kwh": _kwh(readiness.billable_energy_kwh),
        "excluded_sessions": readiness.discarded_count,
    }


def get_period(world: ClosingWorld) -> Json:
    """The month at a glance: what blocks it, every finding, and the units."""
    undecided = sum(
        1 for item in world.findings if item.severity == "critical" and not item.decided
    )
    return {
        "period": world.period,
        "status": world.status,
        "time_zone": world.time_zone,
        "charger_rated_power_kw": _kwh(world.rated_power_kw),
        "charger_total_kwh": (
            _kwh(world.charger_total_kwh)
            if world.charger_total_kwh is not None
            else None
        ),
        **_readiness(world, world.sessions, undecided),
        "findings": [_finding_json(world, item) for item in world.findings],
        "units": [
            {"unit_id": str(item.id), "code": item.code, "label": item.label}
            for item in world.units
        ],
    }


def _session_row(world: ClosingWorld, item: WorldSession) -> Json:
    return {
        "session_id": str(item.id),
        "started_at": _local(world, item.started_at),
        "ended_at": _local(world, item.ended_at),
        "energy_kwh": _kwh(item.energy_kwh),
        "unit": _unit_code(world, item.unit_id),
        "card_id": item.card_id,
        "charge_port": item.charge_port,
        "status": item.status,
        "assignment_origin": item.assignment_origin,
    }


def list_sessions(world: ClosingWorld, unassigned_only: bool = False) -> Json:
    """Every session of the month, oldest first."""
    rows = [
        _session_row(world, item)
        for item in _period_sessions(world)
        if not unassigned_only or (item.unit_id is None and item.status != EXCLUDED)
    ]
    return {"count": len(rows), "sessions": rows}


def get_session(world: ClosingWorld, session_id: Any) -> Json:
    """One session in full: the export row, its assignment, its findings."""
    item = world.session(_uuid(session_id))
    if item is None:
        return {"error": "No session with that id in this period."}
    hours = Decimal((item.ended_at - item.started_at).total_seconds()) / Decimal(3600)
    return {
        **_session_row(world, item),
        "duration_h": f"{hours:.2f}",
        "average_power_kw": f"{item.energy_kwh / hours:.2f}" if hours > 0 else None,
        "assignment_justification": item.assignment_justification,
        "import_batch": item.import_batch,
        "export_row": dict(item.export_row),
        "findings": [
            _finding_json(world, finding)
            for finding in world.findings
            if finding.session_id == item.id
            or finding.evidence.get("previous_session") == str(item.id)
        ],
    }


def get_card(world: ClosingWorld, card_id: Any) -> Json:
    """Who a card belongs to, and where it has been billed before."""
    key = str(card_id or "").strip()
    if not key:
        return {"error": "A card id is required."}
    if key in world.charger_serials:
        return {
            "card_id": key,
            "is_charger_serial": True,
            "note": (
                "This is the charger's own serial, not a resident's card. The "
                "exporter writes it when no card was presented. It identifies "
                "nobody and is not evidence of who charged."
            ),
        }
    card = next((item for item in world.cards if item.card_id == key), None)
    earlier = [item for item in world.history if item.card_id == key]
    seen = Counter(
        _unit_code(world, item.unit_id) for item in earlier if item.unit_id is not None
    )
    return {
        "card_id": key,
        "is_charger_serial": False,
        "registered": (
            {
                "unit": _unit_code(world, card.unit_id),
                "label": card.label,
                "registered_at": _local(world, card.registered_at),
                "revoked_at": (
                    _local(world, card.revoked_at) if card.revoked_at else None
                ),
            }
            if card
            else None
        ),
        "this_period": [
            _session_row(world, item)
            for item in _period_sessions(world)
            if item.card_id == key
        ],
        "earlier_sessions": [
            {
                "period": item.period,
                "started_at": _local(world, item.started_at),
                "energy_kwh": _kwh(item.energy_kwh),
                "unit": _unit_code(world, item.unit_id),
                "assignment_origin": item.assignment_origin,
            }
            for item in sorted(earlier, key=lambda past: past.started_at)
        ],
        "units_billed_earlier": dict(seen.most_common()),
    }


def get_unit_history(world: ClosingWorld, unit_id: Any) -> Json:
    """How a unit usually charges, from earlier months."""
    unit = world.unit(_uuid(unit_id))
    if unit is None:
        return {"error": "No unit with that id."}
    zone = ZoneInfo(world.time_zone)
    earlier = [item for item in world.history if item.unit_id == unit.id]
    hours = Counter(item.started_at.astimezone(zone).hour for item in earlier)
    current = [
        item
        for item in world.sessions
        if item.unit_id == unit.id and item.status != EXCLUDED
    ]
    return {
        "unit_id": str(unit.id),
        "code": unit.code,
        "label": unit.label,
        "earlier_sessions": len(earlier),
        "earlier_periods": sorted({item.period for item in earlier}),
        "median_kwh": (
            _kwh(Decimal(str(median(item.energy_kwh for item in earlier))))
            if earlier
            else None
        ),
        "usual_start_hours": [hour for hour, _ in hours.most_common(3)],
        "cards_seen": sorted({item.card_id for item in earlier if item.card_id}),
        "this_period_sessions": len(current),
        "this_period_kwh": _kwh(sum((item.energy_kwh for item in current), Decimal(0))),
    }


def _opinion(world: ClosingWorld, sessions: tuple[WorldSession, ...]) -> ClosingOpinion:
    return analyze_period(
        OpinionDataset(
            sessions=tuple(
                OpinionSession(
                    id=item.id,
                    unit_id=item.unit_id,
                    unit_label=_unit_code(world, item.unit_id),
                    started_at=item.started_at,
                    ended_at=item.ended_at,
                    energy_kwh=item.energy_kwh,
                    status=item.status,
                )
                for item in sessions
            ),
            nominal_power_kw=world.rated_power_kw,
            aggregate_energy_kwh=world.charger_total_kwh,
        )
    )


def _apply(
    world: ClosingWorld, actions: list[Any]
) -> tuple[tuple[WorldSession, ...], set[tuple[str, str, str]], list[str]]:
    sessions = {item.id: item for item in world.sessions}
    decided = {
        finding_identity(item.code, item.session_id, item.evidence)
        for item in world.findings
        if item.decided
    }
    errors: list[str] = []
    for index, action in enumerate(actions):
        where = f"actions[{index}]"
        if not isinstance(action, dict):
            errors.append(f"{where} is not an object")
            continue
        kind = action.get("action")
        if kind not in ACTIONS:
            errors.append(
                f"{where}: unknown action {kind!r}; use one of {', '.join(ACTIONS)}"
            )
            continue
        if kind == RECORD_DECISION:
            finding = world.finding(_uuid(action.get("finding_id")))
            if finding is None:
                errors.append(f"{where}: no finding with that id")
            elif finding.decided:
                errors.append(f"{where}: that finding already has a decision")
            else:
                decided.add(
                    finding_identity(finding.code, finding.session_id, finding.evidence)
                )
            continue
        session_uuid = _uuid(action.get("session_id"))
        session = sessions.get(session_uuid) if session_uuid else None
        if session is None:
            errors.append(f"{where}: no session with that id in this period")
            continue
        if session.status == BILLED:
            errors.append(f"{where}: the session was billed and can no longer change")
            continue
        if session.status == EXCLUDED:
            errors.append(f"{where}: the session is already excluded")
            continue
        if kind == EXCLUDE_SESSION:
            sessions[session.id] = replace(session, status=EXCLUDED)
            continue
        unit = world.unit(_uuid(action.get("unit_id")))
        if unit is None:
            errors.append(f"{where}: no unit with that id")
            continue
        sessions[session.id] = replace(
            session, unit_id=unit.id, status="ready", assignment_origin="proposed"
        )
    return tuple(sessions.values()), decided, errors


def _outcome(
    world: ClosingWorld,
    sessions: tuple[WorldSession, ...],
    decided: set[tuple[str, str, str]],
) -> tuple[Json, list[Json]]:
    opinion = _opinion(world, sessions)
    findings = [
        {
            "code": item.code,
            "severity": item.severity.value,
            "session_id": str(item.charging_session_id)
            if item.charging_session_id
            else None,
            "decided": finding_identity(
                item.code, item.charging_session_id, item.evidence
            )
            in decided,
        }
        for item in opinion.findings
    ]
    undecided = sum(
        1 for item in findings if item["severity"] == "critical" and not item["decided"]
    )
    return _readiness(world, sessions, undecided), findings


def simulate(world: ClosingWorld, actions: Any) -> Json:
    """Apply actions to a copy of the month and run the rules again.

    Nothing is written. The answer is the rules' own: which findings go away,
    which appear, whether the month could close, and what the charger's total
    says about the sessions that would remain.
    """
    if not isinstance(actions, list) or not actions:
        return {"error": "Give a non-empty list of actions."}
    sessions, decided, errors = _apply(world, actions)
    if errors:
        return {"valid": False, "errors": errors}

    before_readiness, before = _outcome(
        world,
        world.sessions,
        {
            finding_identity(item.code, item.session_id, item.evidence)
            for item in world.findings
            if item.decided
        },
    )
    after_readiness, after = _outcome(world, sessions, decided)

    def key(item: Json) -> tuple[str, str]:
        return item["code"], item["session_id"] or ""

    before_keys = {key(item) for item in before}
    after_keys = {key(item) for item in after}
    kept = tuple(item for item in sessions if item.status != EXCLUDED)
    measured = sum((item.energy_kwh for item in kept), Decimal(0))
    charger: Json | None = None
    if world.charger_total_kwh is not None:
        difference = world.charger_total_kwh - measured
        charger = {
            "charger_total_kwh": _kwh(world.charger_total_kwh),
            "sessions_kwh": _kwh(measured),
            "difference_kwh": _kwh(difference),
            "within_tolerance": abs(difference) <= measured * AGGREGATE_TOLERANCE_RATIO,
        }
    return {
        "valid": True,
        "can_close_before": before_readiness["can_close"],
        "can_close_after": after_readiness["can_close"],
        "blockers_after": after_readiness["blockers"],
        "findings_gone": [item for item in before if key(item) not in after_keys],
        "findings_new": [item for item in after if key(item) not in before_keys],
        "findings_after": after,
        "charger_after": charger,
    }


TOOL_SPECS: list[Json] = [
    {
        "name": "get_period",
        "description": (
            "The month at a glance: whether it can close and what blocks it, every "
            "finding the rules produced (with evidence and any recorded decision), "
            "the charger's own total, and the units. Start here."
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "list_sessions",
        "description": (
            "Every charging session of the month, oldest first: times on the "
            "building's clock, energy, unit, card id, port, status and how it "
            "was assigned."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "unassigned_only": {
                    "type": "boolean",
                    "description": "Only sessions with no unit.",
                }
            },
        },
    },
    {
        "name": "get_session",
        "description": (
            "One session in full: the row as the charger exported it, duration "
            "and average power, its assignment and the findings about it."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"session_id": {"type": "string"}},
            "required": ["session_id"],
        },
    },
    {
        "name": "get_card",
        "description": (
            "Who a charging card is registered to, if anyone, and every session "
            "that carried it this month and in earlier months, with the unit it "
            "was billed to."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"card_id": {"type": "string"}},
            "required": ["card_id"],
        },
    },
    {
        "name": "get_unit_history",
        "description": (
            "How a unit usually charges, from earlier months: number of "
            "sessions, median energy, usual start hours and cards seen."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"unit_id": {"type": "string"}},
            "required": ["unit_id"],
        },
    },
    {
        "name": "simulate",
        "description": (
            "Apply proposed actions to a copy of the month and run the rules "
            "again. Nothing is changed. Returns which findings go away, which "
            "appear, whether the month could close, and what the charger's total "
            "says afterwards. Actions: assign_unit {session_id, unit_id}, "
            "exclude_session {session_id}, record_decision {finding_id}."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "actions": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "action": {"type": "string", "enum": list(ACTIONS)},
                            "session_id": {"type": "string"},
                            "unit_id": {"type": "string"},
                            "finding_id": {"type": "string"},
                        },
                        "required": ["action"],
                    },
                }
            },
            "required": ["actions"],
        },
    },
]


def run_tool(world: ClosingWorld, name: str, arguments: Any) -> Json:
    """Dispatch one tool call. Unknown tools and bad input come back as errors."""
    args = arguments if isinstance(arguments, dict) else {}
    if name == "get_period":
        return get_period(world)
    if name == "list_sessions":
        return list_sessions(world, bool(args.get("unassigned_only", False)))
    if name == "get_session":
        return get_session(world, args.get("session_id"))
    if name == "get_card":
        return get_card(world, args.get("card_id"))
    if name == "get_unit_history":
        return get_unit_history(world, args.get("unit_id"))
    if name == "simulate":
        return simulate(world, args.get("actions"))
    return {"error": f"Unknown tool {name!r}."}
