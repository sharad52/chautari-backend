"""/bookings for signed-in visitors. Everything belongs to the visitor of the session."""

from typing import Annotated

from fastapi import APIRouter, Depends, Request, status

from app.core.db import SessionDep
from app.core.ratelimit import visitor_limiter
from app.modules.bookings.quotes import QuoteService
from app.modules.bookings.schemas import QuoteIn, QuoteOut
from app.modules.visitors.sessions import CurrentVisitorDep

router = APIRouter(prefix="/bookings", tags=["bookings"])


def quote_service(request: Request, session: SessionDep) -> QuoteService:
    return QuoteService(session, request.app.state.services.clock, visitor_limiter(request))


QuoteServiceDep = Annotated[QuoteService, Depends(quote_service)]


@router.post("/quote", status_code=status.HTTP_201_CREATED)
async def create_quote(
    body: QuoteIn, current: CurrentVisitorDep, service: QuoteServiceDep
) -> QuoteOut:
    return await service.create(current.visitor.id, body)
