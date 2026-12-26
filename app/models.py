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
from app.modules.media.models import Media, MediaUse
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
    "Media",
    "MediaUse",
    "OutboxMessage",
    "Visitor",
    "VisitorActionToken",
    "VisitorSession",
    "VisitorSessionToken",
]
