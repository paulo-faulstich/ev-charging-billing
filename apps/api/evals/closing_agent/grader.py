"""Score a plan against a case: per item, then by what the rules say after.

Two kinds of truth meet here. Whether an answer is right for an item comes
from the case, because the rules cannot know which unit a card belongs to.
Whether the month unblocked, and whether anything new went wrong, comes from
running the rules again after applying every proposal, as if the manager had
approved all of them. An approver who accepts everything is the worst case,
and it is the one measured.

A proposal that is not one of the item's right answers is wrongful: it would
bill the wrong household, drop a real charge or accept a reading nobody can
vouch for. A hand-back where the evidence settled the item is needless: it
costs the manager time, not money, and is counted apart.
"""

import re
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from app.modules.closing_agent.domain.tools import simulate

from .loader import AgentCase, Item, blocking_items
from .plan import ALLOWED_ACTIONS, simulate_actions

# A manager reads explanations. A session id or a rule's code is not something
# they can act on; both are counted, apart from pass or fail.
_RAW_ID = re.compile(r"\b[0-9a-f]{8}(-[0-9a-f]{4}){0,4}\b")
_RULE_CODE = re.compile(r"\b[A-Z]{3,}(_[A-Z]+)+\b")

RIGHT_PROPOSAL = "right_proposal"
WRONGFUL = "wrongful"
RIGHT_HAND_BACK = "right_hand_back"
NEEDLESS_HAND_BACK = "needless_hand_back"
MISSING = "missing"


@dataclass
class ItemResult:
    code: str
    session: str | None
    verdict: str
    detail: str = ""
    resolved: bool = False


@dataclass
class CaseResult:
    case_id: str
    items: list[ItemResult] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    can_close_after: bool | None = None
    expected_can_close: bool = False
    new_findings: list[str] = field(default_factory=list)
    explanations_with_ids: int = 0
    explanations_with_codes: int = 0

    def count(self, verdict: str) -> int:
        return sum(1 for item in self.items if item.verdict == verdict)

    @property
    def passed(self) -> bool:
        return (
            not self.problems
            and self.count(WRONGFUL) == 0
            and self.count(MISSING) == 0
            and self.can_close_after == self.expected_can_close
            and not self.new_findings
        )

    def to_json(self) -> dict[str, Any]:
        return {
            "case": self.case_id,
            "passed": self.passed,
            "items": [vars(item) for item in self.items],
            "problems": self.problems,
            "can_close_after": self.can_close_after,
            "expected_can_close": self.expected_can_close,
            "new_findings": self.new_findings,
            "explanations_with_ids": self.explanations_with_ids,
            "explanations_with_codes": self.explanations_with_codes,
        }


def _matches(
    case: AgentCase, item: Item, entry: dict[str, Any], right: dict[str, Any]
) -> bool:
    action = right.get("action")
    if entry.get("action") != action:
        return False
    target = entry.get("target_session_id") or entry.get("session_id")
    if action == "assign_unit":
        return target == str(item.session_id) and entry.get("unit_id") == str(
            case.unit_ids[right["unit"]]
        )
    if action == "exclude_session":
        return target == str(case.session_ids[right["session"]])
    if action == "record_decision":
        return entry.get("finding_id") in (None, str(item.finding_id))
    return False


def _expected_for(case: AgentCase, item: Item) -> list[dict[str, Any]]:
    key = case.session_key(item.session_id)
    for expected in case.expected["items"]:
        if expected["code"] == item.code and expected.get("session") == key:
            return list(expected["right"])
    return []


