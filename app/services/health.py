"""Which connections are currently failing, with exponential backoff.

A connection that fails is left out of new placements until `unhealthy_until`. After that it is
tried again; another failure doubles the wait, up to a cap. Only a confirmed upload clears the
count. Failures that arrive while a connection is already waiting are the same incident. Only a
short code is stored, never provider text. Reading, downloading and deleting are not blocked.
"""
import logging
import math
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.core.config import settings
from app.db.models import CloudConnection

logger = logging.getLogger(__name__)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def is_healthy(connection, now: datetime | None = None) -> bool:
    until = connection.unhealthy_until
    return until is None or _aware(until) <= (now or utcnow())


def retry_after_seconds(connections, now: datetime) -> int:
    """Seconds until the first of these unhealthy connections may be tried again."""
    waits = [(_aware(c.unhealthy_until) - now).total_seconds() for c in connections if c.unhealthy_until]
    return max(1, math.ceil(min(waits, default=1)))


async def record_failure(db, connection_id, code: str) -> None:
    """Mark a failure and commit. The caller must hold no uncommitted work in `db`."""
    try:
        row = await db.scalar(select(CloudConnection).where(CloudConnection.id == connection_id)
                              .with_for_update().execution_options(populate_existing=True))
        now = utcnow()
        if row is not None and is_healthy(row, now):
            row.failure_count += 1
            wait = min(settings.CONNECTION_BACKOFF_SECONDS * 2 ** min(row.failure_count - 1, 20),
                       settings.CONNECTION_BACKOFF_MAX_SECONDS)
            row.unhealthy_until = now + timedelta(seconds=wait)
            row.last_error_code = code
            logger.warning("Connection %s marked unhealthy for %s s (%s)", connection_id, wait, code)
        await db.commit()
    except Exception as exc:
        # Bookkeeping must not replace the error the caller is about to report.
        await db.rollback()
        logger.warning("Could not record connection health (%s)", type(exc).__name__)


def record_success(connection) -> None:
    """Clear the record on a loaded row; the caller commits."""
    connection.failure_count = 0
    connection.unhealthy_until = None
    connection.last_error_code = None
