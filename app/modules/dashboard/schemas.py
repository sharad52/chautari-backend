"""The body of /admin/dashboard, matching docs/api/openapi.yaml."""

from datetime import datetime
from uuid import UUID

from app.core.schemas import ResponseModel
from app.modules.bookings.schemas import AdminBookingOut


class AwaitingActionOut(ResponseModel):
    pending_confirmation: int
    cancellation_requests: int
    failed_payments: int


class DraftOut(ResponseModel):
    type: str
    id: UUID
    title: str
    updated_at: datetime


class DashboardOut(ResponseModel):
    awaiting_action: AwaitingActionOut
    recent_bookings: list[AdminBookingOut]
    drafts: list[DraftOut]
