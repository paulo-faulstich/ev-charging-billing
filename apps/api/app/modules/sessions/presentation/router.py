from collections.abc import Callable, Coroutine
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from app.modules.identity.domain.auth import OrganizationScope
from app.modules.ingestion.presentation.schemas import (
    ErrorBody,
    ErrorDetail,
    ErrorResponse,
    HttpErrorResponse,
    to_camel,
)
from app.modules.sessions.application.assign_session import AssignSession
from app.modules.sessions.application.exclude_session import (
    ExcludeSession,
    RestoreSession,
)
from app.modules.sessions.application.list_assignment_units import ListAssignmentUnits
from app.modules.sessions.application.list_sessions import ListSessions
from app.modules.sessions.application.manage_cards import (
    ListChargingCards,
    RegisterChargingCard,
    RevokeChargingCard,
)
from app.modules.sessions.domain.errors import (
    AssignmentForbidden,
    CardAlreadyRegistered,
    CardIsTheChargerSerial,
    CardNotFound,
    InvalidJustification,
    InvalidPeriod,
    SessionNotFound,
    SessionStateConflict,
    UnitNotFound,
)
from app.modules.sessions.presentation.dependencies import (
    get_assign_session,
    get_exclude_session,
    get_list_assignment_units,
    get_list_charging_cards,
    get_list_sessions,
    get_register_charging_card,
    get_restore_session,
    get_revoke_charging_card,
    manager_scope,
)
from app.modules.sessions.presentation.schemas import (
    AssignmentUnitListResponse,
    AssignmentUnitResponse,
    ChargingCardListResponse,
    ChargingCardResponse,
    RegisterChargingCardRequest,
    SessionAssignmentRequest,
    SessionAssignmentResponse,
    SessionExclusionRequest,
    SessionListResponse,
    SessionResponse,
)


class StructuredValidationRoute(APIRoute):
    def get_route_handler(
        self,
    ) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        original_handler = super().get_route_handler()

        async def route_handler(request: Request) -> Response:
            try:
                return await original_handler(request)
            except RequestValidationError as error:
                location = error.errors()[0].get("loc", ())
                field = to_camel(str(location[-1])) if location else "request"
                return validation_error(
                    code="INVALID_REQUEST",
                    message="Request validation failed.",
                    field=field,
                )

        return route_handler


router = APIRouter(
    prefix="/v1",
    tags=["sessions"],
    route_class=StructuredValidationRoute,
)

AUTH_ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    401: {
        "model": HttpErrorResponse,
        "description": "Invalid or missing bearer token.",
    },
    403: {
        "model": HttpErrorResponse,
        "description": "Organization membership and manager role required.",
    },
}


def validation_error(
    *,
    code: str,
    message: str,
    field: str,
) -> JSONResponse:
    body = ErrorResponse(
        error=ErrorBody(
            code=code,
            message=message,
            details=[ErrorDetail(field=field)],
        )
    )
    return JSONResponse(
        status_code=422,
        content=body.model_dump(by_alias=True),
    )


@router.get(
    "/sessions",
    response_model=SessionListResponse,
    response_model_by_alias=True,
    responses={
        **AUTH_ERROR_RESPONSES,
        422: {
            "model": ErrorResponse,
            "description": "Invalid session filter.",
        },
    },
)
async def list_sessions(
    scope: Annotated[OrganizationScope, Depends(manager_scope)],
    use_case: Annotated[ListSessions, Depends(get_list_sessions)],
    period: str | None = None,
    status: str | None = None,
) -> SessionListResponse | JSONResponse:
    try:
        sessions = await use_case.execute(scope, period=period, status=status)
    except InvalidPeriod:
        return validation_error(
            code="INVALID_PERIOD",
            message="Period must use YYYY-MM format.",
            field="period",
        )
    return SessionListResponse(
        items=[SessionResponse.from_view(session) for session in sessions]
    )


