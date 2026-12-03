"""Leaving a session out of billing and bringing it back, over HTTP."""

from conftest import OTHER_SESSION_ID, import_fixture
from fastapi.testclient import TestClient


def _first_session(client: TestClient, headers: dict[str, str]) -> dict:
    import_fixture(client, headers)
    return client.get("/v1/sessions", headers=headers).json()["items"][0]


def test_manager_excludes_a_session_with_a_reason(
    api_client: TestClient,
    auth_headers: dict[str, str],
) -> None:
    session = _first_session(api_client, auth_headers)

    response = api_client.post(
        f"/v1/sessions/{session['id']}/exclude",
        headers=auth_headers,
        json={"reason": "  Same charge imported twice  "},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "discarded"
    assert body["exclusionReason"] == "Same charge imported twice"
    assert body["excludedByName"] == "Demo Manager"
    assert body["excludedAt"] is not None

    listed = api_client.get(
        "/v1/sessions?status=discarded", headers=auth_headers
    ).json()["items"]
    assert [item["id"] for item in listed] == [session["id"]]


def test_restoring_returns_the_session_to_review_when_nobody_answers_for_it(
    api_client: TestClient,
    auth_headers: dict[str, str],
) -> None:
    session = _first_session(api_client, auth_headers)
    assert session["status"] == "pending_review"
    api_client.post(
        f"/v1/sessions/{session['id']}/exclude",
        headers=auth_headers,
        json={"reason": "Looked like a duplicate"},
    )

    response = api_client.post(
        f"/v1/sessions/{session['id']}/restore",
        headers=auth_headers,
        json={"reason": "Vendor confirmed both charges are real"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "pending_review"
    assert body["exclusionReason"] is None
    assert body["excludedAt"] is None


def test_restoring_an_assigned_session_makes_it_ready_again(
    api_client: TestClient,
    auth_headers: dict[str, str],
) -> None:
    session = _first_session(api_client, auth_headers)
    unit = api_client.get("/v1/assignment-units", headers=auth_headers).json()["items"][0]
    api_client.put(
        f"/v1/sessions/{session['id']}/assignment",
        headers=auth_headers,
        json={"unitId": unit["id"], "justification": "Card on file"},
    )
    api_client.post(
        f"/v1/sessions/{session['id']}/exclude",
        headers=auth_headers,
        json={"reason": "Duplicate"},
    )

    body = api_client.post(
        f"/v1/sessions/{session['id']}/restore",
        headers=auth_headers,
        json={"reason": "Not a duplicate after all"},
    ).json()

    assert body["status"] == "ready"
    assert body["unitId"] == unit["id"]


def test_excluding_twice_and_restoring_what_is_not_excluded_conflict(
    api_client: TestClient,
    auth_headers: dict[str, str],
) -> None:
    session = _first_session(api_client, auth_headers)

    not_excluded = api_client.post(
        f"/v1/sessions/{session['id']}/restore",
        headers=auth_headers,
        json={"reason": "Bring it back"},
    )
    api_client.post(
        f"/v1/sessions/{session['id']}/exclude",
        headers=auth_headers,
        json={"reason": "Duplicate"},
    )
    twice = api_client.post(
        f"/v1/sessions/{session['id']}/exclude",
        headers=auth_headers,
        json={"reason": "Duplicate again"},
    )

    assert not_excluded.status_code == 409
    assert not_excluded.json()["error"]["code"] == "SESSION_NOT_EXCLUDED"
    assert twice.status_code == 409
    assert twice.json()["error"]["code"] == "SESSION_ALREADY_EXCLUDED"


def test_assigning_an_excluded_session_is_refused(
    api_client: TestClient,
    auth_headers: dict[str, str],
) -> None:
    """Assigning sets the status to ready; it must not restore by the back door."""
    session = _first_session(api_client, auth_headers)
    unit = api_client.get("/v1/assignment-units", headers=auth_headers).json()["items"][0]
    api_client.post(
        f"/v1/sessions/{session['id']}/exclude",
        headers=auth_headers,
        json={"reason": "Duplicate"},
    )

    response = api_client.put(
        f"/v1/sessions/{session['id']}/assignment",
        headers=auth_headers,
        json={"unitId": unit["id"], "justification": "Card on file"},
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "SESSION_ALREADY_EXCLUDED"
    after = api_client.get(
        "/v1/sessions?status=discarded", headers=auth_headers
    ).json()["items"]
    assert [item["id"] for item in after] == [session["id"]]


def test_a_reason_is_required(
    api_client: TestClient,
    auth_headers: dict[str, str],
) -> None:
    session = _first_session(api_client, auth_headers)

    response = api_client.post(
        f"/v1/sessions/{session['id']}/exclude",
        headers=auth_headers,
        json={"reason": "   "},
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "INVALID_REASON"
    assert response.json()["error"]["details"] == [{"field": "reason"}]


def test_another_organizations_session_is_not_found(
    api_client: TestClient,
    auth_headers: dict[str, str],
) -> None:
    response = api_client.post(
        f"/v1/sessions/{OTHER_SESSION_ID}/exclude",
        headers=auth_headers,
        json={"reason": "Duplicate"},
    )

    assert response.status_code == 404


def test_a_resident_cannot_exclude_or_restore(
    api_client: TestClient,
    auth_headers: dict[str, str],
    resident_headers: dict[str, str],
) -> None:
    session = _first_session(api_client, auth_headers)

    for action in ("exclude", "restore"):
        response = api_client.post(
            f"/v1/sessions/{session['id']}/{action}",
            headers=resident_headers,
            json={"reason": "Not mine"},
        )
        assert response.status_code == 403
