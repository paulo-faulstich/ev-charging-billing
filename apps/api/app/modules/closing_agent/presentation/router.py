"""The closing agent over HTTP: start a run, read it, decide each proposal."""

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse

from app.modules.billing.domain.errors import (
    BillingForbidden,
    OpinionRequired,
    OpinionStale,
    PeriodNotFound,
)
from app.modules.closing_agent.application.manage_runs import (
    DecideProposal,
    GetLatestAgentRun,
    StartAgentRun,
)
from app.modules.closing_agent.domain.errors import (
    AgentNotConfigured,
    DecisionNoteRequired,
    PeriodNotOpen,
    ProposalNotFound,
    ProposalNotPending,
    ProposalStale,
)
from app.modules.closing_agent.presentation.dependencies import (
    get_decide_proposal,
    get_latest_agent_run,
    get_start_agent_run,
)
from app.modules.closing_agent.presentation.schemas import (
    AgentRunResponse,
    ProposalDecisionRequest,
)
from app.modules.identity.domain.auth import OrganizationScope
from app.modules.ingestion.presentation.schemas import (
    ErrorBody,
    ErrorResponse,
    HttpErrorResponse,
)
from app.modules.sessions.domain.errors import SessionStateConflict
from app.modules.sessions.presentation.dependencies import manager_scope

router = APIRouter(prefix="/v1", tags=["closing-agent"])


def _error(status: int, code: str, message: str) -> JSONResponse:
    body = ErrorResponse(error=ErrorBody(code=code, message=message, details=[]))
    return JSONResponse(status_code=status, content=body.model_dump(by_alias=True))


COMMON: dict[int | str, dict[str, Any]] = {
    401: {
        "model": HttpErrorResponse,
        "description": "Invalid or missing bearer token.",
    },
    403: {"model": HttpErrorResponse, "description": "Manager role required."},
    404: {"model": ErrorResponse, "description": "Not found in this organization."},
}


@router.post(
    "/billing-periods/{period_id}/agent-runs",
    response_model=AgentRunResponse,
    response_model_by_alias=True,
    status_code=201,
    responses={
        **COMMON,
        409: {
            "model": ErrorResponse,
            "description": "The month is closed, or its analysis is missing or out of date.",
        },
        503: {
            "model": ErrorResponse,
            "description": "No language model is configured.",
        },
    },
)
async def start_agent_run(
    period_id: UUID,
    scope: Annotated[OrganizationScope, Depends(manager_scope)],
    use_case: Annotated[StartAgentRun, Depends(get_start_agent_run)],
) -> AgentRunResponse | JSONResponse:
    """Ask the agent to investigate what blocks the month and propose a plan.

    Nothing is changed. Every proposal waits for the manager's approval.
    """
    try:
        view = await use_case.execute(scope, period_id)
    except BillingForbidden as error:
        raise HTTPException(status_code=403, detail="Manager role required.") from error
    except PeriodNotFound:
        return _error(404, "PERIOD_NOT_FOUND", "Period not found.")
    except AgentNotConfigured:
        return _error(
            503,
            "AGENT_NOT_CONFIGURED",
            "The closing agent is not enabled in this environment.",
        )
    except PeriodNotOpen:
        return _error(409, "PERIOD_NOT_OPEN", "The month is not open.")
    except OpinionRequired:
        return _error(
            409, "OPINION_REQUIRED", "Analyse the month before asking the agent."
        )
    except OpinionStale:
        return _error(
            409,
            "OPINION_STALE",
            "The month changed since the analysis. Run it again first.",
        )
    return AgentRunResponse.from_view(view)


@router.get(
    "/billing-periods/{period_id}/agent-runs/latest",
    response_model=AgentRunResponse,
    response_model_by_alias=True,
    responses=COMMON,
)
async def read_latest_agent_run(
    period_id: UUID,
    scope: Annotated[OrganizationScope, Depends(manager_scope)],
    use_case: Annotated[GetLatestAgentRun, Depends(get_latest_agent_run)],
) -> AgentRunResponse | JSONResponse:
    try:
        view = await use_case.execute(scope, period_id)
    except BillingForbidden as error:
        raise HTTPException(status_code=403, detail="Manager role required.") from error
    except PeriodNotFound:
        return _error(404, "PERIOD_NOT_FOUND", "Period not found.")
    if view is None:
        return _error(404, "RUN_NOT_FOUND", "The agent has not looked at this month.")
    return AgentRunResponse.from_view(view)


async def _decide(
    use_case: DecideProposal,
    scope: OrganizationScope,
    proposal_id: UUID,
    request: ProposalDecisionRequest,
    *,
    approve: bool,
) -> AgentRunResponse | JSONResponse:
    try:
        view = await use_case.execute(
            scope, proposal_id, approve=approve, note=request.note
        )
    except BillingForbidden as error:
        raise HTTPException(status_code=403, detail="Manager role required.") from error
    except ProposalNotFound:
        return _error(404, "PROPOSAL_NOT_FOUND", "Proposal not found.")
    except ProposalNotPending:
        return _error(
            409, "PROPOSAL_NOT_PENDING", "This entry is not waiting for a decision."
        )
    except ProposalStale:
        return _error(
            409,
            "PROPOSAL_STALE",
            "The month changed since the agent looked at it. Ask it again.",
        )
    except PeriodNotOpen:
        return _error(409, "PERIOD_NOT_OPEN", "The month is not open.")
    except SessionStateConflict as error:
        return _error(409, error.code, "The session can no longer change this way.")
    except DecisionNoteRequired:
        return _error(
            422, "NOTE_REQUIRED", "Write the reason for accepting this finding."
        )
    return AgentRunResponse.from_view(view)


DECISION_RESPONSES: dict[int | str, dict[str, Any]] = {
    **COMMON,
    409: {
        "model": ErrorResponse,
        "description": "Not pending, stale, or the month is closed.",
    },
    422: {
        "model": ErrorResponse,
        "description": "Accepting a finding needs the manager's reason.",
    },
}


@router.post(
    "/agent-proposals/{proposal_id}/approve",
    response_model=AgentRunResponse,
    response_model_by_alias=True,
    responses=DECISION_RESPONSES,
)
async def approve_agent_proposal(
    proposal_id: UUID,
    request: ProposalDecisionRequest,
    scope: Annotated[OrganizationScope, Depends(manager_scope)],
    use_case: Annotated[DecideProposal, Depends(get_decide_proposal)],
) -> AgentRunResponse | JSONResponse:
    """Apply one proposal, as the manager. Accepting a finding needs a note."""
    return await _decide(use_case, scope, proposal_id, request, approve=True)


@router.post(
    "/agent-proposals/{proposal_id}/reject",
    response_model=AgentRunResponse,
    response_model_by_alias=True,
    responses=DECISION_RESPONSES,
)
async def reject_agent_proposal(
    proposal_id: UUID,
    request: ProposalDecisionRequest,
    scope: Annotated[OrganizationScope, Depends(manager_scope)],
    use_case: Annotated[DecideProposal, Depends(get_decide_proposal)],
) -> AgentRunResponse | JSONResponse:
    """Turn a proposal down. Nothing changes in the month."""
    return await _decide(use_case, scope, proposal_id, request, approve=False)
