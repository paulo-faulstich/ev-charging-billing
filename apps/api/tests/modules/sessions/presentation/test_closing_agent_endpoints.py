"""The closing agent end to end over HTTP, with a scripted model in place of the API.

Lives beside the session endpoints to share their seeded organization and
fixture import: two August sessions without a unit.
"""

import re
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.modules.closing_agent.application.run_agent import ModelTurn
from app.modules.closing_agent.presentation.dependencies import get_agent_model

CARD_FIXTURE = (
    "Start Time,End Time,Charging Energy(kWh),Charging Port,Card ID,Device SN\n"
    "29/08/2026 17:10:00,29/08/2026 18:10:00,7.00,1,RFID-TEST-0001,STN00DEMO0000001\n"
    "29/08/2026 18:30:00,29/08/2026 19:00:00,3.50,1,,STN00DEMO0000001\n"
)


class PlanningModel:
    """Assigns the first item's session to a unit and asks about the rest."""

    model = "scripted"

    def __init__(self, unit_id: str) -> None:
        self.unit_id = unit_id

    async def respond(self, *, messages: list[dict[str, Any]], **_: Any) -> ModelTurn:
        sessions = re.findall(r"session_id=([0-9a-f-]{36})", messages[0]["content"])
        entries: list[dict[str, Any]] = [
            {
                "code": "UNASSIGNED_ENERGY",
                "session_id": sessions[0],
                "kind": "proposal",
                "action": "assign_unit",
                "unit_id": self.unit_id,
                "explanation": "The card is registered to this unit.",
            }
        ]
        entries += [
            {
                "code": "UNASSIGNED_ENERGY",
                "session_id": session,
                "kind": "hand_back",
                "reason": "ask_manager",
                "question": "Which unit charged at 6:30 PM on August 29?",
                "explanation": "No card was presented.",
            }
            for session in sessions[1:]
        ]
        use = {
            "type": "tool_use",
            "id": "p",
            "name": "submit_plan",
            "input": {"entries": entries},
        }
        return ModelTurn([use], "tool_use", 1000, 200)


@pytest.fixture
def analysed_month(
    api_client: TestClient, auth_headers: dict[str, str]
) -> Iterator[dict[str, Any]]:
    # The first session carries a resident's card, registered after the
    # import, so the scripted assignment has a link the gate accepts.
    imported = api_client.post(
        "/v1/import-batches",
        headers=auth_headers,
        files={"file": ("sems.csv", CARD_FIXTURE.encode(), "text/csv")},
    )
    assert imported.status_code == 201
    period = api_client.post(
        "/v1/billing-periods", headers=auth_headers, json={"periodValue": "2026-08"}
    ).json()
    period_id = period.get("id") or period["period"]["id"]
    opinion = api_client.post(
        f"/v1/billing-periods/{period_id}/closing-opinion", headers=auth_headers
    )
    assert opinion.status_code in (200, 201)
    unit = api_client.get("/v1/assignment-units", headers=auth_headers).json()["items"][
        0
    ]
    registered = api_client.post(
        "/v1/charging-cards",
        headers=auth_headers,
        json={"cardId": "RFID-TEST-0001", "unitId": unit["id"], "label": "Test card"},
    )
    assert registered.status_code == 201
    app.dependency_overrides[get_agent_model] = lambda: PlanningModel(unit["id"])
    yield {"period_id": period_id, "unit": unit}
    app.dependency_overrides.pop(get_agent_model, None)


def start(api_client: TestClient, headers: dict[str, str], period_id: str) -> Any:
    return api_client.post(
        f"/v1/billing-periods/{period_id}/agent-runs", headers=headers
    )


def test_a_run_turns_the_plan_into_proposals_and_questions(
    api_client: TestClient, auth_headers: dict[str, str], analysed_month: dict[str, Any]
) -> None:
    response = start(api_client, auth_headers, analysed_month["period_id"])

    assert response.status_code == 201
    run = response.json()
    assert run["stopped"] == "submitted"
    assert run["model"] == "scripted"
    assert [item["status"] for item in run["proposals"]] == ["pending", "question"]
    assert run["proposals"][0]["unitCode"] == analysed_month["unit"]["code"]
    assert run["proposals"][0]["session"]["energyKwh"]
    latest = api_client.get(
        f"/v1/billing-periods/{analysed_month['period_id']}/agent-runs/latest",
        headers=auth_headers,
    )
    assert latest.json()["id"] == run["id"]