@router.get(
    "/assignment-units",
    response_model=AssignmentUnitListResponse,
    response_model_by_alias=True,
    responses=AUTH_ERROR_RESPONSES,
)
async def list_assignment_units(
    scope: Annotated[OrganizationScope, Depends(manager_scope)],
    use_case: Annotated[
        ListAssignmentUnits,
        Depends(get_list_assignment_units),
    ],
) -> AssignmentUnitListResponse:
    units = await use_case.execute(scope)
    return AssignmentUnitListResponse(
        items=[AssignmentUnitResponse.from_view(unit) for unit in units]
    )


@router.put(
    "/sessions/{session_id}/assignment",
    response_model=SessionAssignmentResponse,
    response_model_by_alias=True,
    responses={
        **AUTH_ERROR_RESPONSES,
        404: {
            "model": HttpErrorResponse,
            "description": "Session or assignment unit not found.",
        },
        409: {
            "model": ErrorResponse,
            "description": "The session is excluded from billing.",
        },
        422: {
            "model": ErrorResponse,
            "description": "Invalid assignment request.",
        },
    },
)
async def assign_session(
    session_id: UUID,
    request: SessionAssignmentRequest,
    scope: Annotated[OrganizationScope, Depends(manager_scope)],
    use_case: Annotated[AssignSession, Depends(get_assign_session)],
) -> SessionAssignmentResponse | JSONResponse:
    try:
        result = await use_case.execute(
            scope,
            session_id,
            request.unit_id,
            request.justification,
        )
    except AssignmentForbidden as error:
        raise HTTPException(status_code=403, detail="Manager role required.") from error
    except SessionNotFound as error:
        raise HTTPException(status_code=404, detail="Session not found.") from error
    except UnitNotFound as error:
        raise HTTPException(status_code=404, detail="Unit not found.") from error
    except SessionStateConflict as error:
        return state_conflict(error)
    except InvalidJustification as error:
        return validation_error(
            code="INVALID_JUSTIFICATION",
            message="Justification is required.",
            field=error.field,
        )
    return SessionAssignmentResponse.from_result(result)


_STATE_CONFLICT_MESSAGES = {
    "SESSION_ALREADY_EXCLUDED": (
        "The session is excluded from billing. Restore it before changing it."
    ),
    "SESSION_NOT_EXCLUDED": "The session is not excluded from billing.",
    "SESSION_ALREADY_BILLED": (
        "The session was billed when its period closed and can no longer change."
    ),
}


def state_conflict(error: SessionStateConflict) -> JSONResponse:
    body = ErrorResponse(
        error=ErrorBody(
            code=error.code,
            message=_STATE_CONFLICT_MESSAGES.get(error.code, "Conflicting state."),
            details=[],
        )
    )
    return JSONResponse(status_code=409, content=body.model_dump(by_alias=True))


EXCLUSION_RESPONSES: dict[int | str, dict[str, Any]] = {
    **AUTH_ERROR_RESPONSES,
    404: {"model": HttpErrorResponse, "description": "Session not found."},
    409: {
        "model": ErrorResponse,
        "description": "The session is not in a state that allows this change.",
    },
    422: {"model": ErrorResponse, "description": "A reason is required."},
}


async def _change_exclusion(
    change: Callable[[], Coroutine[Any, Any, Any]],
) -> SessionResponse | JSONResponse:
    try:
        view = await change()
    except AssignmentForbidden as error:
        raise HTTPException(status_code=403, detail="Manager role required.") from error
    except SessionNotFound as error:
        raise HTTPException(status_code=404, detail="Session not found.") from error
    except SessionStateConflict as error:
        return state_conflict(error)
    except InvalidJustification as error:
        return validation_error(
            code="INVALID_REASON",
            message="A reason is required.",
            field=error.field,
        )
    return SessionResponse.from_view(view)


@router.post(
    "/sessions/{session_id}/exclude",
    response_model=SessionResponse,
    response_model_by_alias=True,
    responses=EXCLUSION_RESPONSES,
)
async def exclude_session(
    session_id: UUID,
    request: SessionExclusionRequest,
    scope: Annotated[OrganizationScope, Depends(manager_scope)],
    use_case: Annotated[ExcludeSession, Depends(get_exclude_session)],
) -> SessionResponse | JSONResponse:
    """Leave a session out of billing, with a reason. Reversible until the close.

    The session keeps its row, its assignment and its findings. The opinion,
    the readiness check and the invoices skip it.
    """
    return await _change_exclusion(
        lambda: use_case.execute(scope, session_id, request.reason)
    )


