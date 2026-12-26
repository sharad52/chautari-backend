"""Emails about money and decisions. The outbox relay sends them after the change was saved."""

from uuid import UUID

from app.core.mail import EmailMessage
from app.core.outbox import OutboxContext, add_outbox_message, register_handler
from app.modules.admins.contact import active_admin_ids, admin_contact
from app.modules.bookings.models import BOOKED_STATUSES, Booking, Payment
from app.modules.bookings.repository import BookingRepository
from app.modules.catalog.departures import DATE_CANCELLED
from app.modules.catalog.seats import SeatService
from app.modules.visitors.contact import Contact, visitor_contact

PAYMENT_RECEIVED = "booking.payment_received"
REFUND_NEEDED = "booking.refund_needed"
BOOKING_DECIDED = "booking.decided"
REFUND_DECIDED = "booking.refund_decided"
DATE_IS_OFF = "booking.date_cancelled"

_REFUND = "We will send your money back to you. You do not have to do anything."
# Subject and text by what the owner decided.
_DECISIONS = {
    "confirmed": (
        "Your booking {number} is confirmed",
        "Good news: your booking is confirmed. We look forward to walking with you.",
    ),
    "declined": (
        "We cannot confirm your booking {number}",
        f"We are sorry: we cannot confirm your booking. {_REFUND}",
    ),
    "cancelled": ("Your booking {number} is cancelled", f"Your booking is cancelled. {_REFUND}"),
    "refused": (
        "Your booking {number} stays confirmed",
        "You asked us to cancel your booking. We did not cancel it: it stays confirmed. "
        "If you have questions, please write to us: {site}/contact",
    ),
}


def _money(currency: str, amount: int) -> str:
    return f"{currency} {amount // 100:,}.{amount % 100:02d}"


def _paid(payment: Payment) -> str:
    return _money(payment.currency, payment.amount)


async def _about(ctx: OutboxContext, payload: dict[str, str]) -> tuple[Payment, Booking]:
    repo = BookingRepository(ctx.session)
    payment = await repo.payment(UUID(payload["payment_id"]))
    return payment, await repo.booking(payment.booking_id)


def _trip(booking: Booking) -> str:
    return (
        f"Booking: {booking.booking_number}\n"
        f"Trip: {booking.package_title}\n"
        f"Start: {booking.departure_date:%d %B %Y}\n"
        f"People: {booking.people}\n"
    )


async def _date_is_off(ctx: OutboxContext, booking: Booking) -> bool:
    return await SeatService(ctx.session, ctx.clock).is_cancelled(booking.departure_id)


async def payment_received(ctx: OutboxContext, payload: dict[str, str]) -> None:
    payment, booking = await _about(ctx, payload)
    visitor = await visitor_contact(ctx.session, booking.visitor_id)
    if visitor is None:
        return
    # They may have been at the checkout when the owner cancelled the date.
    news = (
        "We are sorry: meanwhile we had to cancel the date of your trip. We will contact you "
        "soon about what you would like to do. You can see your booking here:\n"
        if await _date_is_off(ctx, booking)
        else "We now check your booking and confirm it. You can follow it here:\n"
    )
    await ctx.mailer.send(
        EmailMessage(
            to=visitor.email,
            subject=f"We received your payment for {booking.booking_number}",
            text=(
                f"Namaste {visitor.name},\n\n"
                f"Thank you. We received your payment of {_paid(payment)}.\n\n"
                f"{_trip(booking)}\n"
                f"{news}"
                f"{ctx.settings.frontend_url}/account/bookings/{booking.booking_number}\n"
            ),
        )
    )


async def refund_needed(ctx: OutboxContext, payload: dict[str, str]) -> None:
    """To one superadmin if the message names one, otherwise to the visitor."""
    payment, booking = await _about(ctx, payload)
    if "admin_id" in payload:
        admin = await admin_contact(ctx.session, UUID(payload["admin_id"]))
        if admin is None:
            return
        to, text = (
            admin.email,
            f"Namaste {admin.name},\n\n"
            f"A payment of {_paid(payment)} arrived for a booking that was not waiting for "
            "it: the booking had ended, or was paid already. The booking was not changed. "
            "Please send the money back at the payment provider.\n\n"
            f"{_trip(booking)}"
            f"Provider: {payment.provider}\n"
            f"Reference: {payment.provider_reference}\n",
        )
    else:
        visitor = await visitor_contact(ctx.session, booking.visitor_id)
        if visitor is None:
            return
        to, text = (
            visitor.email,
            f"Namaste {visitor.name},\n\n"
            f"We received a payment of {_paid(payment)}, but the booking was not waiting for "
            "it: its time to pay was over, or it was paid already. We will send this money "
            "back to you. You do not have to do anything.\n\n"
            f"{_trip(booking)}",
        )
    subject = f"Refund needed for {booking.booking_number}"
    if "admin_id" not in payload:
        subject = f"We will refund your payment for {booking.booking_number}"
    await ctx.mailer.send(EmailMessage(to=to, subject=subject, text=text))


async def _traveller(ctx: OutboxContext, booking: Booking) -> tuple[Contact, str]:
    """Whom to write to, and the last lines with the address of their booking. Someone who
    deleted their account still travels: the booking has an address of its own."""
    account = await visitor_contact(ctx.session, booking.visitor_id)
    if account is None:
        return Contact(booking.lead_email, booking.lead_name), ""
    page = f"{ctx.settings.frontend_url}/account/bookings/{booking.booking_number}"
    return account, f"\n{page}\n"


