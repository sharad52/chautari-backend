"""The daily clean-up of the audit log (AU-04). Run twice or stopped halfway, it does no
harm: the next run deletes what is left, and the database refuses to delete newer entries."""

from typing import Any, cast

import structlog
from saq.types import Context

from app.core.clock import SystemClock
from app.core.db import Database
from app.modules.audit.service import AuditService

CLEAN_AUDIT_LOG_TIMEOUT_S = 600

logger = structlog.get_logger(__name__)


async def clean_audit_log(ctx: Context, /) -> int:
    """SAQ job: delete entries older than one year. How many there were."""
    db: Database = cast("dict[str, Any]", ctx)["db"]
    async with db.sessionmaker() as session:
        deleted = await AuditService(session, SystemClock()).delete_expired()
    logger.info("audit_log_cleaned", deleted=deleted)
    return deleted
