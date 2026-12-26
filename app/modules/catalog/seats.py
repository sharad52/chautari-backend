"""What bookings need from the catalogue: the price of a package, whether a date can be
booked, and its seat counts. Nothing here commits: bookings own the transaction."""

from enum import StrEnum
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import Clock
from app.core.dates import nepal_date
from app.core.errors import (
    ConflictError,
    ErrorCode,
    FieldError,
    NotFoundError,
    ValidationFailedError,
)
from app.modules.catalog.models import Departure, Package
from app.modules.catalog.repository import CatalogRepository


class SeatState(StrEnum):
    """How a booking's seats count on its date."""

    NONE = "none"
    HELD = "held"
    BOOKED = "booked"


def _refused(path: str, code: str, message: str) -> ValidationFailedError:
    return ValidationFailedError(fields=[FieldError(path=path, code=code, message=message)])


class SeatService:
    def __init__(self, session: AsyncSession, clock: Clock) -> None:
        self.repo = CatalogRepository(session)
        self.clock = clock

    async def bookable(self, package_id: UUID) -> Package:
        """A package visitors can see. 404 for any other."""
        package = await self.repo.visible_package(package_id)
        if package is None:
            raise NotFoundError
        return package

    async def lock(self, departure_id: UUID) -> Departure:
        """The date, whose seats nobody else changes until the transaction ends."""
        departure = await self.repo.locked_departure(departure_id)
        if departure is None:
            raise NotFoundError
        return departure

    async def is_cancelled(self, departure_id: UUID) -> bool:
        date = await self.repo.departure(departure_id)
        return date is not None and date.status == "cancelled"

    async def package_of(self, date: Departure) -> Package:
        """Also when visitors cannot see it."""
        return await self.repo.package_by_id(date.package_id)

    async def check(
        self, package: Package, departure_id: UUID, people: int, *, lock: bool
    ) -> Departure:
        """The date, if this many people can book it now (src/lib/booking-rules.ts)."""
        find = self.repo.locked_departure if lock else self.repo.departure
        date = await find(departure_id)
        if date is None or date.package_id != package.id:
            raise _refused("departureId", "not_found", "This is not a date of this package.")
        if date.status == "cancelled":
            raise ConflictError(code=ErrorCode.DEPARTURE_CANCELLED)
        if date.start_date <= nepal_date(self.clock.now()):
            raise _refused("departureId", "past_departure", "This date has already started.")
        if date.status == "closed" or date.seats_left <= 0:
            raise ConflictError(code=ErrorCode.SOLD_OUT)
        if people > package.group_max:
            message = f"This package takes groups of at most {package.group_max}."
            raise _refused("people", "above_group_maximum", message)
        if people > date.seats_left:
            raise ConflictError(code=ErrorCode.NOT_ENOUGH_SEATS)
        # A small party may join a date that others have already filled to the minimum.
        if people < package.group_min - date.seats_taken:
            message = f"This date needs at least {package.group_min - date.seats_taken} people."
            raise _refused("people", "below_group_minimum", message)
        return date

    async def pages(self, departure_id: UUID) -> list[str]:
        """The public pages that show the seats left on this date."""
        found = await self.repo.page_slugs(departure_id)
        return [f"/packages/{found[0]}", f"/destinations/{found[1]}"] if found else []

    async def move(self, date: Departure, people: int, old: SeatState, new: SeatState) -> None:
        """Count a booking's seats differently. `date` is locked. The version stays: a
        booking must not get in the way of an admin who is editing the date."""
        for state, change in ((old, -people), (new, people)):
            if state is SeatState.HELD:
                date.seats_held += change
            elif state is SeatState.BOOKED:
                date.seats_booked += change
        await self.repo.save_departure(date)
