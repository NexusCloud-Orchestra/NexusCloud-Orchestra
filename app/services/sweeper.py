"""Orphan sweeper: reconcile provider objects with NexusCloud's records.

The buckets belong to users and may hold their own files, so what may be deleted is narrow. All of
these must hold: the object is under the owner's `{user_id}/` prefix; its name has exactly the
shape NexusCloud generates; no record has that key, or the record is finished (deleted, cancelled,
expired); and it is older than any upload URL could still be writing it. Deleting is off unless
ORPHAN_SWEEP_DELETE is set. By default the sweep only reports.

Leave it off after restoring the database from a backup: files uploaded after the backup have no
record in it and would look like orphans.

An active record whose object is missing is reported and never changed.
"""
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.core.config import settings
from app.core.security import decrypt_credentials
from app.db.models import CloudConnection, FileRecord
from app.services import guard
from app.services.providers import ListingUnsupported, provider_for

logger = logging.getLogger(__name__)

FINISHED = ("deleted", "cancelled", "expired")
_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
# A whole file, or one striped chunk, as the upload routes name them.
_OUR_KEY = re.compile(rf"{_UUID}/(?:{_UUID}|{_UUID}/[0-9]{{1,3}}-{_UUID})")
_BATCH = 500


@dataclass
class SweepReport:
    listed_connections: int = 0
    unsupported: int = 0  # the provider code cannot list
    failed: int = 0  # listing failed; nothing was concluded about these
    orphans: int = 0
    orphan_bytes: int = 0
    deleted: int = 0
    delete_failed: int = 0
    missing: int = 0  # active records with no object


async def sweep(session_factory, now: datetime | None = None, delete: bool | None = None) -> SweepReport:
    now = now or datetime.now(timezone.utc)
    delete = settings.ORPHAN_SWEEP_DELETE if delete is None else delete
    cutoff = now - timedelta(minutes=settings.ORPHAN_MIN_AGE_MINUTES)
    report = SweepReport()
    async with session_factory() as db:
        connections = (await db.scalars(select(CloudConnection).where(
            CloudConnection.is_active.is_(True), CloudConnection.encrypted_creds.is_not(None)
        ).order_by(CloudConnection.created_at))).all()
    seen: set[tuple] = set()  # two connections may point at one bucket
    for connection in connections:
        prefix = f"{connection.user_id}/"
        # Read before listing, so a file confirmed during the listing is not called missing.
        async with session_factory() as db:
            expected = (await db.execute(select(FileRecord.id, FileRecord.object_key).where(
                FileRecord.connection_id == connection.id, FileRecord.status == "active"
            ))).all()
        try:
            provider = provider_for(connection.provider)
            credentials = decrypt_credentials(connection.encrypted_creds)
            objects = await provider.list_objects(connection, credentials, prefix)
        except ListingUnsupported:
            report.unsupported += 1
            continue
        except Exception as exc:
            report.failed += 1
            logger.warning("Orphan sweep could not list connection %s (%s)", connection.id, type(exc).__name__)
            continue
        report.listed_connections += 1
        await guard.record_in(session_factory, connection, writes=guard.listing_operations(len(objects)))
        listed = {item.key for item in objects}
        for record_id, key in expected:
            if key not in listed:
                report.missing += 1
                logger.warning("Orphan sweep: no object for active file record %s", record_id)
        ours = [item for item in objects if item.key.startswith(prefix) and _OUR_KEY.fullmatch(item.key)]
        statuses: dict[str, str] = {}
        async with session_factory() as db:
            for start in range(0, len(ours), _BATCH):
                keys = [item.key for item in ours[start:start + _BATCH]]
                # By key alone: the record may belong to another connection to the same bucket.
                found = await db.execute(select(FileRecord.object_key, FileRecord.status).where(FileRecord.object_key.in_(keys)))
                statuses.update({key: status for key, status in found.all()})
        for item in ours:
            status = statuses.get(item.key)
            if status is not None and status not in FINISHED:
                continue
            if item.last_modified > cutoff:
                continue
            identity = (connection.provider, connection.bucket_name, item.key)
            if identity in seen:
                continue
            seen.add(identity)
            report.orphans += 1
            report.orphan_bytes += item.size
            if not delete:
                continue
            try:
                await provider.delete(connection, credentials, item.key, None)
                report.deleted += 1
            except Exception as exc:
                report.delete_failed += 1
                logger.warning("Orphan sweep could not delete on connection %s (%s)", connection.id, type(exc).__name__)
    logger.info("Orphan sweep (%s): %s", "deleting" if delete else "report only", report)
    return report