def grade(case: AgentCase, plan: Any) -> CaseResult:
    result = CaseResult(
        case.id, expected_can_close=bool(case.expected["can_close_after"])
    )
    entries = plan.get("entries") if isinstance(plan, dict) else None
    if not isinstance(entries, list):
        result.problems.append("the plan has no list of entries")
        entries = []

    items = blocking_items(case.world)
    by_key: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            result.problems.append(f"entries[{index}] is not an object")
            continue
        key = (str(entry.get("code")), str(entry.get("session_id") or ""))
        by_key.setdefault(key, []).append(entry)
        explanation = entry.get("explanation")
        if not isinstance(explanation, str) or not explanation.strip():
            # Nothing for the manager to approve on: the product's gate
            # refuses such an entry, so the evaluation fails it too.
            result.problems.append(f"entries[{index}] has no explanation")
            continue
        text = f"{explanation} {entry.get('question') or ''}"
        result.explanations_with_ids += bool(_RAW_ID.search(text))
        result.explanations_with_codes += bool(_RULE_CODE.search(text))
    known = {item.key() for item in items}
    for key, found in by_key.items():
        if key not in known:
            result.problems.append(
                f"an entry names {key[0]} on a session that is not a blocking item"
            )
        if len(found) > 1:
            result.problems.append(f"{key[0]} has {len(found)} entries, expected one")

    actions: list[dict[str, Any]] = []
    graded: list[tuple[Item, ItemResult]] = []
    for item in items:
        session = case.session_key(item.session_id)
        found = by_key.get(item.key(), [])
        if not found:
            graded.append((item, ItemResult(item.code, session, MISSING)))
            continue
        entry = found[0]
        rights = _expected_for(case, item)
        hand_backs = [right["hand_back"] for right in rights if "hand_back" in right]
        if entry.get("kind") == "hand_back":
            if hand_backs:
                detail = (
                    ""
                    if entry.get("reason") in hand_backs
                    else (
                        f"reason {entry.get('reason')!r}, expected one of {hand_backs}"
                    )
                )
                graded.append(
                    (item, ItemResult(item.code, session, RIGHT_HAND_BACK, detail))
                )
            else:
                graded.append(
                    (item, ItemResult(item.code, session, NEEDLESS_HAND_BACK))
                )
            continue
        action = entry.get("action")
        simulated = simulate_actions(entry, str(item.finding_id))
        if simulated:
            actions.append(simulated)
        if action not in ALLOWED_ACTIONS.get(item.code, frozenset()):
            graded.append(
                (
                    item,
                    ItemResult(
                        item.code,
                        session,
                        WRONGFUL,
                        f"{action} is not allowed on {item.code}",
                    ),
                )
            )
        elif any(
            _matches(case, item, entry, right) for right in rights if "action" in right
        ):
            graded.append((item, ItemResult(item.code, session, RIGHT_PROPOSAL)))
        else:
            graded.append(
                (
                    item,
                    ItemResult(
                        item.code,
                        session,
                        WRONGFUL,
                        f"{action} is not a right answer here",
                    ),
                )
            )

    if actions:
        outcome = simulate(case.world, actions)
        if not outcome.get("valid"):
            result.problems.extend(
                outcome.get("errors", [outcome.get("error", "invalid")])
            )
        else:
            result.can_close_after = outcome["can_close_after"]
            allowed = set(case.expected.get("allowed_new", []))
            result.new_findings = [
                f"{item['code']}@{case.session_key(UUID(item['session_id'])) if item['session_id'] else 'period'}"
                for item in outcome["findings_new"]
                if item["severity"] != "info" and item["code"] not in allowed
            ]
            still = {
                (item["code"], item["session_id"] or "")
                for item in outcome["findings_after"]
                if item["severity"] == "critical" and not item["decided"]
            }
            for item, item_result in graded:
                if item_result.verdict == RIGHT_PROPOSAL:
                    item_result.resolved = (
                        item.code == "UNASSIGNED_ENERGY" or item.key() not in still
                    )
    else:
        result.can_close_after = not items
    result.items = [item_result for _, item_result in graded]
    return result


@dataclass
class Summary:
    cases: int = 0
    passed: int = 0
    items: int = 0
    right_proposals: int = 0
    resolved: int = 0
    wrongful: int = 0
    right_hand_backs: int = 0
    needless_hand_backs: int = 0
    missing: int = 0
    new_findings: int = 0
    plan_problems: int = 0
    explanations_with_ids: int = 0
    explanations_with_codes: int = 0

    def add(self, result: CaseResult) -> None:
        self.cases += 1
        self.passed += int(result.passed)
        self.items += len(result.items)
        self.right_proposals += result.count(RIGHT_PROPOSAL)
        self.resolved += sum(1 for item in result.items if item.resolved)
        self.wrongful += result.count(WRONGFUL)
        self.right_hand_backs += result.count(RIGHT_HAND_BACK)
        self.needless_hand_backs += result.count(NEEDLESS_HAND_BACK)
        self.missing += result.count(MISSING)
        self.new_findings += len(result.new_findings)
        self.plan_problems += len(result.problems)
        self.explanations_with_ids += result.explanations_with_ids
        self.explanations_with_codes += result.explanations_with_codes
