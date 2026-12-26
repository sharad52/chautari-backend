"""Request and response bodies for /admin/auth, matching docs/api/openapi.yaml."""

from datetime import datetime

from app.core.schemas import ResponseModel


class MfaChallengeOut(ResponseModel):
    mfa_token: str
    expires_at: datetime
    enrolment_required: bool
