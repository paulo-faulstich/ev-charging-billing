"""Whether every number a brief states can be traced to what the model was given.

A brief that says "24.6 kWh" where the session shows 26.4 is the failure a
billing product can least afford from a language model, and it is the one a
reader cannot catch by reading. This check does not judge whether a number is
used sensibly. It establishes that it came from somewhere: the input itself, or
a derivation a careful person would make from it, such as a total, a
difference, a duration, an average power or a ratio inside one finding.

It errs towards refusing. A refused brief costs one retry and, at worst, leaves
the manager with the opinion alone; an invented figure on a billing screen
costs trust in every other number on it.
"""

import re
from collections.abc import Iterable
from datetime import datetime
from decimal import Decimal, InvalidOperation
from itertools import combinations, permutations
from typing import Any

_NUMBER = re.compile(r"(?<![\w.])-?\d+(?:\.\d+)?(?![\w]|\.\d)")
_UUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b")
_SHORT_ID = re.compile(r"\b(?=[0-9a-f]*[a-f])(?=[0-9a-f]*\d)[0-9a-f]{8}\b")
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
_WORD = re.compile(rf"\b({'|'.join(_WORDS)})\b", re.IGNORECASE)


def _decimal(value: Any) -> Decimal | None:
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def numbers_in(text: str, labels: Iterable[str] = ()) -> list[str]:
    """Numeric literals in prose, without the digits of labels, ids and dates."""
    for label in sorted(labels, key=len, reverse=True):
        text = text.replace(label, " ")
    for pattern in (_UUID, _SHORT_ID, _DATE, _CLOCK, _HOUR):
        text = pattern.sub(" ", text)
    text = _WORD.sub(lambda match: str(_WORDS[match.group(1).lower()]), text)
    return _NUMBER.findall(text.replace(",", ""))


def _spans(seconds: int) -> list[Decimal | int]:
    """A length of time in the forms a person would write it."""
    minutes = round(seconds / 60)
    return [
        Decimal(seconds) / Decimal(3600),
        Decimal(round(seconds / 1800)) / 2,
        seconds // 3600,
        seconds % 3600 // 60,
        seconds % 60,
        seconds // 60,
        seconds,
        minutes,
        minutes // 60,
        minutes % 60,
    ]


def grounded_values(context: dict[str, Any], payload: dict[str, Any]) -> set[Decimal]:
    """Every number this brief may state about this context."""
    sessions = context["sessions"]
    labels = {item["unit"] for item in sessions if item["unit"]}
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
            for token in numbers_in(str(text), labels):
                add(token)
        evidence = [
            number
            for number in map(_decimal, finding["evidence"].values())
            if number is not None
        ]
        energies.update(evidence)
        # A ratio of two figures from one finding is a reading of that finding.
        # Ratios across findings are not offered, or almost any small number
        # would pass.
        for numerator, denominator in permutations([*evidence, rated], 2):
            if denominator:
                add(numerator / denominator)
        if finding["decision"]:
            for token in numbers_in(str(finding["decision"]["note"]), labels):
                add(token)

    energy_of = {item["session_id"]: Decimal(item["energy_kwh"]) for item in sessions}
    by_unit: dict[str | None, list[Decimal]] = {}
    spans = []
    for item in sessions:
        energy = energy_of[item["session_id"]]
        energies.add(energy)
        by_unit.setdefault(item["unit"], []).append(energy)
        started = datetime.fromisoformat(item["started_at"])
        ended = datetime.fromisoformat(item["ended_at"])
        spans.append((started, ended))
        seconds = int((ended - started).total_seconds())
        if seconds > 0:
            for value in _spans(seconds):
                add(value)
            add(energy / (Decimal(seconds) / Decimal(3600)))
    for (start_a, end_a), (start_b, end_b) in combinations(spans, 2):
        overlap = int((min(end_a, end_b) - max(start_a, start_b)).total_seconds())
        if overlap > 0:
            for value in _spans(overlap):
                add(value)
    for unit_energies in by_unit.values():
        energies.add(sum(unit_energies, Decimal(0)))
    energies.add(sum(energy_of.values(), Decimal(0)))

    # What one issue adds up to: all the sessions it cites, and each unit's
    # share of them. "Together the three sessions come to 33.10 kWh."
    unit_of = {item["session_id"]: item["unit"] for item in sessions}
    for issue in payload.get("issues", []):
        cited = [sid for sid in issue.get("session_ids", []) if sid in energy_of]
        energies.add(sum((energy_of[sid] for sid in cited), Decimal(0)))
        for unit in {unit_of[sid] for sid in cited}:
            energies.add(
                sum(
                    (energy_of[sid] for sid in cited if unit_of[sid] == unit),
                    Decimal(0),
                )
            )

    for value in energies:
        add(value)
    for low, high in combinations(sorted(energies), 2):
        add(low + high)
        add(high - low)

    largest_count = max(len(sessions), len(context["findings"]), len(by_unit))
    for count in range(largest_count + 1):
        add(count)
    return values


def _is_grounded(token: str, values: set[Decimal]) -> bool:
    number = Decimal(token)
    places = -int(number.as_tuple().exponent) if "." in token else 0
    quantum = Decimal(1).scaleb(-places)
    return any(value.quantize(quantum) == number or value == number for value in values)


def ungrounded_numbers(payload: dict[str, Any], context: dict[str, Any]) -> list[str]:
    """The numbers in the brief's prose that trace back to nothing."""
    labels = {item["unit"] for item in context["sessions"] if item["unit"]}
    text = "\n".join(
        [
            str(payload.get("headline", "")),
            *(str(issue.get("explanation", "")) for issue in payload.get("issues", [])),
            *(
                str(issue.get("next_step_detail", ""))
                for issue in payload.get("issues", [])
            ),
            *(str(item) for item in payload.get("not_assessed", [])),
        ]
    )
    values = grounded_values(context, payload)
    return sorted(
        {token for token in numbers_in(text, labels) if not _is_grounded(token, values)}
    )
