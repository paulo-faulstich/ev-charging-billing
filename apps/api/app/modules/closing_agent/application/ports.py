from typing import Protocol
from uuid import UUID

from app.modules.closing_agent.domain.world import ClosingWorld


class ClosingWorldSource(Protocol):
    """Where the agent's snapshot of a month comes from.

    The product reads it from the database; the evaluation from a case file.
    """

    async def load(self, organization_id: UUID, period_id: UUID) -> ClosingWorld: ...
