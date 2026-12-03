"""What a plan must satisfy before any of it reaches the manager.

Everything here is code, and every check can be answered from the plan and the
month alone. The gate confirms that a plan is complete and that each entry is
an action the product can take on things that exist. It cannot confirm that a
proposal is right; that is what the evaluation measures.

When a plan fails, the agent is told why and may submit once more. A plan that
fails twice is dropped, and the manager sees the month as it always was.
"""

import re
from typing import Any
from uuid import UUID

from .plan import ALLOWED_ACTIONS, HAND_BACK_REASONS, blocking_items
from .world import ClosingWorld

_MONEY = re.compile(
    r"(\$|R\$|€|£)\s?\d|\b(USD|BRL|EUR)\b|\b(dollars?|reais|cents?)\b", re.IGNORECASE
)


def _uuid(value: Any) -> UUID | None:
    try:
        return UUID(str(value))
    except (TypeError, ValueError):
        return None


def _overlap_partner(world: ClosingWorld, finding_id: str | None) -> str | None:
    finding = world.finding(_uuid(finding_id))
    return finding.evidence.get("previous_session") if finding else None


def _card_links(world: ClosingWorld, card_id: str | None, unit_id: UUID) -> bool:
    """Whether anything in the data ties this card to this unit.

    A registry entry for the card on the unit, or another session that carried
    the card and ended up on the unit, in this month or an earlier one. The
    charger's own serial ties nobody to anything.
    """
    if not card_id or card_id in world.charger_serials:
        return False
    if any(c.card_id == card_id and c.unit_id == unit_id for c in world.cards):
        return True
    if any(p.card_id == card_id and p.unit_id == unit_id for p in world.history):
        return True
    return any(
        s.card_id == card_id and s.unit_id == unit_id and s.status != "discarded"
        for s in world.sessions
    )


def check_plan(world: ClosingWorld, plan: Any) -> list[str]:
    """Why this plan may not be shown. Empty when it may."""
    if not isinstance(plan, dict) or not isinstance(plan.get("entries"), list):
        return ["The plan needs an 'entries' list."]
    items = blocking_items(world)
    expected = {(item["code"], item["session_id"]): item for item in items}
    seen: dict[tuple[Any, Any], int] = {}
    problems: list[str] = []

    for index, entry in enumerate(plan["entries"]):
        where = f"entries[{index}]"
        if not isinstance(entry, dict):
            problems.append(f"{where} is not an object.")
            continue
        key = (entry.get("code"), entry.get("session_id"))
        seen[key] = seen.get(key, 0) + 1
        item = expected.get(key)
        if item is None:
            problems.append(
                f"{where} names {entry.get('code')} on session {entry.get('session_id')}, "
                "which is not one of the blocking items."
            )
            continue
        explanation = entry.get("explanation")
        if not isinstance(explanation, str) or not explanation.strip():
            problems.append(f"{where} has no explanation.")
        elif _MONEY.search(f"{explanation} {entry.get('question') or ''}"):
            problems.append(f"{where} states an amount of money.")

        kind = entry.get("kind")
        if kind == "hand_back":
            if entry.get("reason") not in HAND_BACK_REASONS:
                problems.append(f"{where} is a hand-back with no valid reason.")
            if (
                entry.get("action")
                or entry.get("unit_id")
                or entry.get("target_session_id")
            ):
                problems.append(f"{where} is a hand-back but carries an action.")
            if (
                entry.get("reason") == "ask_manager"
                and not (entry.get("question") or "").strip()
            ):
                problems.append(f"{where} asks the manager but has no question.")
            continue
        if kind != "proposal":
            problems.append(
                f"{where} has kind {kind!r}; use 'proposal' or 'hand_back'."
            )
            continue

        action = entry.get("action")
        code = str(item["code"])
        if action not in ALLOWED_ACTIONS.get(code, frozenset()):
            allowed = (
                ", ".join(sorted(ALLOWED_ACTIONS.get(code, frozenset()))) or "none"
            )
            problems.append(
                f"{where}: {action} is not allowed on {code} (allowed: {allowed})."
            )
            continue
        if entry.get("reason"):
            problems.append(f"{where} is a proposal but carries a hand-back reason.")
        target = entry.get("target_session_id") or entry.get("session_id")
        if action == "assign_unit":
            unit = world.unit(_uuid(entry.get("unit_id")))
            session = world.session(_uuid(item["session_id"]))
            if unit is None:
                problems.append(
                    f"{where}: assign_unit needs the unit_id of one of the month's units."
                )
            elif session is not None and not _card_links(
                world, session.card_id, unit.id
            ):
                problems.append(
                    f"{where}: nothing in the data ties card {session.card_id or '(none)'} "
                    f"to {unit.code}: no registration and no other session of the card "
                    "on that unit. Check the unit_id, or hand the item back."
                )
            if target != item["session_id"]:
                problems.append(
                    f"{where}: assign_unit must target the item's own session."
                )
        elif action == "exclude_session":
            session = world.session(_uuid(target))
            allowed_targets = {
                item["session_id"],
                _overlap_partner(world, item["finding_id"]),
            }
            if session is None or str(session.id) not in allowed_targets:
                problems.append(
                    f"{where}: exclude_session must target the item's session"
                    + (
                        " or the other session of the overlap."
                        if code == "DUPLICATE_SUSPECT"
                        else "."
                    )
                )
            elif session.status in ("discarded", "billed"):
                problems.append(f"{where}: that session is already {session.status}.")
        elif action == "record_decision":
            if entry.get("finding_id") not in (None, item["finding_id"]):
                problems.append(
                    f"{where}: record_decision must name the item's own finding."
                )

    for (code, session_id), count in seen.items():
        if count > 1:
            problems.append(
                f"{code} on session {session_id} has {count} entries; give exactly one."
            )
    for key, item in expected.items():
        if key not in seen:
            problems.append(
                f"No entry for {item['code']} on session {item['session_id']}. "
                "Every blocking item needs exactly one entry."
            )
    return problems
