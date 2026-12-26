"""Collects the dashboard. It has no tables: it asks the services of other modules."""

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.services import Services
from app.modules.bookings.admin import AdminBookingService
from app.modules.bookings.schemas import AdminBookingFilters
from app.modules.catalog.service import (
    DestinationService,
    GuideService,
    PackageService,
    RouteService,
)
from app.modules.content.service import ContentService
from app.modules.dashboard.schemas import AwaitingActionOut, DashboardOut, DraftOut
from app.modules.editorial.service import FaqService, PageService, TestimonialService

RECENT_BOOKINGS = 10
DRAFTS = 20
CONTENT: tuple[type[ContentService[Any, Any]], ...] = (
    DestinationService,
    RouteService,
    GuideService,
    PackageService,
    PageService,
    FaqService,
    TestimonialService,
)


class DashboardService:
    def __init__(self, session: AsyncSession, services: Services) -> None:
        self.bookings = AdminBookingService(session, services.clock)
        self.content = [service(session, services) for service in CONTENT]

    async def show(self) -> DashboardOut:
        waiting = await self.bookings.waiting()
        recent, _ = await self.bookings.list(
            AdminBookingFilters.model_validate({"pageSize": RECENT_BOOKINGS})
        )
        drafts = [
            DraftOut(type=draft.entity, id=draft.id, title=draft.title, updated_at=draft.updated_at)
            for service in self.content
            for draft in await service.newest_drafts(DRAFTS)
        ]
        drafts.sort(key=lambda draft: draft.updated_at, reverse=True)
        return DashboardOut(
            awaiting_action=AwaitingActionOut(
                pending_confirmation=waiting.to_confirm,
                cancellation_requests=waiting.to_cancel,
                failed_payments=waiting.failed_payments,
            ),
            recent_bookings=list(recent),
            drafts=drafts[:DRAFTS],
        )
