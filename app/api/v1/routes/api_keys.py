"""Managing API keys. These routes take a login token only, so a key cannot make or change keys."""
from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.api_keys import SHOWN_CHARS, new_key
from app.core.deps import audit, current_user
from app.core.security import digest_token
from app.db.models import ApiKey, User
from app.db.session import get_db
from app.schemas import ApiKeyCreatedOut, ApiKeyIn, ApiKeyOut

router = APIRouter(prefix="/api-keys", tags=["api-keys"])
MAX_ACTIVE_KEYS = 20


@router.post("", response_model=ApiKeyCreatedOut, status_code=201)
async def create_key(body: ApiKeyIn, request: Request, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    # The user row lock keeps two requests from both passing the count.
    await db.scalar(select(User).where(User.id == user.id).with_for_update())
    now = datetime.now(timezone.utc)
    active = await db.scalar(select(func.count()).select_from(ApiKey).where(
        ApiKey.user_id == user.id, ApiKey.revoked_at.is_(None), ApiKey.expires_at > now
    ))
    if active >= MAX_ACTIVE_KEYS:
        raise HTTPException(409, "Too many active API keys. Revoke one first.")
    value = new_key()
    row = ApiKey(
        user_id=user.id, name=body.name, prefix=value[:SHOWN_CHARS], key_hash=digest_token(value),
        scopes=sorted(set(body.scopes)), rate_limit_per_minute=body.rate_limit_per_minute,
        expires_at=now + timedelta(days=body.expires_in_days), created_at=now,
    )
    db.add(row)
    await db.flush()
    audit(db, request, user.id, "API_KEY_CREATE", str(row.id))
    await db.commit()
    return ApiKeyCreatedOut(**ApiKeyOut.model_validate(row).model_dump(), key=value)


@router.get("", response_model=list[ApiKeyOut])
async def list_keys(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    return (await db.scalars(select(ApiKey).where(ApiKey.user_id == user.id).order_by(ApiKey.created_at.desc()))).all()


@router.delete("/{key_id}", status_code=204)
async def revoke_key(key_id: UUID, request: Request, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    row = await db.scalar(select(ApiKey).where(ApiKey.id == key_id, ApiKey.user_id == user.id).with_for_update())
    if row is None:
        raise HTTPException(404, "API key not found")
    if row.revoked_at is None:
        row.revoked_at = datetime.now(timezone.utc)
        audit(db, request, user.id, "API_KEY_REVOKE", str(row.id))
        await db.commit()