@router.post(
    "/sessions/{session_id}/restore",
    response_model=SessionResponse,
    response_model_by_alias=True,
    responses=EXCLUSION_RESPONSES,
)
async def restore_session(
    session_id: UUID,
    request: SessionExclusionRequest,
    scope: Annotated[OrganizationScope, Depends(manager_scope)],
    use_case: Annotated[RestoreSession, Depends(get_restore_session)],
) -> SessionResponse | JSONResponse:
    """Bring an excluded session back into billing, with a reason."""
    return await _change_exclusion(
        lambda: use_case.execute(scope, session_id, request.reason)
    )


@router.get(
    "/charging-cards",
    response_model=ChargingCardListResponse,
    response_model_by_alias=True,
    responses=AUTH_ERROR_RESPONSES,
)
async def list_charging_cards(
    scope: Annotated[OrganizationScope, Depends(manager_scope)],
    use_case: Annotated[ListChargingCards, Depends(get_list_charging_cards)],
) -> ChargingCardListResponse:
    """Which cards the administration has registered, and for which units."""
    cards = await use_case.execute(scope)
    return ChargingCardListResponse(
        items=[ChargingCardResponse.from_view(card) for card in cards]
    )


@router.post(
    "/charging-cards",
    response_model=ChargingCardResponse,
    response_model_by_alias=True,
    status_code=201,
    responses={
        **AUTH_ERROR_RESPONSES,
        409: {
            "model": HttpErrorResponse,
            "description": "The card is already registered for a unit.",
        },
        422: {
            "model": HttpErrorResponse,
            "description": "The card id is the charger's own serial.",
        },
    },
)
async def register_charging_card(
    request: RegisterChargingCardRequest,
    scope: Annotated[OrganizationScope, Depends(manager_scope)],
    use_case: Annotated[RegisterChargingCard, Depends(get_register_charging_card)],
) -> ChargingCardResponse | JSONResponse:
    """State, once, which unit a card answers for.

    The equipment's own serial is refused: registering it would make every
    charge on the connector belong to one unit by construction, and the invoice
    would then assert an identity nobody verified.
    """
    try:
        card = await use_case.execute(
            scope, request.card_id, request.unit_id, request.label
        )
    except AssignmentForbidden as error:
        raise HTTPException(status_code=403, detail="Manager role required.") from error
    except UnitNotFound as error:
        raise HTTPException(status_code=404, detail="Unit not found.") from error
    except CardIsTheChargerSerial:
        return validation_error(
            code="CARD_IS_THE_CHARGER_SERIAL",
            message=(
                "This number is the charger's own serial, not a resident's "
                "card. Registering it would assign every session to a "
                "single unit."
            ),
            field="cardId",
        )
    except CardAlreadyRegistered:
        body = ErrorResponse(
            error=ErrorBody(
                code="CARD_ALREADY_REGISTERED",
                message="This card is already registered for a unit.",
                details=[],
            )
        )
        return JSONResponse(status_code=409, content=body.model_dump(by_alias=True))
    return ChargingCardResponse.from_view(card)


@router.delete(
    "/charging-cards/{card_pk}",
    response_model=ChargingCardResponse,
    response_model_by_alias=True,
    responses={
        **AUTH_ERROR_RESPONSES,
        404: {
            "model": HttpErrorResponse,
            "description": "Card not found in this organization.",
        },
    },
)
async def revoke_charging_card(
    card_pk: UUID,
    scope: Annotated[OrganizationScope, Depends(manager_scope)],
    use_case: Annotated[RevokeChargingCard, Depends(get_revoke_charging_card)],
) -> ChargingCardResponse:
    """Stop a card attributing, without erasing what it already attributed."""
    try:
        card = await use_case.execute(scope, card_pk)
    except AssignmentForbidden as error:
        raise HTTPException(status_code=403, detail="Manager role required.") from error
    except CardNotFound as error:
        raise HTTPException(status_code=404, detail="Card not found.") from error
    return ChargingCardResponse.from_view(card)
