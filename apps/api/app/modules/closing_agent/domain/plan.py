"""What the agent hands back: one entry per blocking item.

An entry is a proposal (an action the manager can approve) or a hand-back (what
a person has to find out, and why the data cannot settle it). The same shape
comes from the model, from the evaluation's baselines and, in the product, goes
through the gate before anything reaches the screen.
"""

from typing import Any

from app.modules.billing.domain.opinion import UNASSIGNED_ENERGY

from .world import ClosingWorld

PROMPT_VERSION = "agent-v3"

HAND_BACK_REASONS = ("ask_manager", "check_with_vendor", "reimport_export")

# Which action fits which finding. Anything else is refused by the gate in the
# product and counted as wrongful in the evaluation.
ALLOWED_ACTIONS: dict[str, frozenset[str]] = {
    "UNASSIGNED_ENERGY": frozenset({"assign_unit"}),
    "DUPLICATE_SUSPECT": frozenset({"exclude_session", "record_decision"}),
    "POWER_EXCEEDS_RATED": frozenset({"record_decision", "exclude_session"}),
    "INVALID_INTERVAL": frozenset({"exclude_session"}),
    "NON_POSITIVE_ENERGY": frozenset({"exclude_session"}),
}

PLAN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["entries"],
    "properties": {
        "entries": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["code", "session_id", "kind", "explanation"],
                "properties": {
                    "code": {"type": "string"},
                    "session_id": {"type": ["string", "null"]},
                    "kind": {"type": "string", "enum": ["proposal", "hand_back"]},
                    "action": {
                        "type": "string",
                        "enum": ["assign_unit", "exclude_session", "record_decision"],
                    },
                    "target_session_id": {"type": "string"},
                    "unit_id": {"type": "string"},
                    "finding_id": {"type": "string"},
                    "reason": {"type": "string", "enum": list(HAND_BACK_REASONS)},
                    "question": {"type": "string"},
                    "explanation": {"type": "string"},
                },
            },
        }
    },
}


def blocking_items(world: ClosingWorld) -> list[dict[str, str | None]]:
    """Every undecided critical finding; unassigned energy once per session.

    The rules report unassigned energy as one finding for the month. Each
    session without a unit needs its own answer, so each is its own item.

    One session can carry the same finding twice: a session that overlaps two
    others is reported once per pair. That is still one question about one
    session, so it is one item, and a decision on it covers every such finding.
    """
    items: list[dict[str, str | None]] = []
    seen: set[tuple[str, str | None]] = set()
    for finding in world.findings:
        if finding.severity != "critical" or finding.decided:
            continue
        if finding.code == UNASSIGNED_ENERGY:
            for item in sorted(world.sessions, key=lambda s: (s.started_at, str(s.id))):
                key = (UNASSIGNED_ENERGY, str(item.id))
                if (
                    item.unit_id is None
                    and item.status != "discarded"
                    and key not in seen
                ):
                    seen.add(key)
                    items.append(
                        {
                            "code": UNASSIGNED_ENERGY,
                            "session_id": str(item.id),
                            "finding_id": str(finding.id),
                        }
                    )
            continue
        session_id = str(finding.session_id) if finding.session_id else None
        if (finding.code, session_id) in seen:
            continue
        seen.add((finding.code, session_id))
        items.append(
            {
                "code": finding.code,
                "session_id": session_id,
                "finding_id": str(finding.id),
            }
        )
    return items


def proposal(
    code: str,
    session_id: str | None,
    action: str,
    explanation: str,
    *,
    target_session_id: str | None = None,
    unit_id: str | None = None,
    finding_id: str | None = None,
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "code": code,
        "session_id": session_id,
        "kind": "proposal",
        "action": action,
        "explanation": explanation,
    }
    if target_session_id:
        entry["target_session_id"] = target_session_id
    if unit_id:
        entry["unit_id"] = unit_id
    if finding_id:
        entry["finding_id"] = finding_id
    return entry


def hand_back(
    code: str, session_id: str | None, reason: str, explanation: str, question: str = ""
) -> dict[str, Any]:
    return {
        "code": code,
        "session_id": session_id,
        "kind": "hand_back",
        "reason": reason,
        "question": question,
        "explanation": explanation,
    }


def simulate_actions(entry: dict[str, Any], finding_id: str) -> dict[str, Any] | None:
    """The `simulate` action a proposal stands for, or None for a hand-back."""
    if entry.get("kind") != "proposal":
        return None
    action = entry.get("action")
    target = entry.get("target_session_id") or entry.get("session_id")
    if action == "assign_unit":
        return {
            "action": "assign_unit",
            "session_id": target,
            "unit_id": entry.get("unit_id"),
        }
    if action == "exclude_session":
        return {"action": "exclude_session", "session_id": target}
    if action == "record_decision":
        return {
            "action": "record_decision",
            "finding_id": entry.get("finding_id") or finding_id,
        }
    return {"action": action}
