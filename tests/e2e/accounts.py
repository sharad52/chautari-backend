"""The accounts the frontend's end-to-end tests sign in with.

The values are the test-only ones in the frontend's playwright.config.ts, except the domain:
the API rightly refuses `.test`, where no mail can arrive (see adapt.py). They go only
into the throwaway database that tests/e2e/run.py starts: through the models, because no
endpoint can make a superadmin.
"""

from datetime import timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.core import crypto
from app.core.config import Settings
from app.core.services import Services
from app.modules.admins.models import AdminUser
from app.modules.visitors.models import Visitor

DATABASE = "chautari_e2e"
VISITOR_PASSWORD = "e2e visitor password"
ADMIN_PASSWORD = "e2e owner password"
ADMIN_SECRET = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"  # gitleaks:allow
PROJECTS = ("desktop", "mobile")

# One account for each test and screen size, so that tests never meet. Superadmin 40 is
# for switch-over.spec.ts.
VISITORS = ["visitor@e2e.example.com"] + [
    f"visitor-{n}-{project}@e2e.example.com" for n in range(30) for project in PROJECTS
]
ADMINS = ["owner@e2e.example.com"] + [
    f"owner-{n}-{project}@e2e.example.com" for n in range(41) for project in PROJECTS
]
NOT_ENROLLED = [f"enrol-{project}@e2e.example.com" for project in PROJECTS]


async def add_accounts(
    session: AsyncSession, services: Services, settings: Settings, *, database: str
) -> None:
    if database != DATABASE:
        msg = f"These accounts have known passwords: only for the database {DATABASE}."
        raise RuntimeError(msg)
    now = services.clock.now()
    visitor_hash = await services.hasher.hash(VISITOR_PASSWORD)
    admin_hash = await services.hasher.hash(ADMIN_PASSWORD)
    secret = crypto.encrypt(settings.mfa_encryption_key, ADMIN_SECRET)
    session.add_all(
        Visitor(
            email=email,
            full_name="Mock Visitor",
            phone="+9779800000000",
            country="NP",
            password_hash=visitor_hash,
            email_verified_at=now,
            terms_version="e2e",
        )
        for email in VISITORS
    )
    session.add_all(
        AdminUser(
            email=email,
            name="Site owner",
            password_hash=admin_hash,
            totp_secret=secret,
            mfa_enrolled_at=now,
            created_at=now,
            updated_at=now,
        )
        for email in ADMINS
    )
    session.add_all(
        AdminUser(
            email=email,
            name="Site owner",
            password_hash=admin_hash,
            enrolment_expires_at=now + timedelta(days=1),
            created_at=now,
            updated_at=now,
        )
        for email in NOT_ENROLLED
    )
