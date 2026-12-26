"""/payments: starting one is for the visitor who made the booking."""

from typing import Annotated

from fastapi import APIRouter, Depends, Request, status

from app.core.db import SessionDep
from app.core.ratelimit import visitor_limiter
from app.modules.bookings.payments import PaymentService
from app.modules.bookings.router import IdempotencyKeyDep
from app.modules.bookings.schemas import PaymentIn, PaymentStartOut
from app.modules.visitors.sessions import CurrentVisitorDep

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
