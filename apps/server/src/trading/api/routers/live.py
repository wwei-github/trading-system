"""M5 接口：真实通道准入、只读核账、受控实盘执行（F36/F37）。

浏览器只使用连接引用，不接触场所密钥；默认部署无真实凭据与委托能力。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ...deps import AuthContext, MarketContext, get_db, get_market_context, require_csrf, require_permission
from ...errors import AppError
from ...models import Account, LiveConnection
from ...security import has_permission
from ...services import live as live_service

router = APIRouter(prefix="/api/v1/markets/{market}", tags=["live"])


def _require_admin_live(auth: AuthContext) -> None:
    if auth.user.role != "admin" or not has_permission(auth.user.role, "manage_live"):
        raise AppError(403, "FORBIDDEN", "只有得到授权的管理员才能验证真实通道")


@router.get("/connections")
def list_connections(
    market: str,
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return live_service.list_connections(db, market=market)


class LiveAccountRequest(BaseModel):
    name: str
    initial_cash: str = "0"
    currency: str | None = None
    limits: dict[str, Any] | None = None
    reauthenticate: bool = False


@router.post("/live-accounts")
def create_live_account(
    market: str,
    payload: LiveAccountRequest,
    request: Request,
    auth: AuthContext = Depends(require_csrf),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _require_admin_live(auth)
    if ctx.environment != "LIVE":
        raise AppError(409, "ENVIRONMENT_ISOLATION", "实盘账户只能在实盘环境创建")
    account = live_service.create_live_account(db, market=market, payload=payload.model_dump(), user=auth.user)
    from .market import account_out

    return account_out(account).model_dump()


class ConnectionRequest(BaseModel):
    account_id: str
    venue: str
    product: str
    name: str | None = None
    approved: bool = False
    approved_market: str | None = None
    approved_product: str | None = None
    approved_account: str | None = None
    authorized_from: str | None = None
    authorized_until: str | None = None
    data_authorized: bool = False
    data_authorized_until: str | None = None
    compliance: dict[str, Any] = Field(default_factory=dict)
    credential_ref: str | None = None
    capabilities: list[str] = Field(default_factory=list)
    reauthenticate: bool = False


@router.post("/connections")
def register_connection(
    market: str,
    payload: ConnectionRequest,
    request: Request,
    auth: AuthContext = Depends(require_csrf),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _require_admin_live(auth)
    if ctx.environment != "LIVE":
        raise AppError(409, "ENVIRONMENT_ISOLATION", "真实通道只能在实盘环境登记")
    conn = live_service.register_connection(db, market=market, payload=payload.model_dump(), user=auth.user, request_id=getattr(request.state, "request_id", ""))
    return live_service.connection_out(conn)


@router.get("/connections/{connection_id}")
def get_connection(
    market: str,
    connection_id: str,
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    conn = db.get(LiveConnection, connection_id)
    if conn is None or conn.market != market:
        raise AppError(404, "NOT_FOUND", "连接不存在")
    return live_service.connection_out(conn)


@router.post("/connections/{connection_id}/verify")
def verify_connection(
    market: str,
    connection_id: str,
    request: Request,
    auth: AuthContext = Depends(require_csrf),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _require_admin_live(auth)
    if ctx.environment != "LIVE":
        raise AppError(409, "ENVIRONMENT_ISOLATION", "真实通道核验只能在实盘环境执行")
    conn = db.get(LiveConnection, connection_id)
    if conn is None or conn.market != market:
        raise AppError(404, "NOT_FOUND", "连接不存在")
    return live_service.verify_connection(db, conn=conn, user=auth.user, request_id=getattr(request.state, "request_id", ""))


class HeartbeatRequest(BaseModel):
    connected: bool = True


@router.post("/connections/{connection_id}/heartbeat")
def connection_heartbeat(
    market: str,
    connection_id: str,
    request: Request,
    body: HeartbeatRequest | None = None,
    auth: AuthContext = Depends(require_csrf),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """受控执行器心跳：失联后由预检与送单逻辑阻断新仓。"""
    _require_admin_live(auth)
    if ctx.environment != "LIVE":
        raise AppError(409, "ENVIRONMENT_ISOLATION", "连接心跳只能在实盘环境上报")
    conn = db.get(LiveConnection, connection_id)
    if conn is None or conn.market != market:
        raise AppError(404, "NOT_FOUND", "连接不存在")
    live_service.record_live_heartbeat(db, conn=conn, connected=(body.connected if body else True))
    return live_service.connection_out(conn)


@router.get("/connections/{connection_id}/status")
def connection_status(
    market: str,
    connection_id: str,
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    conn = db.get(LiveConnection, connection_id)
    if conn is None or conn.market != market:
        raise AppError(404, "NOT_FOUND", "连接不存在")
    out = live_service.connection_out(conn)
    out["heartbeat_fresh"] = live_service.heartbeat_fresh(conn)
    return out


@router.get("/accounts/{account_id}/live-status")
def account_live_status(
    market: str,
    account_id: str,
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    account = db.get(Account, account_id)
    if account is None or account.market != market:
        raise AppError(404, "NOT_FOUND", "账户不存在")
    if auth.user.role != "admin" and account_id not in (auth.user.account_ids or []):
        raise AppError(403, "ACCOUNT_FORBIDDEN", "无权访问该账户", {"account_id": account_id})
    conn = live_service.connection_for_account(db, account)
    reasons = live_service.admission_reasons(db, account=account, require_trade=True) if account.environment == "LIVE" else []
    return {
        "account_id": account.id,
        "environment": account.environment,
        "paused": account.paused,
        "pause_reason": account.pause_reason,
        "limits_version": account.limits_version,
        "connection": live_service.connection_out(conn) if conn else None,
        "admission": {"allowed": not reasons, "reasons": reasons},
        "heartbeat_fresh": live_service.heartbeat_fresh(conn),
    }
