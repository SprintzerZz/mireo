from __future__ import annotations

import hashlib

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import ExternalConnection, User, UserDevice, utc_now
from app.db.session import get_db
from app.proactive.scheduler import ensure_user_policy
from app.schemas.cards import DeviceBindRequest, DevLoginRequest, DevLoginResponse
from app.security.auth import create_access_token, get_current_user

router = APIRouter(prefix="/api/v1", tags=["auth"])


@router.post("/auth/dev-login", response_model=DevLoginResponse)
async def dev_login(req: DevLoginRequest, db: AsyncSession = Depends(get_db)):
    """Phase 1 development login endpoint for local & Flutter client testing."""
    settings = get_settings()
    if not settings.allow_dev_login:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Dev login disabled")

    phone_hash = hashlib.sha256(req.phone.strip().encode("utf-8")).hexdigest()
    user = await db.scalar(select(User).where(User.phone_hash == phone_hash))
    if user is None:
        user = User(phone_hash=phone_hash, nickname=req.nickname.strip())
        db.add(user)
        await db.flush()
    await ensure_user_policy(db, user.id)
    await db.commit()

    return DevLoginResponse(
        user_id=str(user.id),
        nickname=user.nickname,
        access_token=create_access_token(user.id),
    )


@router.get("/auth/me")
async def get_me(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    conns = list(
        (
            await db.scalars(
                select(ExternalConnection).where(ExternalConnection.user_id == current_user.id)
            )
        ).all()
    )
    return {
        "user_id": str(current_user.id),
        "nickname": current_user.nickname,
        "role": getattr(current_user, "role", "user"),
        "timezone": current_user.timezone,
        "connections": [
            {
                "provider": c.provider,
                "status": c.status,
                "scopes": c.scopes_json,
                "updated_at": c.updated_at.isoformat(),
            }
            for c in conns
        ],
    }


@router.post("/devices/bind")
async def bind_device(
    req: DeviceBindRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    existing = await db.scalar(select(UserDevice).where(UserDevice.push_cid == req.push_cid))
    if existing is None:
        dev = UserDevice(
            user_id=current_user.id,
            push_cid=req.push_cid,
            platform=req.platform,
            app_version=req.app_version,
            is_active=True,
        )
        db.add(dev)
    else:
        existing.user_id = current_user.id
        existing.platform = req.platform
        existing.app_version = req.app_version
        existing.is_active = True
        existing.updated_at = utc_now()
    await db.commit()
    return {"bound": True, "push_cid": req.push_cid, "platform": req.platform}
