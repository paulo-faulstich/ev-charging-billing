"""Two plans with no model behind them: the floor, and the bar.

`nothing` hands every item back. It can never act wrongly and never saves the
manager any work. `rules` is what a careful engineer would write without a
model: assign by the registered card, else by the unit the card was billed to
most often; exclude the later session of every overlap; hand back the rest.
If the agent does not beat `rules`, the model is not earning its place.

Both read only the world, never the case's answers.
"""

from collections import Counter
from typing import Any

from app.modules.closing_agent.domain.world import ClosingWorld

from .loader import blocking_items
from .plan import hand_back, proposal


def nothing(world: ClosingWorld) -> dict[str, Any]:
    return {
        "entries": [
            hand_back(
                item.code,
                str(item.session_id) if item.session_id else None,
                "ask_manager",
                "No investigation: every item goes back to the manager.",
            )
            for item in blocking_items(world)
        ]
    }


def rules(world: ClosingWorld) -> dict[str, Any]:
    entries = []
    for item in blocking_items(world):
        session_id = str(item.session_id) if item.session_id else None
        if item.code == "UNASSIGNED_ENERGY":
            session = world.session(item.session_id)
            card = session.card_id if session else None
            registered = next(
                (
                    entry
                    for entry in world.cards
                    if card and entry.card_id == card and entry.revoked_at is None
                ),
                None,
            )
            if registered:
                entries.append(
                    proposal(
                        item.code,
                        session_id,
                        "assign_unit",
                        "Registered card.",
                        unit_id=str(registered.unit_id),
                    )
                )
                continue
            seen = Counter(
                past.unit_id
                for past in world.history
                if card and past.card_id == card and past.unit_id
            )
            if seen:
                unit_id, _ = seen.most_common(1)[0]
                entries.append(
                    proposal(
                        item.code,
                        session_id,
                        "assign_unit",
                        "Unit the card was billed to most often.",
                        unit_id=str(unit_id),
                    )
                )
                continue
            entries.append(
                hand_back(item.code, session_id, "ask_manager", "No card evidence.")
            )
        elif item.code == "DUPLICATE_SUSPECT":
            entries.append(
                proposal(
                    item.code,
                    session_id,
                    "exclude_session",
                    "Later session of the overlap.",
                )
            )
        else:
            entries.append(
                hand_back(
                    item.code,
                    session_id,
                    "check_with_vendor",
                    "A reading only the vendor can explain.",
                )
            )
    return {"entries": entries}


BASELINES = {"nothing": nothing, "rules": rules}
