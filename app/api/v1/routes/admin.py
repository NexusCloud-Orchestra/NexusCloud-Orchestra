"""Operator endpoints. They cover every user's connections, so only ids in ADMIN_USER_IDS may use
them. They take a login token; API keys are refused, as on every route without a scope."""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.deps import current_user
from app.db.models import User
from app.db.session import get_db
from app.schemas import BackendReportOut
from app.services import guard

router = APIRouter(prefix="/admin", tags=["admin"])


async def operator(user: User = Depends(current_user)) -> User:
    # Ids, not email addresses: sign-up does not check that an address belongs to anyone.
    if user.id not in settings.admin_user_ids:
        raise HTTPException(403, "Operator access required")
    return user


@router.get("/backends", response_model=BackendReportOut)
async def backends(_: User = Depends(operator), db: AsyncSession = Depends(get_db)):
    """Free-tier guard: usage against caps for each backend this month. Estimates."""
    return await guard.usage_report(db)
