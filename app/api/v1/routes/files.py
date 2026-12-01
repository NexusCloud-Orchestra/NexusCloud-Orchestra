import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import contains_eager, selectinload

from app.core.deps import audit, require_scope
from app.core.security import decrypt_credentials
from app.db.models import CloudConnection, FileManifest, FileRecord, Quota, User
from app.db.session import get_db
from app.schemas import (
    CancelUploadIn, FileOut, RouteCandidateOut, RouteComponents, RoutePreviewIn, RoutePreviewOut, RouteWeights, UploadIn, UploadOut,
)
from app.services import guard, health
from app.services.catalog import PROVIDERS, plan_for
from app.services.providers import LocalProvider, provider_for
from app.services.quota import invalidate_quota, quota_usage
from app.services.router import (
    WEIGHT_CAPACITY, WEIGHT_EGRESS, WEIGHT_FIT, WEIGHT_PERMANENCE, Candidate, Evaluation, Ranking, SmartRouter,
    by_score,
)

router = APIRouter(prefix="/files", tags=["files"])
logger = logging.getLogger(__name__)
CHECK_TIMEOUT_SECONDS = 5

BLOCK_NO_CONNECTIONS = "no_connections"
BLOCK_PLAN_LIMIT = "plan_limit"
BLOCK_NO_SINGLE_CLOUD = "no_single_cloud"
BLOCK_INSUFFICIENT = "insufficient_quota"
BLOCK_NO_HEALTHY = "no_healthy_connection"
BLOCK_FREE_TIER = "free_tier_cap"  # its message names the caps; see guard.refusal
BLOCK_MESSAGES = {
    BLOCK_NO_CONNECTIONS: "Connect a cloud before uploading",
    BLOCK_PLAN_LIMIT: "Plan storage limit exceeded. Upgrade your plan or delete files.",
    BLOCK_NO_SINGLE_CLOUD: "No single cloud has enough free space for this file",
    BLOCK_INSUFFICIENT: "Insufficient connected cloud quota",
    BLOCK_NO_HEALTHY: "Every connection that could hold this file is failing. Try again shortly.",
}


@dataclass(frozen=True)
class Placement:
    evaluations: list[Evaluation]
    selected: Evaluation | None
    blocked: str | None
    now: datetime
    ranking: Ranking
    retry_after: int | None = None
    message: str | None = None


async def _active_connections(db: AsyncSession, user_id: UUID) -> list[CloudConnection]:
    return (await db.scalars(select(CloudConnection).where(
        CloudConnection.user_id == user_id, CloudConnection.is_active.is_(True)
    ).order_by(CloudConnection.created_at))).all()


async def _file(db: AsyncSession, user_id: UUID, file_id: UUID, lock: bool = False):
    statement = select(FileRecord, CloudConnection).join(FileRecord.connection).options(contains_eager(FileRecord.connection)).where(
        FileRecord.id == file_id, FileRecord.user_id == user_id, CloudConnection.user_id == user_id,
        FileRecord.manifest_id.is_(None),
    )
    if lock:
        statement = statement.with_for_update().execution_options(populate_existing=True)
    result = (await db.execute(statement)).first()
    if not result:
        raise HTTPException(404, "File not found")
    return result


