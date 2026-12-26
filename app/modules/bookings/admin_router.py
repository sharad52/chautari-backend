"""/admin/bookings and /admin/payments for superadmins."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request

from app.core.db import SessionDep
from app.core.outbox import kick_relay
from app.modules.admins.editor import EditorDep
from app.modules.admins.sessions import current_admin
from app.modules.bookings.admin import AdminBookingService, AdminPaymentService
from app.modules.bookings.schemas import (
    AdminBookingFilters,
    AdminBookingOut,
    AdminBookingPageOut,
    AdminPaymentFilters,
    AdminPaymentOut,
    AdminPaymentPageOut,
    BookingStatusChangeIn,
)

admin_router = APIRouter(
    prefix="/admin", tags=["admin sales"], dependencies=[Depends(current_admin)]
)


def admin_booking_service(request: Request, session: SessionDep) -> AdminBookingService:
    return AdminBookingService(session, request.app.state.services.clock)


AdminBookingServiceDep = Annotated[AdminBookingService, Depends(admin_booking_service)]


@admin_router.get("/bookings")
async def list_bookings(
    filters: Annotated[AdminBookingFilters, Query()], service: AdminBookingServiceDep
) -> AdminBookingPageOut:
    items, total = await service.list(filters)
    return AdminBookingPageOut.model_validate(filters.meta(total) | {"items": items})


@admin_router.get("/bookings/{id}")
async def get_booking(id: UUID, service: AdminBookingServiceDep) -> AdminBookingOut:  # noqa: A002
    return await service.get(id)


@admin_router.post("/bookings/{id}/status")
async def change_booking_status(
    id: UUID,  # noqa: A002
    body: BookingStatusChangeIn,
    request: Request,
    editor: EditorDep,
    service: AdminBookingServiceDep,
) -> AdminBookingOut:
    changed = await service.change(editor, id, body)
    await kick_relay(request.app.state.queue)
    return changed


def admin_payment_service(request: Request, session: SessionDep) -> AdminPaymentService:
    return AdminPaymentService(session, request.app.state.services.clock)


AdminPaymentServiceDep = Annotated[AdminPaymentService, Depends(admin_payment_service)]


@admin_router.get("/payments")
async def list_payments(
    filters: Annotated[AdminPaymentFilters, Query()], service: AdminPaymentServiceDep
) -> AdminPaymentPageOut:
    items, total = await service.list(filters)
    return AdminPaymentPageOut.model_validate(filters.meta(total) | {"items": items})


@admin_router.get("/payments/{id}")
async def get_payment(id: UUID, service: AdminPaymentServiceDep) -> AdminPaymentOut:  # noqa: A002
    return await service.get(id)
