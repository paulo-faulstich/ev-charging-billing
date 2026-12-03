"""Leaving a session out of billing, and bringing it back.

A duplicate row, or a reading with no positive energy, can otherwise only be
"decided", and a decided session is billed as measured. Excluding is the other
answer: the session stays on record with its finding, and the opinion, the
readiness check and the invoices skip it.

It is a manager act with a reason, audited, and reversible until the period
closes. Nothing here deletes a row.
"""

from collections.abc import Callable
from datetime import UTC, datetime
from uuid import UUID

from app.modules.identity.domain.auth import OrganizationRole, OrganizationScope
from app.modules.sessions.application.ports import SessionRepository
from app.modules.sessions.domain.errors import AssignmentForbidden
from app.modules.sessions.domain.models import SessionView, normalize_justification


def _require_manager(scope: OrganizationScope) -> None:
    if scope.role is not OrganizationRole.MANAGER:
        raise AssignmentForbidden


class ExcludeSession:
    def __init__(
        self,
        repository: SessionRepository,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.repository = repository
        self.clock = clock

    async def execute(
        self, scope: OrganizationScope, session_id: UUID, reason: str
    ) -> SessionView:
        _require_manager(scope)
        return await self.repository.exclude_session(
            scope, session_id, normalize_justification(reason, "reason"), self.clock()
        )


class RestoreSession:
    def __init__(
        self,
        repository: SessionRepository,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.repository = repository
        self.clock = clock

    async def execute(
        self, scope: OrganizationScope, session_id: UUID, reason: str
    ) -> SessionView:
        _require_manager(scope)
        return await self.repository.restore_session(
            scope, session_id, normalize_justification(reason, "reason"), self.clock()
        )
