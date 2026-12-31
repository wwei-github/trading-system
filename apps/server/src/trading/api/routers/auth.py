"""登录、会话、用户初始化（F02）。"""
from __future__ import annotations

import secrets
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ...config import get_settings
from ...deps import AuthContext, get_db, require_auth, require_csrf
from ...errors import AppError
from ...events import audit
from ...models import User, UserSession, new_id, utcnow
from ...security import (
    hash_password,
    new_csrf_token,
    new_token,
    permissions_for,
    session_expiry,
    verify_password,
)

router = APIRouter(prefix="/api/v1", tags=["auth"])


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=200)


class UserOut(BaseModel):
    id: str
    username: str
    display_name: str
    role: str
    markets: list[str]
    account_ids: list[str]
    permissions: list[str]


class SessionOut(BaseModel):
    user: UserOut
    csrf_token: str
    expires_at: str


def _user_out(user: User) -> UserOut:
    return UserOut(
        id=user.id,
        username=user.username,
        display_name=user.display_name,
        role=user.role,
        markets=list(user.markets or []),
        account_ids=list(user.account_ids or []),
        permissions=sorted(permissions_for(user.role)),
    )


@router.post("/session")
def login(payload: LoginRequest, request: Request, response: Response, db: Session = Depends(get_db)) -> SessionOut:
    user = db.execute(select(User).where(User.username == payload.username)).scalar_one_or_none()
    if user is None or not user.is_active or not verify_password(payload.password, user.password_hash):
        audit(
            db,
            actor_id=user.id if user else None,
            actor_name=payload.username,
            action="auth.login_failed",
            resource_type="user",
            resource_id=user.id if user else payload.username,
            request_id=getattr(request.state, "request_id", ""),
            result="failed",
        )
        db.commit()
        raise AppError(401, "INVALID_CREDENTIALS", "用户名或密码错误")
    token = new_token()
    csrf = new_csrf_token()
    session = UserSession(
        id=token,
        user_id=user.id,
        csrf_token=csrf,
        expires_at=session_expiry(),
        last_seen_at=utcnow(),
    )
    db.add(session)
    audit(
        db,
        actor_id=user.id,
        actor_name=user.username,
        action="auth.login",
        resource_type="session",
        resource_id=token[:8],
        request_id=getattr(request.state, "request_id", ""),
    )
    settings = get_settings()
    response.set_cookie(
        key=settings.cookie_name,
        value=token,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        max_age=settings.session_ttl_seconds,
        path="/",
    )
    return SessionOut(
        user=_user_out(user),
        csrf_token=csrf,
        expires_at=session.expires_at.isoformat(),
    )


@router.get("/session")
def get_current_session(auth: AuthContext = Depends(require_auth)) -> SessionOut:
    expires = auth.session.expires_at
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    return SessionOut(user=_user_out(auth.user), csrf_token=auth.csrf_token, expires_at=expires.isoformat())


@router.delete("/session")
def logout(
    request: Request,
    response: Response,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    auth.session.revoked_at = datetime.now(timezone.utc)
    audit(
        db,
        actor_id=auth.user.id,
        actor_name=auth.user.username,
        action="auth.logout",
        resource_type="session",
        resource_id=auth.session.id[:8],
        request_id=getattr(request.state, "request_id", ""),
    )
    response.delete_cookie(get_settings().cookie_name, path="/")
    return {"status": "ok"}


class InitAdminRequest(BaseModel):
    username: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=8, max_length=200)
    display_name: str = ""
    markets: list[str] = Field(default_factory=lambda: ["cn", "crypto"])


@router.post("/admin/bootstrap")
def bootstrap_admin(payload: InitAdminRequest, db: Session = Depends(get_db)) -> dict[str, str]:
    """首次管理员初始化命令；已有用户时拒绝。"""
    existing = db.execute(select(User).limit(1)).scalar_one_or_none()
    if existing is not None:
        raise AppError(409, "ALREADY_INITIALIZED", "系统已初始化")
    user = User(
        id=new_id("usr"),
        username=payload.username,
        display_name=payload.display_name or payload.username,
        password_hash=hash_password(payload.password),
        role="admin",
        markets=payload.markets,
        account_ids=[],
    )
    db.add(user)
    db.flush()
    audit(db, actor_id=None, actor_name="bootstrap", action="user.bootstrap_admin", resource_type="user", resource_id=user.id)
    return {"id": user.id, "username": user.username}
