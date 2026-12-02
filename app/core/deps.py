import uuid
from datetime import datetime, timedelta, timezone

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.api_keys import KEY_PREFIX, Scope, well_formed
from app.core.client_ip import client_ip
from app.core.ratelimit import limiter
from app.core.security import digest_token, parse_token
from app.db.models import AccessRevocation, ApiKey, User
from app.db.session import get_db

bearer = HTTPBearer(auto_error=False)
# last_used_at is rewritten at most this often, so a busy key does not write on every request.
LAST_USED_RESOLUTION = timedelta(minutes=1)


async def current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: AsyncSession = Depends(get_db),
) -> User:
    if credentials is None:
        raise HTTPException(401, "Authentication required")
    try:
        claims = parse_token(credentials.credentials, "access")
        user_id = uuid.UUID(claims["sub"])
    except (ValueError, KeyError):
        raise HTTPException(401, "Invalid or expired token")
    user = await db.get(User, user_id)
    if user is None or not user.is_active or user.token_version != claims.get("ver"):
        raise HTTPException(401, "Invalid or expired token")
    revoked = await db.scalar(select(AccessRevocation.id).where(AccessRevocation.jti_hash == digest_token(claims["jti"])))
    if revoked:
        raise HTTPException(401, "Invalid or expired token")
    request.state.user_id = str(user.id)
    return user


def require_scope(scope: Scope):
    """For storage routes: a login token as before, or an API key that holds `scope`.

    Every other route depends on `current_user`, which takes login tokens only, so a new route
    refuses keys unless it asks for a scope here.
    """

    async def dependency(
        request: Request,
        credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
        db: AsyncSession = Depends(get_db),
    ) -> User:
        if credentials is None or not credentials.credentials.startswith(KEY_PREFIX):
            return await current_user(request, credentials, db)
        return await _user_for_key(request, credentials.credentials, scope, db)

    return dependency


async def _user_for_key(request: Request, value: str, scope: str, db: AsyncSession) -> User:
    refused = HTTPException(401, "Invalid or expired token")  # unknown, expired and revoked look alike
    if not well_formed(value):
        raise refused
    key = await db.scalar(select(ApiKey).where(ApiKey.key_hash == digest_token(value)))
    now = datetime.now(timezone.utc)
    if key is None or key.revoked_at is not None or key.expires_at.replace(tzinfo=key.expires_at.tzinfo or timezone.utc) <= now:
        raise refused
    user = await db.get(User, key.user_id)
    if user is None or not user.is_active:
        raise refused
    request.state.user_id = str(user.id)
    request.state.api_key_id = key.id
    try:
        await limiter.check(f"apikey:{key.id}", key.rate_limit_per_minute)
    except HTTPException as exc:
        raise HTTPException(exc.status_code, exc.detail, headers={"Retry-After": "60"}) from None
    if scope not in key.scopes:
        audit(db, request, user.id, "API_KEY_SCOPE_DENIED", scope)
        await db.commit()
        raise HTTPException(403, f"This API key lacks the {scope} scope")
    last = key.last_used_at
    if last is None or now - last.replace(tzinfo=last.tzinfo or timezone.utc) >= LAST_USED_RESOLUTION:
        key.last_used_at = now
        await db.commit()
    return user


def audit(db: AsyncSession, request: Request, user_id: uuid.UUID, action: str, resource_id: str | None = None):
    from app.db.models import AuditLog
    db.add(AuditLog(
        user_id=user_id, action=action, resource_id=resource_id,
        ip_address=client_ip(request),
        user_agent=request.headers.get("user-agent", "")[:512],
        api_key_id=getattr(request.state, "api_key_id", None),
    ))
