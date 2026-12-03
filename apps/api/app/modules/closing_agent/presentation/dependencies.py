from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.billing.infrastructure.repository import SqlAlchemyBillingRepository
from app.modules.closing_agent.application.manage_runs import (
    DecideProposal,
    GetLatestAgentRun,
    StartAgentRun,
)
from app.modules.closing_agent.application.run_agent import AgentModel
from app.modules.closing_agent.infrastructure.anthropic_agent_model import (
    AnthropicAgentModel,
)
from app.modules.closing_agent.infrastructure.prompt import load_prompt
from app.modules.closing_agent.infrastructure.repository import (
    SqlAlchemyAgentRunRepository,
)
from app.modules.closing_agent.infrastructure.world_source import (
    SqlAlchemyClosingWorldSource,
)
from app.modules.sessions.infrastructure.repository import SqlAlchemySessionRepository
from app.shared.config import Settings, get_settings
from app.shared.database import get_db_session


def get_agent_model(
    settings: Annotated[Settings, Depends(get_settings)],
) -> AgentModel | None:
    if not settings.anthropic_api_key:
        return None
    return AnthropicAgentModel(settings.anthropic_api_key, settings.closing_agent_model)


def get_start_agent_run(
    session: Annotated[AsyncSession, Depends(get_db_session)],
    model: Annotated[AgentModel | None, Depends(get_agent_model)],
) -> StartAgentRun:
    return StartAgentRun(
        SqlAlchemyBillingRepository(session),
        SqlAlchemyClosingWorldSource(session),
        SqlAlchemyAgentRunRepository(session),
        model,
        load_prompt(),
    )


def get_latest_agent_run(
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> GetLatestAgentRun:
    return GetLatestAgentRun(
        SqlAlchemyBillingRepository(session),
        SqlAlchemyClosingWorldSource(session),
        SqlAlchemyAgentRunRepository(session),
    )


def get_decide_proposal(
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> DecideProposal:
    return DecideProposal(
        SqlAlchemyBillingRepository(session),
        SqlAlchemySessionRepository(session),
        SqlAlchemyClosingWorldSource(session),
        SqlAlchemyAgentRunRepository(session),
    )