async def _placement(db: AsyncSession, user: User, size_bytes: int) -> Placement:
    """Collect routing inputs exactly as the upload path sees them and score every active connection."""
    connections = await _active_connections(db, user.id)
    caps = await guard.snapshot(db, connections)
    usage = await quota_usage(db, user.id)
    committed = usage.total_active + usage.total_pending
    plan_limit = plan_for(user.plan).max_bytes
    candidates = []
    for connection in connections:
        consumed = usage.consumed(connection.id)
        estimate = max(0, PROVIDERS[connection.provider].free_bytes - consumed)
        candidates.append(Candidate(connection, caps.free_bytes(connection, estimate)))
    capped = {c.connection.id: caps.blocked_by(c.connection, size_bytes) for c in candidates}
    ranking = caps.ranking() or by_score
    router_ = SmartRouter(ranking)
    # The routing policy ranks healthy connections only; the others are listed as not eligible.
    now = health.utcnow()
    # A backend at a cap is not allowed, which says nothing about its health.
    allowed = [c for c in candidates if not capped[c.connection.id]]
    healthy = [c for c in allowed if health.is_healthy(c.connection, now)]
    waiting = [c for c in allowed if c not in healthy]
    evaluations = router_.evaluate(healthy, size_bytes) + [Evaluation(c, False) for c in candidates if c not in healthy]
    blocked = None
    retry_after = None
    message = None
    if not connections:
        blocked = BLOCK_NO_CONNECTIONS
    elif plan_limit is not None and committed + size_bytes > plan_limit:
        blocked = BLOCK_PLAN_LIMIT
    selected = None if blocked else router_.best(evaluations)
    if blocked is None and selected is None:
        fits_later = [c.connection for c in waiting if c.free_bytes >= size_bytes]
        if fits_later:
            blocked = BLOCK_NO_HEALTHY
            retry_after = health.retry_after_seconds(fits_later, now)
        elif any(capped.values()):
            blocked = BLOCK_FREE_TIER
            message = guard.refusal(reason for reasons in capped.values() for reason in reasons)
        else:
            total_free = sum(c.free_bytes for c in candidates)
            blocked = BLOCK_NO_SINGLE_CLOUD if total_free >= size_bytes else BLOCK_INSUFFICIENT
    return Placement(evaluations, selected, blocked, now, ranking, retry_after,
                     message or BLOCK_MESSAGES.get(blocked))


@router.post("/route-preview", response_model=RoutePreviewOut)
async def route_preview(body: RoutePreviewIn, user: User = Depends(require_scope("storage:read")), db: AsyncSession = Depends(get_db)):
    """Read-only Smart Router decision. Creates no reservation and issues no URL."""
    placement = await _placement(db, user, body.size_bytes)
    ranked = sorted(
        placement.evaluations,
        key=lambda e: (e.eligible, placement.ranking(e) if e.eligible else (0.0, str(e.candidate.connection.id))),
        reverse=True,
    )
    return RoutePreviewOut(
        size_bytes=body.size_bytes,
        selected_connection_id=placement.selected.candidate.connection.id if placement.selected else None,
        blocked_reason=placement.blocked,
        message=placement.message,
        weights=RouteWeights(capacity=WEIGHT_CAPACITY, egress=WEIGHT_EGRESS, permanence=WEIGHT_PERMANENCE, fit=WEIGHT_FIT),
        candidates=[
            RouteCandidateOut(
                connection_id=e.candidate.connection.id,
                provider=e.candidate.connection.provider,
                display_name=e.candidate.connection.display_name,
                free_bytes=e.candidate.free_bytes,
                healthy=health.is_healthy(e.candidate.connection, placement.now),
                eligible=e.eligible,
                score=round(e.score, 4) if e.score is not None else None,
                components=RouteComponents(
                    capacity=round(e.capacity, 4), egress=round(e.egress, 4),
                    permanence=round(e.permanence, 4), fit=round(e.fit, 4),
                ) if e.eligible else None,
            )
            for e in ranked
        ],
    )


@router.post("/upload-request", response_model=UploadOut)
async def upload_request(body: UploadIn, request: Request, user: User = Depends(require_scope("storage:write")), db: AsyncSession = Depends(get_db)):
    # Lock the user row so concurrent upload reservations cannot overbook the plan.
    user = await db.scalar(select(User).where(User.id == user.id).with_for_update())
    # Other users may share a cloud account: hold its lock from the check until the commit.
    await guard.lock(db, await _active_connections(db, user.id))
    placement = await _placement(db, user, body.size_bytes)
    if placement.selected is None:
        if placement.blocked == BLOCK_NO_HEALTHY:
            raise HTTPException(503, placement.message, headers={"Retry-After": str(placement.retry_after)})
        raise HTTPException(400, placement.message)
    ranked = sorted(
        (e for e in placement.evaluations if e.eligible),
        key=placement.ranking, reverse=True,
    )
    file = FileRecord(
        user_id=user.id, connection_id=ranked[0].candidate.connection.id, original_name=body.original_name,
        object_key=f"{user.id}/{uuid4()}", size_bytes=body.size_bytes, mime_type=body.mime_type,
        status="pending", upload_expires_at=datetime.now(timezone.utc) + timedelta(minutes=15),
    )
    db.add(file)
    await db.flush()
    failed: list[UUID] = []
    for evaluation in ranked:  # best first; if one cannot issue a URL, try the next
        connection = evaluation.candidate.connection
        file.connection_id = connection.id
        try:
            url, headers = await provider_for(connection.provider).upload_url(
                connection, decrypt_credentials(connection.encrypted_creds), file.object_key, file.mime_type, file.id
            )
            break
        except Exception as exc:
            logger.warning("Could not create an upload URL on connection %s (%s)", connection.id, type(exc).__name__)
            failed.append(connection.id)
    else:
        await db.rollback()
        for connection_id in failed:
            await health.record_failure(db, connection_id, "presign_failed")
        raise HTTPException(502, "Could not create cloud upload URL")
    await guard.add_ops(db, connection, writes=guard.UPLOAD_WRITES, reads=guard.UPLOAD_READS)
    await db.flush()
    audit(db, request, user.id, "UPLOAD_REQUEST", str(file.id))
    await db.commit()
    await invalidate_quota(user.id)
    for connection_id in failed:
        await health.record_failure(db, connection_id, "presign_failed")
    return UploadOut(
        file_id=file.id, provider=connection.provider, bucket_name=connection.bucket_name,
        upload_url=url, expires_at=file.upload_expires_at, required_headers=headers,
        connection_id=connection.id,
    )


