"""A repeated request gets the first result instead of a second one (BK-04).

The key is stored in the same transaction as its result: an attempt that fails leaves
nothing behind and can be repeated with the same key.
"""

import hashlib
from datetime import timedelta
from uuid import UUID

from app.core.clock import Clock
from app.core.errors import ConflictError, ErrorCode
from app.core.schemas import RequestModel
from app.modules.bookings.models import IdempotencyKey
from app.modules.bookings.repository import BookingRepository

KEY_LIFETIME = timedelta(hours=24)


async def claim(  # noqa: PLR0913  # the parts of a key and its result
    repo: BookingRepository,
    clock: Clock,
    *,
    owner: tuple[UUID, str],
    key: UUID,
    body: RequestModel,
    result_id: UUID,
) -> UUID | None:
    """None if this request is the first and goes on to make `result_id`; otherwise the
    id the first one made. `owner` is the visitor and the operation."""
    now = clock.now()
    visitor_id, operation = owner
    row = IdempotencyKey(
        visitor_id=visitor_id,
        operation=operation,
        key=key,
        body_hash=hashlib.sha256(body.model_dump_json().encode()).hexdigest(),
        result_id=result_id,
        created_at=now,
    )
    if await repo.claim_key(row, now - KEY_LIFETIME):
        return None
    first = await repo.key(visitor_id, operation, key)
    if first.body_hash != row.body_hash:
        raise ConflictError(code=ErrorCode.IDEMPOTENCY_MISMATCH)
    return first.result_id