async def booking_decided(ctx: OutboxContext, payload: dict[str, str]) -> None:
    booking = await BookingRepository(ctx.session).booking(UUID(payload["booking_id"]))
    # A delayed message: the last thing they read must be true.
    if payload["decision"] in {"confirmed", "refused"} and (
        booking.status == "cancelled" or await _date_is_off(ctx, booking)
    ):
        return
    to, page = await _traveller(ctx, booking)
    site = ctx.settings.frontend_url
    subject, news = _DECISIONS[payload["decision"]]
    # After another change the reason kept there may be about that one.
    reason = booking.decision_reason if str(booking.version) == payload["version"] else None
    await ctx.mailer.send(
        EmailMessage(
            to=to.email,
            subject=subject.format(number=booking.booking_number),
            text=(
                f"Namaste {to.name},\n\n{news.format(site=site)}\n\n"
                + (f"What we want to tell you about it:\n{reason}\n\n" if reason else "")
                + f"{_trip(booking)}{page}"
            ),
        )
    )


async def refund_decided(ctx: OutboxContext, payload: dict[str, str]) -> None:
    """To one superadmin: they declined or cancelled a paid booking."""
    repo = BookingRepository(ctx.session)
    booking = await repo.booking(UUID(payload["booking_id"]))
    admin = await admin_contact(ctx.session, UUID(payload["admin_id"]))
    if admin is None:
        return
    payment = await repo.payment_that_paid(booking.id)
    where = (
        ""
        if payment is None
        else (f"Provider: {payment.provider}\nReference: {payment.provider_reference}\n")
    )
    await ctx.mailer.send(
        EmailMessage(
            to=admin.email,
            subject=f"Refund needed for {booking.booking_number}",
            text=(
                f"Namaste {admin.name},\n\n"
                f"This booking was paid and is now {booking.status}. Please send "
                f"{_money(booking.price_currency, booking.paid_amount)} back at the payment "
                "provider. The traveller knows that the money comes back.\n\n"
                f"{_trip(booking)}{where}"
            ),
        )
    )


async def date_cancelled(ctx: OutboxContext, payload: dict[str, str]) -> None:
    """One message for each person, so a failing address does not stop the others. They are
    saved together with the end of this one: all of them or none."""
    departure_id = UUID(payload["departure_id"])
    bookings = await BookingRepository(ctx.session).paid_bookings_on(departure_id)
    if not bookings:
        return
    for booking in bookings:
        await add_outbox_message(ctx.session, DATE_IS_OFF, {"booking_id": str(booking.id)})
    for admin_id in await active_admin_ids(ctx.session):
        who = {"admin_id": str(admin_id), "departure_id": str(departure_id)}
        await add_outbox_message(ctx.session, DATE_IS_OFF, who)


async def date_is_off(ctx: OutboxContext, payload: dict[str, str]) -> None:
    """To the traveller of one booking, or to one superadmin about all of them."""
    repo = BookingRepository(ctx.session)
    if "admin_id" in payload:
        await _bookings_to_handle(ctx, repo, payload)
        return
    booking = await repo.booking(UUID(payload["booking_id"]))
    if booking.status not in BOOKED_STATUSES:
        return  # decided in the meantime: they know more than this
    to, page = await _traveller(ctx, booking)
    await ctx.mailer.send(
        EmailMessage(
            to=to.email,
            subject=f"The date of your booking {booking.booking_number} is cancelled",
            text=(
                f"Namaste {to.name},\n\n"
                "We are sorry: we had to cancel the date of your trip. We will contact you "
                "soon about what you would like to do.\n\n"
                f"{_trip(booking)}{page}"
            ),
        )
    )


async def _bookings_to_handle(
    ctx: OutboxContext, repo: BookingRepository, payload: dict[str, str]
) -> None:
    admin = await admin_contact(ctx.session, UUID(payload["admin_id"]))
    bookings = await repo.paid_bookings_on(UUID(payload["departure_id"]))
    if admin is None or not bookings:
        return
    first = bookings[0]
    lines = "".join(
        f"- {booking.booking_number}: {booking.lead_name}, {booking.people} people\n"
        for booking in bookings
    )
    await ctx.mailer.send(
        EmailMessage(
            to=admin.email,
            subject=f"Bookings to handle: {first.package_title}, {first.departure_date:%d %B %Y}",
            text=(
                f"Namaste {admin.name},\n\n"
                "This date was cancelled, and these paid bookings are still open. The "
                "travellers know that the date is cancelled and that you will contact them. "
                "Please agree with each of them what happens, and decline or cancel the "
                f"booking if they want their money back.\n\n{lines}\n"
                f"{ctx.settings.frontend_url}/admin/bookings\n"
            ),
        )
    )


register_handler(PAYMENT_RECEIVED, payment_received)
register_handler(REFUND_NEEDED, refund_needed)
register_handler(BOOKING_DECIDED, booking_decided)
register_handler(REFUND_DECIDED, refund_decided)
register_handler(DATE_CANCELLED, date_cancelled)
register_handler(DATE_IS_OFF, date_is_off)
