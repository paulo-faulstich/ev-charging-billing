"""The closing agent's tools read a month and never change it."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import NAMESPACE_URL, UUID, uuid5

from app.modules.billing.domain.opinion import (
    OpinionDataset,
    OpinionSession,
    analyze_period,
)
from app.modules.closing_agent.domain.tools import (
    get_card,
    get_period,
    get_session,
    get_unit_history,
    list_sessions,
    run_tool,
    simulate,
)
from app.modules.closing_agent.domain.world import (
    ClosingWorld,
    PastSession,
    WorldCard,
    WorldFinding,
    WorldSession,
    WorldUnit,
)


def uid(name: str) -> UUID:
    return uuid5(NAMESPACE_URL, f"test:{name}")


A101 = WorldUnit(uid("A-101"), "A-101", "Unit A-101")
A102 = WorldUnit(uid("A-102"), "A-102", "Unit A-102")


def session(
    key: str,
    start: datetime,
    kwh: str,
    *,
    unit: WorldUnit | None = A101,
    hours: float = 2,
    card: str | None = None,
    batch: str = "may.csv",
) -> WorldSession:
    return WorldSession(
        id=uid(key),
        started_at=start,
        ended_at=start + timedelta(hours=hours),
        energy_kwh=Decimal(kwh),
        status="ready" if unit else "pending_review",
        unit_id=unit.id if unit else None,
        card_id=card,
        charge_port=1,
        assignment_origin="manual" if unit else None,
        assignment_justification="Test" if unit else None,
        import_batch=batch,
        export_row={"Card ID": card, "Energy(kWh)": kwh},
    )


def world(
    sessions: list[WorldSession],
    *,
    charger_total: str | None = None,
    decided: dict[str, str] | None = None,
    cards: tuple[WorldCard, ...] = (),
    history: tuple[PastSession, ...] = (),
) -> ClosingWorld:
    """A month whose findings are whatever the real rules conclude."""
    total = Decimal(charger_total) if charger_total else None
    units = (A101, A102)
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
            nominal_power_kw=Decimal(11),
            aggregate_energy_kwh=total,
        )
    )
    decided = decided or {}
    findings = tuple(
        WorldFinding(
            id=uid(f"finding:{item.code}:{item.charging_session_id}"),
            code=item.code,
            severity=item.severity.value,
            confidence=item.confidence.value,
            explanation=item.explanation,
            evidence=dict(item.evidence),
            session_id=item.charging_session_id,
            decided_by="Manager" if item.code in decided else None,
            decision_note=decided.get(item.code),
        )
        for item in opinion.findings
    )
    return ClosingWorld(
        period="2026-05",
        status="open",
        time_zone="America/Sao_Paulo",
        rated_power_kw=Decimal(11),
        charger_total_kwh=total,
        has_tariff=True,
        has_policy=True,
        units=units,
        sessions=tuple(sessions),
        findings=findings,
        cards=cards,
        history=history,
    )


NIGHT = datetime(2026, 5, 10, 23, 0, tzinfo=UTC)


def duplicate_month(charger_total: str) -> ClosingWorld:
    return world(
        [
            session("first", NIGHT, "10"),
            session("copy", NIGHT, "10", batch="may-again.csv"),
            session("other", NIGHT + timedelta(days=3), "8", unit=A102),
        ],
        charger_total=charger_total,
    )


def finding_id(month: ClosingWorld, code: str) -> str:
    return str(next(item.id for item in month.findings if item.code == code))


def test_the_period_lists_what_blocks_and_every_finding() -> None:
    month = duplicate_month("18.1")

    result = get_period(month)

    assert result["can_close"] is False
    assert [item["code"] for item in result["blockers"]] == ["CRITICAL_FINDING"]
    assert {item["code"] for item in result["findings"]} >= {"DUPLICATE_SUSPECT"}
    assert result["charger_total_kwh"] == "18.1"
    assert {item["code"] for item in result["units"]} == {"A-101", "A-102"}


def test_times_are_on_the_buildings_clock() -> None:
    month = duplicate_month("18.1")

    rows = list_sessions(month)["sessions"]

    # 23:00 UTC is 20:00 in São Paulo: the night the manager remembers.
    assert rows[0]["started_at"].startswith("2026-05-10T20:00:00-03:00")


def test_excluding_a_true_duplicate_unblocks_the_month() -> None:
    month = duplicate_month("18.1")  # the charger saw 10 + 8, not 10 + 10 + 8

    result = simulate(
        month, [{"action": "exclude_session", "session_id": str(uid("copy"))}]
    )

    assert result["valid"] is True
    assert result["can_close_before"] is False
    assert result["can_close_after"] is True
    # The copy also made the sessions add up to more than the charger saw;
    # without it, both the overlap and the gap are gone.
    assert sorted(item["code"] for item in result["findings_gone"]) == [
        "AGGREGATE_MISMATCH",
        "DUPLICATE_SUSPECT",
    ]
    assert [item["code"] for item in result["findings_new"]] == ["AGGREGATE_RECONCILED"]
    assert result["charger_after"]["within_tolerance"] is True


def test_excluding_a_real_charge_opens_a_gap_against_the_charger() -> None:
    month = duplicate_month("28.1")  # the charger saw both: a handover

    result = simulate(
        month, [{"action": "exclude_session", "session_id": str(uid("copy"))}]
    )

    assert result["can_close_after"] is True  # the gap is a warning, not a blocker
    assert [item["code"] for item in result["findings_new"]] == ["AGGREGATE_MISMATCH"]
    assert result["charger_after"]["within_tolerance"] is False
    assert result["charger_after"]["difference_kwh"] == "10.1"


def test_a_decision_unblocks_without_touching_the_sessions() -> None:
    month = duplicate_month("28.1")

    result = simulate(
        month,
        [
            {
                "action": "record_decision",
                "finding_id": finding_id(month, "DUPLICATE_SUSPECT"),
            }
        ],
    )

    assert result["can_close_after"] is True
    assert result["findings_gone"] == []
    assert result["charger_after"]["within_tolerance"] is True


def test_assigning_the_unassigned_session_clears_the_blocker() -> None:
    month = world(
        [
            session("known", NIGHT, "10"),
            session("orphan", NIGHT + timedelta(days=2), "7", unit=None, card="04A1"),
        ]
    )

    result = simulate(
        month,
        [
            {
                "action": "assign_unit",
                "session_id": str(uid("orphan")),
                "unit_id": str(A101.id),
            }
        ],
    )

    assert result["can_close_before"] is False
    assert result["can_close_after"] is True
    assert "UNASSIGNED_ENERGY" in [item["code"] for item in result["findings_gone"]]


def test_simulating_changes_nothing() -> None:
    month = duplicate_month("18.1")
    before = json.dumps(get_period(month), sort_keys=True)

    simulate(month, [{"action": "exclude_session", "session_id": str(uid("copy"))}])

    assert json.dumps(get_period(month), sort_keys=True) == before


def test_an_impossible_action_is_refused_with_a_reason() -> None:
    month = duplicate_month("18.1")
    excluded = replace(
        month,
        sessions=tuple(
            replace(item, status="discarded") if item.id == uid("copy") else item
            for item in month.sessions
        ),
    )

    unknown = simulate(
        month, [{"action": "edit_energy", "session_id": str(uid("copy"))}]
    )
    missing = simulate(
        month, [{"action": "exclude_session", "session_id": str(uid("nope"))}]
    )
    twice = simulate(
        excluded, [{"action": "exclude_session", "session_id": str(uid("copy"))}]
    )
    bad_unit = simulate(
        month,
        [{"action": "assign_unit", "session_id": str(uid("first")), "unit_id": "x"}],
    )

    assert unknown["valid"] is False and "unknown action" in unknown["errors"][0]
    assert "no session" in missing["errors"][0]
    assert "already excluded" in twice["errors"][0]
    assert "no unit" in bad_unit["errors"][0]
    assert "error" in simulate(month, [])


def test_a_card_shows_its_owner_and_where_it_was_billed_before() -> None:
    month = world(
        [session("orphan", NIGHT, "7", unit=None, card="04A1")],
        cards=(
            WorldCard("04A1", A102.id, "Blue tag", NIGHT - timedelta(days=90), None),
        ),
        history=tuple(
            PastSession(
                "2026-04",
                NIGHT - timedelta(days=30 - day),
                Decimal(6),
                A102.id,
                "04A1",
                "card",
            )
            for day in range(3)
        ),
    )

    result = get_card(month, " 04A1 ")

    assert result["registered"]["unit"] == "A-102"
    assert result["units_billed_earlier"] == {"A-102": 3}
    assert [item["session_id"] for item in result["this_period"]] == [
        str(uid("orphan"))
    ]
    assert get_card(month, "")["error"]


def test_the_chargers_own_serial_is_not_a_card() -> None:
    month = replace(
        world([session("orphan", NIGHT, "7", unit=None, card="EVC7K0DEMO000001")]),
        charger_serials=("EVC7K0DEMO000001",),
    )

    result = get_card(month, "EVC7K0DEMO000001")

    assert result["is_charger_serial"] is True
    assert "identifies nobody" in result["note"]


def test_a_unit_history_summarises_how_it_charges() -> None:
    month = world(
        [session("now", NIGHT, "9")],
        history=tuple(
            PastSession(
                "2026-04",
                NIGHT - timedelta(days=30 - day),
                Decimal(kwh),
                A101.id,
                "77",
                "manual",
            )
            for day, kwh in enumerate(["8", "10", "12"])
        ),
    )

    result = get_unit_history(month, str(A101.id))

    assert result["earlier_sessions"] == 3
    assert result["median_kwh"] == "10"
    assert result["usual_start_hours"] == [20]
    assert result["cards_seen"] == ["77"]
    assert result["this_period_kwh"] == "9"
    assert get_unit_history(month, "not-a-unit")["error"]


def test_a_session_comes_with_its_export_row_and_findings() -> None:
    month = duplicate_month("18.1")

    result = get_session(month, str(uid("copy")))

    assert result["import_batch"] == "may-again.csv"
    assert result["export_row"]["Energy(kWh)"] == "10"
    assert result["average_power_kw"] == "5.00"
    assert [item["code"] for item in result["findings"]] == ["DUPLICATE_SUSPECT"]
    assert get_session(month, "nope")["error"]


def test_no_tool_ever_returns_money() -> None:
    month = duplicate_month("18.1")
    outputs = [
        run_tool(month, "get_period", {}),
        run_tool(month, "list_sessions", {}),
        run_tool(month, "get_session", {"session_id": str(uid("first"))}),
        run_tool(month, "get_card", {"card_id": "04A1"}),
        run_tool(month, "get_unit_history", {"unit_id": str(A101.id)}),
        run_tool(
            month,
            "simulate",
            {
                "actions": [
                    {"action": "exclude_session", "session_id": str(uid("copy"))}
                ]
            },
        ),
    ]
    text = json.dumps(outputs).lower()

    assert "$" not in text
    assert "cents" not in text
    assert "tariff" not in text
    assert run_tool(month, "close_period", {})["error"]