@router.post("/cancel-upload/{file_id}", status_code=204)
async def cancel_upload(file_id: UUID, request: Request, body: CancelUploadIn | None = None, user: User = Depends(require_scope("storage:write")), db: AsyncSession = Depends(get_db)):
    """Release a pending reservation after a failed or abandoned browser PUT."""
    await db.scalar(select(User).where(User.id == user.id).with_for_update())
    file, connection = await _file(db, user.id, file_id, True)
    if file.status != "pending":
        raise HTTPException(409, "Only pending uploads can be cancelled")
    # The signed PUT URL stays valid until upload_expires_at, so deleting now could leave a later PUT orphaned.
    # The cleanup worker removes the object once the URL has expired; disconnect stays blocked until then.
    file.status = "cleanup_pending"
    audit(db, request, user.id, "UPLOAD_CANCEL", str(file.id))
    await db.commit()
    await invalidate_quota(user.id)
    if body is not None and body.reason is not None:
        await health.record_failure(db, connection.id, "upload_rejected")
    elif health.is_healthy(connection):
        # A cancel often follows a failed PUT, which NexusCloud cannot see: look for itself.
        connection_id = connection.id
        failed = False
        try:
            await asyncio.wait_for(
                provider_for(connection.provider).verify_connection(connection, decrypt_credentials(connection.encrypted_creds)),
                CHECK_TIMEOUT_SECONDS,
            )
        except Exception:
            failed = True
        await guard.record(db, connection, reads=1)
        if failed:
            await health.record_failure(db, connection_id, "check_failed")


@router.post("/confirm-upload/{file_id}", response_model=FileOut)
async def confirm_upload(file_id: UUID, request: Request, user: User = Depends(require_scope("storage:write")), db: AsyncSession = Depends(get_db)):
    user_id = user.id
    # Verify with the provider before taking row locks: cloud round-trips must not hold the user row.
    file, connection = await _file(db, user_id, file_id)
    if file.status == "active":
        return file
    if file.status != "pending" or file.upload_expires_at.replace(tzinfo=timezone.utc) <= datetime.now(timezone.utc):
        raise HTTPException(409, "Upload request has expired")
    # Detach the loaded rows so the rollback cannot expire them, and hold no transaction or connection during cloud I/O.
    db.expunge_all()
    await db.rollback()
    provider = provider_for(connection.provider)
    try:
        exists = await provider.exists(connection, decrypt_credentials(connection.encrypted_creds), file.object_key, file.id)
    except Exception:
        connection_id = connection.id
        await guard.record(db, connection, reads=1)
        await health.record_failure(db, connection_id, "verify_failed")
        raise HTTPException(502, "Could not verify cloud upload")
    if not exists:
        await guard.record(db, connection, reads=1)  # admission paid for the confirm that succeeds
        raise HTTPException(409, "Upload has not completed")
    if not isinstance(provider, LocalProvider):
        try:
            actual_size = await provider.size(connection, decrypt_credentials(connection.encrypted_creds), file.object_key, file.id)
        except Exception:
            connection_id = connection.id
            await guard.record(db, connection, reads=2)
            await health.record_failure(db, connection_id, "verify_failed")
            raise HTTPException(502, "Could not verify cloud object size")
        if actual_size != file.size_bytes:
            await guard.record(db, connection, reads=2)
            raise HTTPException(409, "Uploaded size differs from the declared size")
    # A cancel or another confirm may have won while we were talking to the provider.
    await db.scalar(select(User).where(User.id == user_id).with_for_update())
    file, _ = await _file(db, user_id, file_id, True)
    if file.status == "active":
        return file
    if file.status != "pending" or file.upload_expires_at.replace(tzinfo=timezone.utc) <= datetime.now(timezone.utc):
        raise HTTPException(409, "Upload is no longer pending")
    quota = await db.scalar(select(Quota).where(Quota.user_id == user_id).with_for_update())
    quota.used_bytes += file.size_bytes
    health.record_success(file.connection)
    file.status = "active"
    file.uploaded_at = datetime.now(timezone.utc)
    audit(db, request, user_id, "UPLOAD", str(file.id))
    await db.commit()
    await invalidate_quota(user_id)
    return file


