"""/bookings for signed-in visitors. Everything belongs to the visitor of the session."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Path, Query, Request, status

from app.core.bff import RequestMetaDep
from app.core.db import SessionDep
from app.core.ratelimit import visitor_limiter
from app.modules.bookings.quotes import QuoteService
from app.modules.bookings.schemas import (
    BookingFilters,
    BookingIn,
    BookingOut,
    BookingPageOut,
    CancellationRequestIn,
    QuoteIn,
    QuoteOut,
)
from app.modules.bookings.service import BookingService
from app.modules.visitors.sessions import CurrentVisitorDep

router = APIRouter(prefix="/bookings", tags=["bookings"])


def quote_service(request: Request, session: SessionDep) -> QuoteService:
    return QuoteService(session, request.app.state.services.clock, visitor_limiter(request))


QuoteServiceDep = Annotated[QuoteService, Depends(quote_service)]


def booking_service(request: Request, session: SessionDep) -> BookingService:
    return BookingService(session, request.app.state.services.clock, visitor_limiter(request))


BookingServiceDep = Annotated[BookingService, Depends(booking_service)]
BookingNumberDep = Annotated[str, Path(alias="bookingNumber")]
IdempotencyKeyDep = Annotated[UUID, Header(alias="Idempotency-Key")]


@router.post("/quote", status_code=status.HTTP_201_CREATED)
async def create_quote(
    body: QuoteIn, current: CurrentVisitorDep, service: QuoteServiceDep
) -> QuoteOut:
    return await service.create(current.visitor.id, body)


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_booking(
    body: BookingIn,
    key: IdempotencyKeyDep,
    current: CurrentVisitorDep,
    service: BookingServiceDep,
) -> BookingOut:
    return await service.create(current.visitor.id, body, key)


@router.get("")
async def list_my_bookings(
    filters: Annotated[BookingFilters, Query()],
    current: CurrentVisitorDep,
    service: BookingServiceDep,
) -> BookingPageOut:
    items, total = await service.list_mine(current.visitor.id, filters)
    return BookingPageOut.model_validate(filters.meta(total) | {"items": items})


@router.get("/{bookingNumber}")
async def get_my_booking(
    booking_number: BookingNumberDep,
    current: CurrentVisitorDep,
    service: BookingServiceDep,
) -> BookingOut:
    return await service.get_mine(current.visitor.id, booking_number)


@router.post("/{bookingNumber}/cancel")
async def cancel_my_booking(
    booking_number: BookingNumberDep,
    current: CurrentVisitorDep,
    meta: RequestMetaDep,
    service: BookingServiceDep,
) -> BookingOut:
    return await service.cancel(current.visitor.id, booking_number, meta)


@router.post("/{bookingNumber}/cancellation-request")
async def request_cancellation(
    booking_number: BookingNumberDep,
    body: CancellationRequestIn,
    current: CurrentVisitorDep,
    meta: RequestMetaDep,
    service: BookingServiceDep,
) -> BookingOut:
    return await service.request_cancellation(current.visitor.id, booking_number, body, meta)
