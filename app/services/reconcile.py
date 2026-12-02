"""Measure what each provider really holds for a user, beside the estimate.

Where the provider code can list (the S3-compatible ones), the objects under the user's
`{user_id}/` prefix are added up and kept with the time and with what NexusCloud's own records
said then. This runs in the worker, never inside a request.

It does not turn the quota into a measurement. Nothing here sees other data in the bucket, and no
provider reports what is left of a free tier, so limits and free space stay estimates.
"""
import logging
from dataclasses import dataclass

from sqlalchemy import func, select

from app.core.security import decrypt_credentials
from app.db.models import CloudConnection, FileRecord
from app.services import guard
from app.services.health import utcnow
from app.services.providers import ListingUnsupported, provider_for
from app.services.quota import ACTIVE_FILE_STATUSES, invalidate_quota

logger = logging.getLogger(__name__)


@dataclass
class ReconcileReport:
    measured: int = 0
    unsupported: int = 0
    failed: int = 0  # the earlier measurement, if any, is kept


async def reconcile_usage(session_factory) -> ReconcileReport:
    report = ReconcileReport()
    async with session_factory() as db:
        connections = (await db.scalars(select(CloudConnection).where(
            CloudConnection.is_active.is_(True), CloudConnection.encrypted_creds.is_not(None)
        ).order_by(CloudConnection.created_at))).all()
    users = set()
    for connection in connections:
        try:
            objects = await provider_for(connection.provider).list_objects(
                connection, decrypt_credentials(connection.encrypted_creds), f"{connection.user_id}/"
            )
        except ListingUnsupported:
            report.unsupported += 1
            continue
        except Exception as exc:
            report.failed += 1
            logger.warning("Usage reconcile could not list connection %s (%s)", connection.id, type(exc).__name__)
            continue
        await guard.record_in(session_factory, connection, writes=guard.listing_operations(len(objects)))
        async with session_factory() as db:
            row = await db.get(CloudConnection, connection.id)
            if row is None or not row.is_active:
                continue
            row.measured_used_bytes = sum(item.size for item in objects)
            row.measured_recorded_bytes = int(await db.scalar(select(func.coalesce(func.sum(FileRecord.size_bytes), 0)).where(
                FileRecord.connection_id == row.id, FileRecord.status.in_(ACTIVE_FILE_STATUSES)
            )))
            row.measured_at = utcnow()
            await db.commit()
        report.measured += 1
        users.add(connection.user_id)
    for user_id in users:
        await invalidate_quota(user_id)
    logger.info("Usage reconcile: %s", report)
    return report