def test_approving_assigns_the_session_as_proposed_and_reruns_the_rules(
    api_client: TestClient, auth_headers: dict[str, str], analysed_month: dict[str, Any]
) -> None:
    run = start(api_client, auth_headers, analysed_month["period_id"]).json()
    proposal = run["proposals"][0]

    response = api_client.post(
        f"/v1/agent-proposals/{proposal['id']}/approve", headers=auth_headers, json={}
    )

    assert response.status_code == 200
    after = response.json()
    assert after["proposals"][0]["status"] == "approved"
    assert after["proposals"][0]["decidedByName"] == "Demo Manager"
    assert after["stale"] is False
    sessions = api_client.get(
        "/v1/sessions?period=2026-08", headers=auth_headers
    ).json()["items"]
    assigned = next(
        item for item in sessions if item["id"] == proposal["session"]["id"]
    )
    assert assigned["assignmentOrigin"] == "proposed"
    assert assigned["unitId"] == analysed_month["unit"]["id"]
    twice = api_client.post(
        f"/v1/agent-proposals/{proposal['id']}/approve", headers=auth_headers, json={}
    )
    assert twice.status_code == 409
    assert twice.json()["error"]["code"] == "PROPOSAL_NOT_PENDING"


def test_a_change_by_another_hand_makes_the_proposals_stale(
    api_client: TestClient, auth_headers: dict[str, str], analysed_month: dict[str, Any]
) -> None:
    run = start(api_client, auth_headers, analysed_month["period_id"]).json()
    proposal, question = run["proposals"]
    api_client.put(
        f"/v1/sessions/{question['session']['id']}/assignment",
        headers=auth_headers,
        json={
            "unitId": analysed_month["unit"]["id"],
            "justification": "Asked the resident.",
        },
    )

    response = api_client.post(
        f"/v1/agent-proposals/{proposal['id']}/approve", headers=auth_headers, json={}
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "PROPOSAL_STALE"
    latest = api_client.get(
        f"/v1/billing-periods/{analysed_month['period_id']}/agent-runs/latest",
        headers=auth_headers,
    ).json()
    assert latest["proposals"][0]["status"] == "stale"


def test_rejecting_changes_nothing_in_the_month(
    api_client: TestClient, auth_headers: dict[str, str], analysed_month: dict[str, Any]
) -> None:
    run = start(api_client, auth_headers, analysed_month["period_id"]).json()
    proposal = run["proposals"][0]

    response = api_client.post(
        f"/v1/agent-proposals/{proposal['id']}/reject",
        headers=auth_headers,
        json={"note": "That card belongs to a guest."},
    )

    assert response.json()["proposals"][0]["status"] == "rejected"
    assert (
        response.json()["proposals"][0]["decisionNote"]
        == "That card belongs to a guest."
    )
    sessions = api_client.get(
        "/v1/sessions?period=2026-08", headers=auth_headers
    ).json()["items"]
    assert all(item["unitId"] is None for item in sessions)


def test_without_a_key_the_agent_is_off(
    api_client: TestClient, auth_headers: dict[str, str], analysed_month: dict[str, Any]
) -> None:
    app.dependency_overrides[get_agent_model] = lambda: None

    response = start(api_client, auth_headers, analysed_month["period_id"])

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "AGENT_NOT_CONFIGURED"


def test_the_agent_needs_a_current_analysis(
    api_client: TestClient, auth_headers: dict[str, str], analysed_month: dict[str, Any]
) -> None:
    sessions = api_client.get(
        "/v1/sessions?period=2026-08", headers=auth_headers
    ).json()["items"]
    api_client.put(
        f"/v1/sessions/{sessions[0]['id']}/assignment",
        headers=auth_headers,
        json={"unitId": analysed_month["unit"]["id"], "justification": "Known."},
    )

    response = start(api_client, auth_headers, analysed_month["period_id"])

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "OPINION_STALE"


def test_a_resident_cannot_run_or_decide(
    api_client: TestClient,
    auth_headers: dict[str, str],
    resident_headers: dict[str, str],
    analysed_month: dict[str, Any],
) -> None:
    assert (
        start(api_client, resident_headers, analysed_month["period_id"]).status_code
        == 403
    )
