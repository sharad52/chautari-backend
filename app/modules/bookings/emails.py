"""Emails about money. The outbox relay sends them after the payment was recorded."""

from uuid import UUID

from app.core.mail import EmailMessage
from app.core.outbox import OutboxContext, register_handler
from app.modules.admins.contact import admin_contact
from app.modules.bookings.models import Booking, Payment
from app.modules.bookings.repository import BookingRepository
from app.modules.visitors.contact import visitor_contact

PAYMENT_RECEIVED = "booking.payment_received"
REFUND_NEEDED = "booking.refund_needed"


def _money(payment: Payment) -> str:
    return f"{payment.currency} {payment.amount // 100:,}.{payment.amount % 100:02d}"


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


async def payment_received(ctx: OutboxContext, payload: dict[str, str]) -> None:
    payment, booking = await _about(ctx, payload)
    visitor = await visitor_contact(ctx.session, booking.visitor_id)
    if visitor is None:
        return
    await ctx.mailer.send(
        EmailMessage(
            to=visitor.email,
            subject=f"We received your payment for {booking.booking_number}",
            text=(
                f"Namaste {visitor.name},\n\n"
                f"Thank you. We received your payment of {_money(payment)}.\n\n"
                f"{_trip(booking)}\n"
                "We now check your booking and confirm it. You can follow it here:\n"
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
            f"A payment of {_money(payment)} arrived for a booking that was not waiting for "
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
            f"We received a payment of {_money(payment)}, but the booking was not waiting for "
            "it: its time to pay was over, or it was paid already. We will send this money "
            "back to you. You do not have to do anything.\n\n"
            f"{_trip(booking)}",
        )
    subject = f"Refund needed for {booking.booking_number}"
    if "admin_id" not in payload:
        subject = f"We will refund your payment for {booking.booking_number}"
    await ctx.mailer.send(EmailMessage(to=to, subject=subject, text=text))


register_handler(PAYMENT_RECEIVED, payment_received)
register_handler(REFUND_NEEDED, refund_needed)
