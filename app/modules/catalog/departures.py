"""The dates of a package. Each public method is one transaction."""

from dataclasses import dataclass
from datetime import date
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.content import check_version
from app.core.dates import nepal_date
from app.core.errors import (
    ConflictError,
    ErrorCode,
    FieldError,
    NotFoundError,
    ValidationFailedError,
)
from app.core.ids import new_id
from app.core.outbox import add_outbox_message
from app.core.services import Services
from app.modules.admins.editor import Editor
from app.modules.audit.service import AuditService, changes_between
from app.modules.catalog.models import Departure
from app.modules.catalog.repository import CatalogRepository
from app.modules.catalog.schemas import AdminDepartureOut, DepartureIn, DepartureUpdateIn

# For the bookings: people may have paid for this date.
DATE_CANCELLED = "catalog.date_cancelled"


def _refused(path: str, code: str, message: str) -> ValidationFailedError:
    return ValidationFailedError(fields=[FieldError(path=path, code=code, message=message)])


@dataclass(frozen=True)
class Seats:
    total: int
    held: int
    booked: int
    status: str


class DepartureService:
    def __init__(self, session: AsyncSession, services: Services) -> None:
        self.session = session
        self.repo = CatalogRepository(session)
        self.clock = services.clock
        self.audit = AuditService(session, services.clock)

    async def list(self, package_id: UUID) -> list[AdminDepartureOut]:
        if await self.repo.group_maximum(package_id) is None:
            raise NotFoundError
        found = await self.repo.departures(package_id)
        return [AdminDepartureOut.model_validate(item) for item in found]

    async def _locked(self, departure_id: UUID) -> Departure:
        item = await self.repo.locked_departure(departure_id)
        if item is None:
            raise NotFoundError
        return item

    def _check_date(self, start: date) -> None:
        if start <= nepal_date(self.clock.now()):
            raise _refused("startDate", "past", "Choose a date after today.")

    async def _save(self, item: Departure) -> None:
        try:
            await self.repo.save_departure(item)
        except IntegrityError as error:
            if "uq_departures_package_id_start_date" not in str(error.orig):
                raise
            message = "This package already has this date."
            raise _refused("startDate", "taken", message) from None

    async def _check_seats(self, package_id: UUID, seats: int) -> None:
        """Fewer people may walk together than the date has seats: refused, it could never
        be filled. The package stays until the transaction ends."""
        maximum = await self.repo.group_maximum(package_id)
        if maximum is None:
            raise NotFoundError
        if seats > maximum:
            message = f"This package takes groups of at most {maximum}."
            raise _refused("seatsTotal", "above_group", message)

    async def create(
        self, editor: Editor, package_id: UUID, body: DepartureIn
    ) -> AdminDepartureOut:
        await self._check_seats(package_id, body.seats_total)
        self._check_date(body.start_date)
        item = Departure(
            id=new_id(),
            package_id=package_id,
            start_date=body.start_date,
            seats_total=body.seats_total,
            seats_held=0,
            seats_booked=0,
            status=body.status,
            version=1,
        )
        await self._save(item)
        await editor.record(self.audit, "create", ("departure", item.id))
        await self.session.commit()
        return AdminDepartureOut.model_validate(item)

    async def load(self, item_id: UUID, package_id: UUID, start: date, seats: Seats) -> None:
        """A date of the starting content, which may be past, in the caller's transaction."""
        await self._save(
            Departure(
                id=item_id,
                package_id=package_id,
                start_date=start,
                seats_total=seats.total,
                seats_held=seats.held,
                seats_booked=seats.booked,
                status=seats.status,
                version=1,
            )
        )

    async def update(
        self, editor: Editor, departure_id: UUID, body: DepartureUpdateIn
    ) -> AdminDepartureOut:
        item = await self._locked(departure_id)
        before = AdminDepartureOut.model_validate(item).model_dump(mode="json", by_alias=True)
        check_version(item, body.version, lambda: before)
        status = body.status if "status" in body.model_fields_set else item.status
        if status == "cancelled" and item.status != "cancelled":
            editor.require_reauth(self.clock.now())
        if item.status == "cancelled" and status != "cancelled":
            raise ConflictError(code=ErrorCode.INVALID_STATE)
        over = item.start_date < nepal_date(self.clock.now())
        if status != item.status and status == "cancelled" and not over:
            about = {"departure_id": str(item.id)}
            await add_outbox_message(self.session, DATE_CANCELLED, about)
        if body.start_date != item.start_date:
            if item.seats_taken:
                raise _refused("startDate", "has_bookings", "People have booked this date.")
            self._check_date(body.start_date)
        if body.seats_total < item.seats_taken:
            raise _refused("seatsTotal", "below_booked", "Fewer than the seats booked.")
        if body.seats_total > item.seats_total:
            await self._check_seats(item.package_id, body.seats_total)
        item.start_date = body.start_date
        item.seats_total = body.seats_total
        item.status = status
        item.version += 1
        await self._save(item)
        after = AdminDepartureOut.model_validate(item)
        changes = changes_between(before, after.model_dump(mode="json", by_alias=True))
        await editor.record(self.audit, "update", ("departure", item.id), changes)
        await self.session.commit()
        return after

    async def delete(self, editor: Editor, departure_id: UUID) -> None:
        item = await self._locked(departure_id)
        if item.seats_taken:
            raise ConflictError(code=ErrorCode.IN_USE)
        try:
            await self.repo.delete_departure(item)
        except IntegrityError:  # a booking that ended still belongs to this date
            raise ConflictError(code=ErrorCode.IN_USE) from None
        await editor.record(self.audit, "delete", ("departure", departure_id))
        await self.session.commit()
