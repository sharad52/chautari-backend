"""Every ORM model, imported in one place.

Importing this module registers all tables on `Base.metadata`. Alembic's env.py
and the test fixtures import it; add each new module's models here.
"""

from app.core.outbox import OutboxMessage
from app.modules.admins.models import (
    AdminMfaChallenge,
    AdminRecoveryCode,
    AdminSession,
    AdminSessionToken,
    AdminUser,
)
from app.modules.audit.models import AuditLog
from app.modules.bookings.models import Booking, IdempotencyKey, Payment, PaymentEvent, Quote
from app.modules.catalog.models import (
    Departure,
    Destination,
    Guide,
    GuideDestination,
    Package,
    PackageGuide,
    Route,
)
from app.modules.content.models import OldSlug
from app.modules.editorial.models import Faq, Page, Testimonial
from app.modules.media.models import Media, MediaUse
from app.modules.site.models import HomepageSection, Region, SiteSettings
from app.modules.visitors.models import (
    Visitor,
    VisitorActionToken,
    VisitorSession,
    VisitorSessionToken,
)

__all__ = [
    "AdminMfaChallenge",
    "AdminRecoveryCode",
    "AdminSession",
    "AdminSessionToken",
    "AdminUser",
    "AuditLog",
    "Booking",
    "Departure",
    "Destination",
    "Faq",
    "Guide",
    "GuideDestination",
    "HomepageSection",
    "IdempotencyKey",
    "Media",
    "MediaUse",
    "OldSlug",
    "OutboxMessage",
    "Package",
    "PackageGuide",
    "Page",
    "Payment",
    "PaymentEvent",
    "Quote",
    "Region",
    "Route",
    "SiteSettings",
    "Testimonial",
    "Visitor",
    "VisitorActionToken",
    "VisitorSession",
    "VisitorSessionToken",
]
