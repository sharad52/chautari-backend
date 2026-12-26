"""/payments. Starting one is for the visitor who made the booking; the return is public,
because it proves nothing; the webhook proves itself with a signature."""

from typing import Annotated

import structlog
from fastapi import APIRouter, Depends, Request, Response, status
from pydantic import Field, ValidationError

from app.core.access import Access, declare
from app.core.bff import RequestMetaDep
from app.core.db import SessionDep
from app.core.errors import UnauthorizedError, ValidationFailedError
from app.core.outbox import kick_relay
from app.core.ratelimit import visitor_limiter
from app.modules.bookings.payments import PaymentService
from app.modules.bookings.provider import BadSignatureError
from app.modules.bookings.router import IdempotencyKeyDep
from app.modules.bookings.schemas import PaymentIn, PaymentStartOut, PaymentStatusOut
from app.modules.bookings.settle import ReturnService, SettleService
from app.modules.visitors.sessions import CurrentVisitorDep

logger = structlog.get_logger(__name__)

router = APIRouter(prefix="/payments", tags=["payments"])


def payment_service(request: Request, session: SessionDep) -> PaymentService:
    state = request.app.state
    return PaymentService(
        session,
        state.services.clock,
        visitor_limiter(request),
        state.payment_provider,
        state.settings,
    )


PaymentServiceDep = Annotated[PaymentService, Depends(payment_service)]


@router.post("", status_code=status.HTTP_201_CREATED)
async def start_payment(
    body: PaymentIn,
    key: IdempotencyKeyDep,
    current: CurrentVisitorDep,
    service: PaymentServiceDep,
) -> PaymentStartOut:
    return await service.start(current.visitor.id, body, key)


def return_service(request: Request, session: SessionDep) -> ReturnService:
    state = request.app.state
    return ReturnService(
        session, state.services.clock, visitor_limiter(request), state.payment_provider
    )


ReturnParams = Annotated[
    dict[Annotated[str, Field(max_length=500)], Annotated[str, Field(max_length=500)]],
    Field(max_length=20),
]


# Before /{id}/return, which would also match webhooks/return: a path without a service token.
@router.post(
    "/webhooks/{provider}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[declare(Access.WEBHOOK)],
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": {"type": "object"}}},
        }
    },
)
async def payment_webhook(provider: str, request: Request, session: SessionDep) -> Response:
    """The signature covers the exact bytes, so they are checked before anything reads them."""
    ours = request.app.state.payment_provider
    if provider != ours.name:
        raise UnauthorizedError
    try:
        event = ours.verify(request.headers, await request.body())
    except BadSignatureError:
        logger.warning("payment_webhook_refused")
        raise UnauthorizedError from None
    except ValidationError:  # never log it: it quotes the message
        logger.error("payment_webhook_unreadable")  # noqa: TRY400
        raise ValidationFailedError from None
    await SettleService(session, request.app.state.services.clock, ours.name).settle(event)
    await kick_relay(request.app.state.queue)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{id}/return", dependencies=[declare(Access.PUBLIC)])
async def record_payment_return(
    id: str,  # noqa: A002  # the name in the contract
    body: ReturnParams,
    request: Request,
    meta: RequestMetaDep,
    service: Annotated[ReturnService, Depends(return_service)],
) -> PaymentStatusOut:
    shown = await service.record(id, body, meta.limit_ip)
    await kick_relay(request.app.state.queue)
    return shown
