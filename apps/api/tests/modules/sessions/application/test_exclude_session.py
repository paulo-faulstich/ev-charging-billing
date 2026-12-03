from datetime import UTC, datetime
from uuid import UUID

import pytest

from app.modules.identity.domain.auth import OrganizationRole, OrganizationScope
from app.modules.sessions.application.exclude_session import (
    ExcludeSession,
    RestoreSession,
)
from app.modules.sessions.domain.errors import (
    AssignmentForbidden,
    InvalidJustification,
)
from app.modules.sessions.domain.models import (
    PENDING_REVIEW,
    READY,
    status_after_restore,
)

NOW = datetime(2026, 6, 2, 12, tzinfo=UTC)
SESSION_ID = UUID("90000000-0000-0000-0000-000000000009")


def scope(role: OrganizationRole) -> OrganizationScope:
    return OrganizationScope(
        auth_user_id=UUID("50000000-0000-0000-0000-000000000001"),
        profile_id=UUID("60000000-0000-0000-0000-000000000001"),
        organization_id=UUID("10000000-0000-0000-0000-000000000001"),
        role=role,
        unit_id=None,
    )


class Recording:
    def __init__(self) -> None:
        self.calls: list[tuple[str, UUID, str, datetime]] = []

    async def exclude_session(self, scope, session_id, reason, occurred_at):  # type: ignore[no-untyped-def]
        self.calls.append(("exclude", session_id, reason, occurred_at))
        return "excluded"

    async def restore_session(self, scope, session_id, reason, occurred_at):  # type: ignore[no-untyped-def]
        self.calls.append(("restore", session_id, reason, occurred_at))
        return "restored"


@pytest.mark.asyncio
@pytest.mark.parametrize("use_case", [ExcludeSession, RestoreSession])
async def test_only_a_manager_changes_whether_a_session_is_billed(use_case) -> None:  # type: ignore[no-untyped-def]
    repository = Recording()

    with pytest.raises(AssignmentForbidden):
        await use_case(repository, clock=lambda: NOW).execute(
            scope(OrganizationRole.RESIDENT), SESSION_ID, "Duplicate"
        )
    assert repository.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("use_case", [ExcludeSession, RestoreSession])
async def test_the_reason_is_required_and_trimmed(use_case) -> None:  # type: ignore[no-untyped-def]
    repository = Recording()
    action = use_case(repository, clock=lambda: NOW)

    with pytest.raises(InvalidJustification) as blank:
        await action.execute(scope(OrganizationRole.MANAGER), SESSION_ID, "  ")
    await action.execute(scope(OrganizationRole.MANAGER), SESSION_ID, "  Duplicate  ")

    assert blank.value.field == "reason"
    assert [call[1:] for call in repository.calls] == [(SESSION_ID, "Duplicate", NOW)]


def test_a_restored_session_goes_back_to_where_it_would_have_been() -> None:
    assert status_after_restore(assigned=True) == READY
    assert status_after_restore(assigned=False) == PENDING_REVIEW