@router.get("", response_model=list[FileOut])
async def list_files(user: User = Depends(require_scope("storage:read")), db: AsyncSession = Depends(get_db)):
    single = (await db.scalars(
        select(FileRecord).options(selectinload(FileRecord.connection))
        .where(FileRecord.user_id == user.id, FileRecord.status == "active", FileRecord.manifest_id.is_(None))
        .order_by(FileRecord.uploaded_at.desc())
    )).all()
    striped = (await db.scalars(
        select(FileManifest).where(FileManifest.user_id == user.id, FileManifest.status == "active")
        .order_by(FileManifest.uploaded_at.desc())
    )).all()
    return sorted([*single, *striped], key=lambda file: file.uploaded_at, reverse=True)


@router.get("/download/{file_id}")
async def download_file(file_id: UUID, request: Request, user: User = Depends(require_scope("storage:read")), db: AsyncSession = Depends(get_db)):
    file, connection = await _file(db, user.id, file_id)
    if file.status != "active":
        raise HTTPException(404, "File not found")
    try:
        url = await provider_for(connection.provider).download_url(
            connection, decrypt_credentials(connection.encrypted_creds), file.object_key, file.id
        )
    except Exception:
        connection_id = connection.id
        await db.rollback()
        await health.record_failure(db, connection_id, "download_url_failed")
        raise HTTPException(502, "Could not create cloud download URL")
    await guard.add_ops(db, connection, reads=1)  # one URL is counted as one GET
    audit(db, request, user.id, "DOWNLOAD", str(file.id))
    await db.commit()
    return {"download_url": url, "expires_in_seconds": 3600}


@router.delete("/{file_id}", status_code=204)
async def delete_file(file_id: UUID, request: Request, user: User = Depends(require_scope("storage:delete")), db: AsyncSession = Depends(get_db)):
    """204 means the object is gone, so it is safe to retry. While it may still exist: an error."""
    await db.scalar(select(User).where(User.id == user.id).with_for_update())
    file, connection = await _file(db, user.id, file_id, True)
    if file.status == "deleted":
        return  # Already done; deleted only ever follows a provider delete that succeeded.
    if file.status not in ("active", "deleting"):
        raise HTTPException(404, "File not found")
    if file.status == "active":
        # Persist delete intent before touching the cloud so a crash or provider failure is retried by the worker.
        file.status = "deleting"
        file.upload_expires_at = datetime.now(timezone.utc)
    audit(db, request, user.id, "DELETE", str(file.id))
    await db.commit()
    await invalidate_quota(user.id)
    try:
        await provider_for(connection.provider).delete(
            connection, decrypt_credentials(connection.encrypted_creds), file.object_key, file.id
        )
    except Exception:
        await health.record_failure(db, connection.id, "delete_failed")
        raise HTTPException(502, "Could not delete cloud object; cleanup will retry")
    await db.scalar(select(User).where(User.id == user.id).with_for_update())
    file = await db.scalar(
        select(FileRecord).where(FileRecord.id == file_id).with_for_update().execution_options(populate_existing=True)
    )
    if file.status != "deleting":
        return  # The cleanup worker finished this delete first.
    quota = await db.scalar(select(Quota).where(Quota.user_id == user.id).with_for_update())
    quota.used_bytes = max(0, quota.used_bytes - file.size_bytes)
    file.status = "deleted"
    await db.commit()
    await invalidate_quota(user.id)
