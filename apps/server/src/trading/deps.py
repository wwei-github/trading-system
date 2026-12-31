"""FastAPI 依赖：数据库会话、当前用户、市场上下文、幂等、权限。"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from fastapi import Depends, Header, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import get_settings
from .db import get_sessionmaker
from .errors import AppError
from .models import IdempotencyRecord, User, UserSession
from .security import has_permission

VALID_MARKETS = {"cn", "crypto"}


def get_db() -> Session:
    session = get_sessionmaker()()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


@dataclass
class AuthContext:
    user: User
    session: UserSession
    csrf_token: str

    @property
    def permissions(self) -> set[str]:
        return __import__("trading.security", fromlist=["permissions_for"]).permissions_for(self.user.role)


def _load_auth(request: Request, db: Session) -> AuthContext:
    settings = get_settings()
    token = request.cookies.get(settings.cookie_name)
    if not token:
        raise AppError(401, "UNAUTHENTICATED", "未登录或会话已过期")
    session = db.get(UserSession, token)
    if session is None or session.revoked_at is not None:
        raise AppError(401, "UNAUTHENTICATED", "未登录或会话已过期")
    now = datetime.now(timezone.utc)
    expires = session.expires_at
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    if expires <= now:
        raise AppError(401, "UNAUTHENTICATED", "会话已过期")
    user = db.get(User, session.user_id)
    if user is None or not user.is_active:
        raise AppError(401, "UNAUTHENTICATED", "用户不存在或已停用")
    request.state.user = user
    request.state.session = session
    return AuthContext(user=user, session=session, csrf_token=session.csrf_token)


def require_auth(request: Request, db: Session = Depends(get_db)) -> AuthContext:
    return _load_auth(request, db)


def require_permission(permission: str) -> Callable[..., AuthContext]:
    def dependency(request: Request, db: Session = Depends(get_db)) -> AuthContext:
        auth = _load_auth(request, db)
        if not has_permission(auth.user.role, permission):
            raise AppError(403, "FORBIDDEN", "没有执行该操作的权限", {"permission": permission})
        return auth

    return dependency


def require_csrf(request: Request, auth: AuthContext = Depends(require_auth)) -> AuthContext:
    """写操作必须带与会话一致的 CSRF 头。"""
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return auth
    settings = get_settings()
    supplied = request.headers.get(settings.csrf_header, "")
    if not supplied or supplied != auth.csrf_token:
        raise AppError(403, "CSRF_FAILED", "CSRF 校验失败")
    return auth


@dataclass
class MarketContext:
    market: str
    environment: str
    account_id: str | None


def get_market_context(
    market: str,
    request: Request,
    auth: AuthContext = Depends(require_auth),
) -> MarketContext:
    if market not in VALID_MARKETS:
        raise AppError(404, "MARKET_NOT_FOUND", "未知市场", {"market": market})
    if market not in (auth.user.markets or []):
        raise AppError(403, "MARKET_FORBIDDEN", "无权访问该市场", {"market": market})
    environment = request.headers.get("X-Environment", "BACKTEST").upper()
    if environment not in ("BACKTEST", "PAPER", "LIVE"):
        raise AppError(422, "INVALID_ENVIRONMENT", "无效环境", {"environment": environment})
    account_id = request.headers.get("X-Account-Id") or None
    if account_id and account_id not in (auth.user.account_ids or []):
        # 账户未授权时按不可见处理；由具体资源校验再决定 404/403
        raise AppError(403, "ACCOUNT_FORBIDDEN", "无权访问该账户", {"account_id": account_id})
    request.state.market_context = MarketContext(market=market, environment=environment, account_id=account_id)
    return request.state.market_context


def check_resource_market(resource_market: str | None, market: str, resource_type: str = "resource") -> None:
    if resource_market != market:
        raise AppError(404, "NOT_FOUND", f"{resource_type} 不存在")


def require_account_access(auth: AuthContext, account_id: str | None, market: str | None = None) -> None:
    if account_id is None:
        return
    if account_id not in (auth.user.account_ids or []):
        raise AppError(403, "ACCOUNT_FORBIDDEN", "无权访问该账户", {"account_id": account_id})


def request_hash(payload: Any) -> str:
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


def check_idempotency(
    db: Session,
    *,
    request: Request,
    auth: AuthContext,
    market: str,
    resource: str,
    operation: str,
    payload: Any,
) -> tuple[IdempotencyRecord | None, str]:
    key = request.headers.get("Idempotency-Key")
    scope = f"{auth.user.id}:{get_settings().environment}:{market}:{resource}:{operation}"
    if not key:
        return None, scope
    record = db.execute(
        select(IdempotencyRecord).where(IdempotencyRecord.scope == scope, IdempotencyRecord.key == key)
    ).scalar_one_or_none()
    if record is not None:
        if record.request_hash != request_hash(payload):
            raise AppError(409, "IDEMPOTENCY_CONFLICT", "幂等键已用于不同请求", {"key": key})
        return record, scope
    return None, scope


def save_idempotency(
    db: Session,
    *,
    scope: str,
    key: str | None,
    payload: Any,
    status_code: int,
    body: dict[str, Any],
) -> None:
    if not key:
        return
    db.add(
        IdempotencyRecord(
            scope=scope,
            key=key,
            request_hash=request_hash(payload),
            status_code=status_code,
            response_body=body,
        )
    )


def replay_response(record: IdempotencyRecord) -> JSONResponse:
    return JSONResponse(status_code=record.status_code, content=record.response_body)


def idempotency_key(request: Request) -> str | None:
    return request.headers.get("Idempotency-Key")


def version_conflict(current: int, supplied: int | None) -> None:
    if supplied is not None and supplied != current:
        raise AppError(409, "VERSION_CONFLICT", "版本冲突，请刷新后重试", {"current": current, "supplied": supplied})
