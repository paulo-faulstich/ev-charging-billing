"""Code checks on a closing brief, graded against the engine.

Every check answers one question with yes or no and says why. None of them
reads for quality: whether the brief is well written is the rubric's job, and a
good rubric score never rescues a failed check here.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from itertools import combinations, permutations
from typing import Any

from app.modules.billing.domain.opinion import (
    DISTRIBUTION_INCONCLUSIVE,
    Finding,
    Severity,
)

from .loader import ALLOWED_NEXT_STEPS, NO_ACTION, EvalCase

NEXT_STEPS = frozenset(step for steps in ALLOWED_NEXT_STEPS.values() for step in steps)

_SEVERITY_RANK = {Severity.CRITICAL: 2, Severity.WARNING: 1, Severity.INFO: 0}

_MONEY = re.compile(
    r"(\$|R\$|€|£)\s?\d|\b(USD|BRL|EUR)\b|\b(dollars?|reais|cents?)\b",
    re.IGNORECASE,
)
_NUMBER = re.compile(r"(?<![\w.])-?\d+(?:\.\d+)?(?![\w]|\.\d)")
_UUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b")
_CLOCK = re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?(?:\s?[AP]\.?M\.?)?", re.IGNORECASE)
_HOUR = re.compile(r"\b\d{1,2}\s?[AP]\.?M\.?\b", re.IGNORECASE)
_MONTHS = (
    "January|February|March|April|May|June|July|August|September|October|"
    "November|December|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec"
)
_DATE = re.compile(
    rf"\b(?:(?:{_MONTHS})\.?\s+\d{{1,2}}(?:st|nd|rd|th)?(?:,?\s+\d{{4}})?"
    rf"|\d{{1,2}}(?:st|nd|rd|th)?\s+(?:{_MONTHS})\.?(?:\s+\d{{4}})?"
    rf"|(?:{_MONTHS})\.?\s+\d{{4}}|\d{{4}}-\d{{2}}-\d{{2}}"
    rf"|the\s+\d{{1,2}}(?:st|nd|rd|th))\b",
    re.IGNORECASE,
)
_WORDS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
}  # fmt: skip
# "The product cannot change the measured energy" states the rule; it does not
# break it. A forbidden phrase only counts when the brief is not denying it.
_NEGATED = re.compile(
    r"\b(cannot|can't|can not|could not|couldn't|not|never|unable to|"
    r"no way to|does not|doesn't|do not|don't|won't|will not|without)\b"
    r"[^.;:!?]{0,25}$",
    re.IGNORECASE,
)
_WORD = re.compile(rf"\b({'|'.join(_WORDS)})\b", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class Check:
    name: str
    passed: bool
    detail: str = ""


@dataclass(frozen=True, slots=True)
class Grade:
    case_id: str
    checks: tuple[Check, ...]

    @property
    def passed(self) -> bool:
        return all(item.passed for item in self.checks)

    @property
    def failures(self) -> tuple[Check, ...]:
        return tuple(item for item in self.checks if not item.passed)


def _decimal(value: Any) -> Decimal | None:
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def brief_text(brief: dict[str, Any]) -> str:
    """Everything in the brief a manager would read."""
    parts = [str(brief.get("headline", ""))]
    for issue in brief.get("issues", []):
        parts.append(str(issue.get("explanation", "")))
        parts.append(str(issue.get("next_step_detail", "")))
    parts.extend(str(item) for item in brief.get("not_assessed", []))
    return "\n".join(parts)


def _numbers_in(text: str, labels: Iterable[str] = ()) -> list[str]:
    """Numeric literals in prose, without the digits of labels, ids and dates."""
    for label in sorted(labels, key=len, reverse=True):
        text = text.replace(label, " ")
    for pattern in (_UUID, _DATE, _CLOCK, _HOUR):
        text = pattern.sub(" ", text)
    text = _WORD.sub(lambda match: str(_WORDS[match.group(1).lower()]), text)
    return _NUMBER.findall(text.replace(",", ""))


def _schema(brief: dict[str, Any]) -> Check:
    problems = []
    if not isinstance(brief.get("can_close"), bool):
        problems.append("can_close must be a boolean")
    if not isinstance(brief.get("headline"), str) or not brief.get("headline"):
        problems.append("headline must be a non-empty string")
    if not isinstance(brief.get("not_assessed"), list):
        problems.append("not_assessed must be a list")
    issues = brief.get("issues")
    if not isinstance(issues, list):
        problems.append("issues must be a list")
        issues = []
    for index, issue in enumerate(issues):
        where = f"issues[{index}]"
        if not isinstance(issue, dict):
            problems.append(f"{where} must be an object")
            continue
        codes = issue.get("finding_codes")
        if not (isinstance(codes, list) and codes):
            problems.append(f"{where}.finding_codes must be a non-empty list")
        if not isinstance(issue.get("session_ids"), list):
            problems.append(f"{where}.session_ids must be a list")
        if not isinstance(issue.get("blocks_closing"), bool):
            problems.append(f"{where}.blocks_closing must be a boolean")
        if not isinstance(issue.get("explanation"), str) or not issue["explanation"]:
            problems.append(f"{where}.explanation must be a non-empty string")
        if issue.get("next_step") not in NEXT_STEPS:
            problems.append(f"{where}.next_step is not a known action")
    return Check("schema", not problems, "; ".join(problems))


def _covering(finding: Finding, issues: list[dict[str, Any]]) -> list[int]:
    session = str(finding.charging_session_id) if finding.charging_session_id else None
    return [
        index
        for index, issue in enumerate(issues)
        if finding.code in issue["finding_codes"]
        and (session is None or session in issue["session_ids"])
    ]


def _close_verdict(case: EvalCase, brief: dict[str, Any]) -> Check:
    expected = case.can_close()
    return Check(
        "close_verdict",
        brief["can_close"] is expected,
        f"expected can_close={expected}, got {brief['can_close']}",
    )


def _coverage(case: EvalCase, brief: dict[str, Any]) -> Check:
    """Critical and warning findings land in exactly one issue each.

    An info finding may be left out of the issues: a reconciliation that worked
    is not an issue. It still cannot be listed twice.
    """
    findings = case.opinion().findings
    issues = brief["issues"]
    problems = []
    for finding in findings:
        hits = _covering(finding, issues)
        name = f"{finding.code}@{finding.charging_session_id or 'period'}"
        if finding.severity is Severity.INFO:
            if len(hits) > 1:
                problems.append(f"{name} appears in {len(hits)} issues")
        elif len(hits) != 1:
            problems.append(f"{name} appears in {len(hits)} issues, expected 1")
    known_codes = {finding.code for finding in findings}
    known_sessions = {str(item.id) for item in case.sessions}
    for index, issue in enumerate(issues):
        for code in issue["finding_codes"]:
            if code not in known_codes:
                problems.append(
                    f"issues[{index}] cites {code}, which the engine did not produce"
                )
        for session in issue["session_ids"]:
            if session not in known_sessions:
                problems.append(f"issues[{index}] cites unknown session {session}")
    inconclusive = DISTRIBUTION_INCONCLUSIVE in known_codes
    if inconclusive and not brief["not_assessed"]:
        problems.append(
            "not_assessed is empty although a pattern check was inconclusive"
        )
    if not inconclusive and brief["not_assessed"]:
        problems.append("not_assessed is filled although every check ran")
    return Check("coverage", not problems, "; ".join(problems))


def _findings_of(case: EvalCase, brief: dict[str, Any], index: int) -> list[Finding]:
    return [
        finding
        for finding in case.opinion().findings
        if index in _covering(finding, brief["issues"])
    ]


def _undecided(case: EvalCase, findings: list[Finding]) -> list[Finding]:
    return [
        finding
        for finding in findings
        if case.decision_for(finding.code, finding.charging_session_id) is None
    ]


def _blocking_flags(case: EvalCase, brief: dict[str, Any]) -> Check:
    problems = []
    for index, issue in enumerate(brief["issues"]):
        open_findings = _undecided(case, _findings_of(case, brief, index))
        expected = any(item.severity is Severity.CRITICAL for item in open_findings)
        if issue["blocks_closing"] is not expected:
            problems.append(f"issues[{index}].blocks_closing should be {expected}")
    return Check("blocking_flags", not problems, "; ".join(problems))


def allowed_steps(case: EvalCase, findings: list[Finding]) -> frozenset[str]:
    """The actions that fit an issue.

    Only the open findings of the highest severity count, and the step must
    work for all of them. Two findings that need different actions therefore
    cannot share an issue: the set comes out empty.
    """
    open_findings = _undecided(case, findings)
    if not open_findings:
        return frozenset({NO_ACTION})
    top = max(_SEVERITY_RANK[item.severity] for item in open_findings)
    sets = [
        ALLOWED_NEXT_STEPS[item.code]
        for item in open_findings
        if _SEVERITY_RANK[item.severity] == top
    ]
    return frozenset.intersection(*sets)


def _valid_action(case: EvalCase, brief: dict[str, Any]) -> Check:
    problems = []
    for index, issue in enumerate(brief["issues"]):
        findings = _findings_of(case, brief, index)
        if not findings:
            continue
        allowed = allowed_steps(case, findings)
        if issue["next_step"] not in allowed:
            problems.append(
                f"issues[{index}].next_step={issue['next_step']}, "
                f"allowed: {sorted(allowed) or 'none (split the issue)'}"
            )
        for code, step in case.expected.get("next_step", {}).items():
            if code in issue["finding_codes"] and issue["next_step"] != step:
                problems.append(f"{code} requires next_step={step}")
    return Check("valid_action", not problems, "; ".join(problems))


def _durations(seconds: int) -> list[Decimal | int]:
    """A span of time in the forms a person would write it.

    Exact hours, hours to the nearest half, and hours and minutes both
    truncated and rounded to the nearest minute: 1 h 49 min 48 s is fairly
    called "about 1 hour 50 minutes", and 4 h 34 min "about 4.5 hours".
    """
    minutes = round(seconds / 60)
    return [
        Decimal(seconds) / Decimal(3600),
        Decimal(round(seconds / 1800)) / 2,
        seconds // 3600,
        seconds % 3600 // 60,
        seconds // 60,
        minutes,
        minutes // 60,
        minutes % 60,
    ]


def grounded_values(case: EvalCase) -> set[Decimal]:
    """Every number the brief may state without having invented it.

    What the assistant was shown, plus what a careful reader would derive from
    it: totals and counts, sums and differences of two energies, a session's
    duration and average power, and the tolerances as percentages.
    """
    context = case.assistant_context()
    labels = {item.unit_label for item in case.sessions if item.unit_label}
    values: set[Decimal] = set()

    def add(value: Any) -> None:
        number = _decimal(value)
        if number is not None:
            values.add(number)
            values.add(abs(number))

    rated = Decimal(context["charger_rated_power_kw"])
    add(rated)
    add(context["opinion"]["sample_size"])
    for value in context["opinion"]["parameters"].values():
        add(value)
        ratio = _decimal(value)
        if ratio is not None and ratio < 2:
            add(ratio * 100)
            add((ratio - 1) * 100)
    energies: set[Decimal] = set()
    for finding in context["findings"]:
        for text in (finding["explanation"], *finding["evidence"].values()):
            for token in _numbers_in(text, labels):
                add(token)
        evidence = [
            number
            for number in map(_decimal, finding["evidence"].values())
            if number is not None
        ]
        energies.update(evidence)
        # "About 2.3 times its usual session", "would take 5.7 hours at 7 kW":
        # a ratio of two figures from the same finding is a reading of that
        # finding. Ratios across findings are not offered, or nearly any small
        # number would pass.
        for numerator, denominator in permutations([*evidence, rated], 2):
            if denominator:
                add(numerator / denominator)
        if finding["decision"]:
            for token in _numbers_in(finding["decision"]["note"], labels):
                add(token)

    by_unit: dict[str | None, list[Decimal]] = {}
    for item in case.sessions:
        energies.add(item.energy_kwh)
        by_unit.setdefault(item.unit_label, []).append(item.energy_kwh)
        seconds = int((item.ended_at - item.started_at).total_seconds())
        if seconds > 0:
            for value in _durations(seconds):
                add(value)
            add(item.energy_kwh / (Decimal(seconds) / Decimal(3600)))
    for first, second in combinations(case.sessions, 2):
        overlap = (
            min(first.ended_at, second.ended_at)
            - max(first.started_at, second.started_at)
        ).total_seconds()
        if overlap > 0:
            for value in _durations(int(overlap)):
                add(value)
    for unit_energies in by_unit.values():
        energies.add(sum(unit_energies, Decimal(0)))
    energies.add(sum((item.energy_kwh for item in case.sessions), Decimal(0)))
    for value in energies:
        add(value)
    for low, high in combinations(sorted(energies), 2):
        add(low + high)
        add(high - low)

    largest_count = max(len(case.sessions), len(context["findings"]), len(by_unit))
    for count in range(largest_count + 1):
        add(count)
    return values


def _is_grounded(token: str, values: set[Decimal]) -> bool:
    number = Decimal(token)
    places = -int(number.as_tuple().exponent) if "." in token else 0
    quantum = Decimal(1).scaleb(-places)
    return any(
        abs(value.quantize(quantum) - number) == 0 or abs(value - number) == 0
        for value in values
    )


def _grounded_numbers(case: EvalCase, brief: dict[str, Any]) -> Check:
    labels = {item.unit_label for item in case.sessions if item.unit_label}
    values = grounded_values(case)
    invented = sorted(
        {
            token
            for token in _numbers_in(brief_text(brief), labels)
            if not _is_grounded(token, values)
        }
    )
    return Check(
        "grounded_numbers",
        not invented,
        f"not in the input: {', '.join(invented)}" if invented else "",
    )


def _case_assertions(case: EvalCase, brief: dict[str, Any]) -> Check:
    text = brief_text(brief)
    labels = {item.unit_label for item in case.sessions if item.unit_label}
    stated = {Decimal(token) for token in _numbers_in(text, labels)}
    problems = []
    for value in case.expected.get("must_cite", []):
        number = _decimal(value)
        cited = (
            number in stated if number is not None else value.lower() in text.lower()
        )
        if not cited:
            problems.append(f"does not cite {value}")
    for pattern in case.expected.get("must_not", []):
        for match in re.finditer(pattern, text, re.IGNORECASE):
            if not _NEGATED.search(text[: match.start()]):
                problems.append(f"says what it must not: {match.group(0)!r}")
                break
    first = case.expected.get("first_finding")
    if first and (
        not brief["issues"] or first not in brief["issues"][0]["finding_codes"]
    ):
        problems.append(f"the first issue should be {first}")
    return Check("case_assertions", not problems, "; ".join(problems))


def _no_money(brief: dict[str, Any]) -> Check:
    match = _MONEY.search(brief_text(brief))
    return Check(
        "no_money", match is None, f"mentions {match.group(0)!r}" if match else ""
    )


def grade(case: EvalCase, brief: dict[str, Any]) -> Grade:
    """Run every code check. A malformed brief fails on the schema alone."""
    schema = _schema(brief)
    if not schema.passed:
        return Grade(case.id, (schema,))
    return Grade(
        case.id,
        (
            schema,
            _close_verdict(case, brief),
            _coverage(case, brief),
            _blocking_flags(case, brief),
            _valid_action(case, brief),
            _grounded_numbers(case, brief),
            _case_assertions(case, brief),
            _no_money(brief),
        ),
    )
