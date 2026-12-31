"""M3 接口：行情连接、模拟账户、部署、订单、持仓、对账、概览、处置、告警、审计（F23–F32）。"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ...deps import (
    AuthContext,
    MarketContext,
    check_idempotency,
    get_db,
    get_market_context,
    replay_response,
    require_csrf,
    require_permission,
    save_idempotency,
    version_conflict,
)
from ...errors import AppError
from ...events import audit, emit_event
from ...models import (
    Account,
    Alert,
    AuditLog,
    Deployment,
    FeedConnection,
    Fill,
    Instrument,
    LedgerEntry,
    Order,
    Position,
    Reconciliation,
    ServiceHeartbeat,
)
from ...services import paper as paper_service
from ...services.instruments import find_instrument, seed_instruments

router = APIRouter(prefix="/api/v1/markets/{market}", tags=["paper"])


def _account_or_404(db: Session, market: str, account_id: str, auth: AuthContext | None = None, environment: str | None = None) -> Account:
    acc = db.get(Account, account_id)
    if acc is None or acc.market != market:
        raise AppError(404, "NOT_FOUND", "账户不存在")
    if auth is not None and auth.user.role != "admin" and account_id not in (auth.user.account_ids or []):
        raise AppError(403, "ACCOUNT_FORBIDDEN", "无权访问该账户", {"account_id": account_id})
    if environment is not None:
        if environment == "LIVE" and acc.environment != "LIVE":
            raise AppError(409, "ENVIRONMENT_ISOLATION", "实盘环境只能访问实盘账户", {"account_id": account_id})
        if environment in ("PAPER", "BACKTEST") and acc.environment == "LIVE":
            raise AppError(409, "ENVIRONMENT_ISOLATION", "模拟环境不能访问实盘账户，请切换到实盘环境", {"account_id": account_id})
    return acc


def _order_out(o: Order) -> dict[str, Any]:
    return {
        "id": o.id,
        "market": o.market,
        "account_id": o.account_id,
        "deployment_id": o.deployment_id,
        "decision_id": o.decision_id,
        "instrument_id": o.instrument_id,
        "strategy": o.strategy,
        "side": o.side,
        "order_type": o.order_type,
        "quantity": str(o.quantity),
        "filled_quantity": str(o.filled_quantity),
        "price": str(o.price) if o.price is not None else None,
        "stop_price": str(o.stop_price) if o.stop_price is not None else None,
        "status": o.status,
        "client_order_id": o.client_order_id,
        "reason": o.reason,
        "version": o.version,
        "detail": o.detail,
        "environment": o.environment,
        "connection_id": o.connection_id,
        "created_at": o.created_at.isoformat(),
        "updated_at": o.updated_at.isoformat(),
    }


def _fill_out(f: Fill) -> dict[str, Any]:
    return {
        "id": f.id,
        "order_id": f.order_id,
        "instrument_id": f.instrument_id,
        "venue_fill_id": f.venue_fill_id,
        "quantity": str(f.quantity),
        "price": str(f.price),
        "fee": str(f.fee),
        "fee_currency": f.fee_currency,
        "occurred_at": f.occurred_at.isoformat(),
        "environment": f.environment,
    }


def _position_out(db: Session, p: Position) -> dict[str, Any]:
    inst = db.get(Instrument, p.instrument_id)
    mark = None
    feed = db.execute(select(FeedConnection).where(FeedConnection.market == p.market)).scalars().first()
    if feed and feed.last_quote:
        try:
            quote_symbol = str(feed.last_quote.get("symbol", ""))
            if inst is None or quote_symbol in (inst.symbol, inst.id):
                mark = Decimal(str(feed.last_quote.get("price", "0")))
        except Exception:
            mark = None
    pnl = (mark - p.avg_cost) * p.quantity if mark is not None and p.quantity > 0 else None
    return {
        "id": p.id,
        "market": p.market,
        "account_id": p.account_id,
        "instrument_id": p.instrument_id,
        "symbol": inst.symbol if inst else p.instrument_id,
        "strategy": p.strategy,
        "deployment_id": p.deployment_id,
        "quantity": str(p.quantity),
        "available_quantity": str(p.available_quantity),
        "frozen_quantity": str(p.frozen_quantity),
        "avg_cost": str(p.avg_cost),
        "mark_price": str(mark) if mark is not None else None,
        "unrealized_pnl": str(pnl) if pnl is not None else None,
        "stop_price": str(p.stop_price) if p.stop_price is not None else None,
        "target_price": str(p.target_price) if p.target_price is not None else None,
        "protection_status": p.protection_status,
        "protection_source": p.protection_source,
        "protection_quantity": str(p.protection_quantity),
        "last_verified_at": p.last_verified_at.isoformat() if p.last_verified_at else None,
        "status": p.status,
        "exit_blocked": p.exit_blocked,
        "exit_block_reason": p.exit_block_reason,
        "exit_blocked_since": p.exit_blocked_since.isoformat() if p.exit_blocked_since else None,
        "version": p.version,
        "environment": p.environment,
    }


# ------------------------------------------------------------
# F24 模拟账户与限额
# ------------------------------------------------------------


class PaperAccountRequest(BaseModel):
    name: str
    initial_cash: str = "100000.00"
    currency: str | None = None
    limits: dict[str, Any] | None = None
    environment: str | None = None


@router.post("/paper-accounts")
def create_paper_account(
    market: str,
    payload: PaperAccountRequest,
    request: Request,
    auth: AuthContext = Depends(require_csrf),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from ...security import has_permission

    if not has_permission(auth.user.role, "manage_account"):
        raise AppError(403, "FORBIDDEN", "没有创建模拟账户的权限")
    if ctx.environment == "LIVE" or payload.environment == "LIVE":
        raise AppError(409, "ENVIRONMENT_ISOLATION", "模拟环境不能创建实盘账户，实盘账户需独立审批")
    existing, scope = check_idempotency(db, request=request, auth=auth, market=market, resource="paper-accounts", operation="create", payload=payload.model_dump())
    if existing is not None:
        return replay_response(existing)
    account = paper_service.create_paper_account(db, market=market, payload=payload.model_dump(), user=auth.user)
    # 管理员创建的账户自动授权给自己
    if account.id not in (auth.user.account_ids or []):
        auth.user.account_ids = [*(auth.user.account_ids or []), account.id]
    from .market import account_out

    out = account_out(account).model_dump()
    save_idempotency(db, scope=scope, key=request.headers.get("Idempotency-Key"), payload=payload.model_dump(), status_code=200, body=out)
    return out


@router.get("/accounts/{account_id}/limits")
def get_limits(
    market: str,
    account_id: str,
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    account = _account_or_404(db, market, account_id, auth, ctx.environment)
    return {"account_id": account.id, "limits": account.limits, "version": account.limits_version}


class LimitsRequest(BaseModel):
    limits: dict[str, Any]
    version: int | None = None
    reason: str = ""
    reauthenticate: bool = False


@router.put("/accounts/{account_id}/limits")
def put_limits(
    market: str,
    account_id: str,
    payload: LimitsRequest,
    request: Request,
    auth: AuthContext = Depends(require_csrf),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    account = _account_or_404(db, market, account_id, auth, ctx.environment)
    paper_service.update_limits(db, account=account, payload=payload.model_dump(), user=auth.user, request_id=getattr(request.state, "request_id", ""))
    return {"account_id": account.id, "limits": account.limits, "version": account.limits_version}


# ------------------------------------------------------------
# F23 行情连接
# ------------------------------------------------------------


@router.get("/feeds")
def list_feeds(
    market: str,
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    paper_service.ensure_sample_feed(db, market)
    db.flush()
    rows = list(db.execute(select(FeedConnection).where(FeedConnection.market == market)).scalars())
    return {"items": [paper_service.feed_out(f) for f in rows], "next_cursor": None}


class FeedAction(BaseModel):
    action: str
    payload: dict[str, Any] = Field(default_factory=dict)


@router.post("/feeds/{feed_id}/simulate")
def simulate_feed(
    market: str,
    feed_id: str,
    body: FeedAction,
    request: Request,
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    feed = db.get(FeedConnection, feed_id)
    if feed is None or feed.market != market:
        raise AppError(404, "NOT_FOUND", "行情连接不存在")
    paper_service.simulate_feed_event(db, market=market, action=body.action, payload=body.payload, request_id=getattr(request.state, "request_id", ""))
    return paper_service.feed_out(feed)


@router.post("/feeds/{feed_id}/repairs")
def repair_feed(
    market: str,
    feed_id: str,
    request: Request,
    body: dict[str, Any] | None = None,
    auth: AuthContext = Depends(require_csrf),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    feed = db.get(FeedConnection, feed_id)
    if feed is None or feed.market != market:
        raise AppError(404, "NOT_FOUND", "行情连接不存在")
    if not any(p in auth.permissions for p in ("reconcile", "manage_account", "manage_deployment")):
        raise AppError(403, "FORBIDDEN", "没有修复行情的权限")
    task = paper_service.request_repair(db, feed=feed, payload=body or {}, user=auth.user)
    return {"feed": paper_service.feed_out(feed), "task": task}


# ------------------------------------------------------------
# F25 部署
# ------------------------------------------------------------


class DeploymentRequest(BaseModel):
    account_id: str
    name: str | None = None
    instruments: list[str] = Field(default_factory=list)
    strategy_versions: dict[str, str] | None = None
    effective_at: str | None = None
    environment: str | None = None
    reauthenticate: bool = False
    confirmed_limits_version: int | None = None
    confirmed_strategy_versions: dict[str, str] | None = None


@router.get("/deployments")
def list_deployments(
    market: str,
    account_id: str | None = None,
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    stmt = select(Deployment).where(Deployment.market == market)
    if ctx.environment == "LIVE":
        stmt = stmt.where(Deployment.environment == "LIVE")
    else:
        stmt = stmt.where(Deployment.environment != "LIVE")
    if account_id:
        stmt = stmt.where(Deployment.account_id == account_id)
    rows = list(db.execute(stmt.order_by(Deployment.created_at.desc())).scalars())
    return {"items": [paper_service.deployment_out(d) for d in rows], "next_cursor": None}


@router.post("/deployments")
def create_deployment(
    market: str,
    payload: DeploymentRequest,
    request: Request,
    auth: AuthContext = Depends(require_permission("manage_deployment")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    # 模拟环境无法通过请求参数启用实盘，反之亦然
    if payload.environment and payload.environment.upper() != ctx.environment:
        raise AppError(409, "ENVIRONMENT_ISOLATION", "请求环境与当前环境不一致，禁止跨环境启用实盘", {"requested": payload.environment, "current": ctx.environment})
    account = _account_or_404(db, market, payload.account_id, auth, ctx.environment)
    seed_instruments(db, market)
    # 将标的引用（代码/别名）解析为永久 ID
    instruments = []
    for ref in payload.instruments:
        inst = find_instrument(db, market, ref)
        if inst is None:
            raise AppError(422, "INSTRUMENT_NOT_FOUND", f"找不到标的 {ref}")
        instruments.append(inst.id)
    data = {**payload.model_dump(), "instruments": instruments}
    if account.environment == "LIVE" or ctx.environment == "LIVE":
        from ...services import live as live_service

        if account.environment != "LIVE":
            raise AppError(409, "ENVIRONMENT_ISOLATION", "实盘部署必须绑定实盘账户")
        if payload.strategy_versions is None:
            from ...services.strategy_versions import ensure_default_versions

            defaults = ensure_default_versions(db, market)
            strategy_versions = {"A": defaults[0].id, "B": defaults[1].id, "PORTFOLIO": defaults[2].id}
        else:
            strategy_versions = payload.strategy_versions
            from ...models import StrategyVersion

            for key in ("A", "B"):
                ref = strategy_versions.get(key)
                if ref:
                    sv = db.get(StrategyVersion, ref)
                    if sv is None or sv.market != market or sv.status != "FROZEN":
                        raise AppError(422, "INVALID_STRATEGY_VERSION", f"{key} 版本不存在或未冻结")
        checks = live_service.create_live_deployment_checks(db, account=account, instruments=instruments)
        dep = live_service.create_live_deployment(
            db,
            account=account,
            payload=data,
            user=auth.user,
            market=market,
            instruments=instruments,
            strategy_versions=strategy_versions,
            checks=checks,
        )
        return paper_service.deployment_out(dep)
    dep = paper_service.create_deployment(db, market=market, account=account, payload=data, user=auth.user)
    return paper_service.deployment_out(dep)


class DeploymentStartRequest(BaseModel):
    reauthenticate: bool = False
    confirmed_limits_version: int | None = None
    confirmed_strategy_versions: dict[str, str] | None = None


@router.post("/deployments/{deployment_id}/start")
def start_deployment(
    market: str,
    deployment_id: str,
    request: Request,
    body: DeploymentStartRequest | None = None,
    auth: AuthContext = Depends(require_permission("manage_deployment")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    dep = db.get(Deployment, deployment_id)
    if dep is None or dep.market != market:
        raise AppError(404, "NOT_FOUND", "部署不存在")
    if dep.environment == "LIVE":
        from ...services import live as live_service

        live_service.start_live_deployment(db, dep=dep, payload=(body.model_dump() if body else {}), user=auth.user, request_id=getattr(request.state, "request_id", ""))
    else:
        if ctx.environment == "LIVE":
            raise AppError(409, "ENVIRONMENT_ISOLATION", "实盘环境不能启动模拟部署")
        paper_service.start_deployment(db, dep=dep, user=auth.user)
    return paper_service.deployment_out(dep)


@router.post("/deployments/{deployment_id}/rollback")
def rollback_deployment(
    market: str,
    deployment_id: str,
    request: Request,
    auth: AuthContext = Depends(require_permission("manage_deployment")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    dep = db.get(Deployment, deployment_id)
    if dep is None or dep.market != market:
        raise AppError(404, "NOT_FOUND", "部署不存在")
    if dep.environment == "LIVE":
        from ...services import live as live_service

        live_service.stop_live_deployment(db, dep=dep, user=auth.user, request_id=getattr(request.state, "request_id", ""))
        return paper_service.deployment_out(dep)
    new_dep = paper_service.rollback_deployment(db, dep=dep, user=auth.user)
    return paper_service.deployment_out(new_dep)


# ------------------------------------------------------------
# F26 订单与成交
# ------------------------------------------------------------


class OrderRequest(BaseModel):
    account_id: str
    instrument: str
    strategy: str = "A"
    side: str = "BUY"
    quantity: str
    price: str
    stop_price: str | None = None
    target_price: str | None = None
    fill_ratio: float = 1.0
    deployment_id: str | None = None


@router.post("/orders")
def create_order(
    market: str,
    payload: OrderRequest,
    request: Request,
    auth: AuthContext = Depends(require_csrf),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    if not any(p in auth.permissions for p in ("manage_account", "manage_deployment", "run_backtest")):
        raise AppError(403, "FORBIDDEN", "没有提交模拟委托的权限")
    account = _account_or_404(db, market, payload.account_id, auth, ctx.environment)
    seed_instruments(db, market)
    inst = find_instrument(db, market, payload.instrument)
    if inst is None:
        raise AppError(404, "NOT_FOUND", "标的不存在")
    if payload.side not in ("BUY", "SELL"):
        raise AppError(422, "INVALID_SIDE", "方向只能是 BUY 或 SELL")
    if not 0 < payload.fill_ratio <= 1:
        raise AppError(422, "INVALID_FILL_RATIO", "成交比例必须在 (0, 1]")
    dep = db.get(Deployment, payload.deployment_id) if payload.deployment_id else None
    try:
        qty = Decimal(payload.quantity)
        price = Decimal(payload.price)
        stop = Decimal(payload.stop_price) if payload.stop_price else None
        target = Decimal(payload.target_price) if payload.target_price else None
    except Exception:
        raise AppError(422, "INVALID_DECIMAL", "数量或价格格式非法")
    if qty <= 0 or price <= 0:
        raise AppError(422, "INVALID_ORDER", "数量和价格必须为正")
    if account.environment == "LIVE":
        from ...services import live as live_service

        if dep is None and payload.side == "BUY":
            raise AppError(409, "SINGLE_WRITER_REQUIRED", "实盘开仓必须绑定持有租约的运行中部署")
        order = live_service.execute_live_order(
            db,
            account=account,
            deployment=dep,
            instrument=inst,
            strategy=payload.strategy,
            side=payload.side,
            quantity=qty,
            price=price,
            stop_price=stop,
            target_price=target,
            user=auth.user,
        )
        return _order_out(order)
    order = paper_service.create_plan_order(db, account=account, deployment=dep, instrument=inst, strategy=payload.strategy, side=payload.side, quantity=qty, price=price, stop_price=stop, target_price=target)
    paper_service.execute_order(db, order=order, fill_ratio=payload.fill_ratio, user=auth.user)
    return _order_out(order)


@router.get("/accounts/{account_id}/orders")
def list_orders(
    market: str,
    account_id: str,
    status: str | None = None,
    strategy: str | None = None,
    instrument_id: str | None = None,
    deployment_id: str | None = None,
    limit: int = Query(100, le=500),
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    account = _account_or_404(db, market, account_id, auth, ctx.environment)
    stmt = select(Order).where(Order.market == market, Order.account_id == account.id, Order.environment == account.environment)
    if status:
        stmt = stmt.where(Order.status == status)
    if strategy:
        stmt = stmt.where(Order.strategy == strategy)
    if instrument_id:
        stmt = stmt.where(Order.instrument_id == instrument_id)
    if deployment_id:
        stmt = stmt.where(Order.deployment_id == deployment_id)
    rows = list(db.execute(stmt.order_by(Order.created_at.desc()).limit(limit)).scalars())
    return {"items": [_order_out(o) for o in rows], "next_cursor": None}


@router.get("/orders/{order_id}")
def get_order(
    market: str,
    order_id: str,
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    order = db.get(Order, order_id)
    if order is None or order.market != market:
        raise AppError(404, "NOT_FOUND", "委托不存在")
    return _order_out(order)


@router.get("/orders/{order_id}/fills")
def list_order_fills(
    market: str,
    order_id: str,
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    order = db.get(Order, order_id)
    if order is None or order.market != market:
        raise AppError(404, "NOT_FOUND", "委托不存在")
    rows = list(db.execute(select(Fill).where(Fill.order_id == order.id).order_by(Fill.occurred_at)).scalars())
    return {"items": [_fill_out(f) for f in rows], "next_cursor": None}


@router.post("/orders/{order_id}/cancel")
def cancel_order_endpoint(
    market: str,
    order_id: str,
    request: Request,
    auth: AuthContext = Depends(require_permission("cancel_order")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    order = db.get(Order, order_id)
    if order is None or order.market != market:
        raise AppError(404, "NOT_FOUND", "委托不存在")
    if order.environment == "LIVE":
        from ...services import live as live_service

        live_service.cancel_live_order(db, order=order, user=auth.user)
    else:
        paper_service.cancel_order(db, order=order, user=auth.user)
    audit(db, actor_id=auth.user.id, actor_name=auth.user.username, action="order.cancel_requested", resource_type="order", resource_id=order.id, market=market, request_id=getattr(request.state, "request_id", ""))
    return _order_out(order)


class UnknownRequest(BaseModel):
    action: str = "mark_unknown"


@router.post("/orders/{order_id}/unknown")
def mark_order_unknown(
    market: str,
    order_id: str,
    body: UnknownRequest,
    request: Request,
    auth: AuthContext = Depends(require_csrf),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    order = db.get(Order, order_id)
    if order is None or order.market != market:
        raise AppError(404, "NOT_FOUND", "委托不存在")
    paper_service.mark_order_unknown(db, order=order)
    return _order_out(order)


# ------------------------------------------------------------
# F27 持仓与保护
# ------------------------------------------------------------


@router.get("/accounts/{account_id}/positions")
def list_positions(
    market: str,
    account_id: str,
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    account = _account_or_404(db, market, account_id, auth, ctx.environment)
    rows = list(db.execute(select(Position).where(Position.account_id == account.id, Position.environment == account.environment, Position.status != "FLAT")).scalars())
    return {"items": [_position_out(db, p) for p in rows], "next_cursor": None}


@router.get("/positions/{position_id}/protection")
def get_protection(
    market: str,
    position_id: str,
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    pos = db.get(Position, position_id)
    if pos is None or pos.market != market:
        raise AppError(404, "NOT_FOUND", "持仓不存在")
    return {
        "position_id": pos.id,
        "protection_status": pos.protection_status,
        "protection_source": pos.protection_source,
        "protection_quantity": str(pos.protection_quantity),
        "stop_price": str(pos.stop_price) if pos.stop_price is not None else None,
        "target_price": str(pos.target_price) if pos.target_price is not None else None,
        "last_verified_at": pos.last_verified_at.isoformat() if pos.last_verified_at else None,
        "exit_blocked": pos.exit_blocked,
        "exit_block_reason": pos.exit_block_reason,
    }


class TriggerRequest(BaseModel):
    price: str
    reason: str = "STOP"


@router.post("/positions/{position_id}/trigger")
def trigger_exit(
    market: str,
    position_id: str,
    body: TriggerRequest,
    request: Request,
    auth: AuthContext = Depends(require_csrf),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    if not any(p in auth.permissions for p in ("manage_account", "manage_deployment", "run_backtest")):
        raise AppError(403, "FORBIDDEN", "没有触发退出的权限")
    pos = db.get(Position, position_id)
    if pos is None or pos.market != market:
        raise AppError(404, "NOT_FOUND", "持仓不存在")
    if pos.environment == "LIVE":
        from ...services import live as live_service

        res = live_service.apply_live_exit(db, position=pos, price=Decimal(body.price), reason=body.reason, user=auth.user)
    else:
        res = paper_service.apply_stop_trigger(db, position=pos, price=Decimal(body.price), reason=body.reason, user=auth.user)
    return {"position": _position_out(db, pos), "result": res}


class ExitRequest(BaseModel):
    reason: str = "MANUAL"
    price: str | None = None


@router.post("/positions/{position_id}/exit")
def request_exit(
    market: str,
    position_id: str,
    request: Request,
    body: ExitRequest | None = None,
    auth: AuthContext = Depends(require_permission("request_exit")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    pos = db.get(Position, position_id)
    if pos is None or pos.market != market:
        raise AppError(404, "NOT_FOUND", "持仓不存在")
    price = Decimal(body.price) if body and body.price else (pos.stop_price or pos.avg_cost)
    if pos.environment == "LIVE":
        from ...services import live as live_service

        res = live_service.apply_live_exit(db, position=pos, price=price, reason=(body.reason if body else "MANUAL"), user=auth.user)
    else:
        res = paper_service.apply_stop_trigger(db, position=pos, price=price, reason=(body.reason if body else "MANUAL"), user=auth.user)
    audit(db, actor_id=auth.user.id, actor_name=auth.user.username, action="position.exit_requested", resource_type="position", resource_id=pos.id, market=market, request_id=getattr(request.state, "request_id", ""), after=res)
    return {"position": _position_out(db, pos), "result": res}


@router.get("/accounts/{account_id}/ledger")
def account_ledger(
    market: str,
    account_id: str,
    limit: int = Query(200, le=1000),
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    account = _account_or_404(db, market, account_id, auth, ctx.environment)
    rows = list(db.execute(select(LedgerEntry).where(LedgerEntry.account_id == account.id).order_by(LedgerEntry.id.desc()).limit(limit)).scalars())
    return {
        "account_id": account.id,
        "cash": str(paper_service.account_cash(db, account)),
        "items": [
            {
                "seq": e.seq,
                "entry_type": e.entry_type,
                "instrument_id": e.instrument_id,
                "currency": e.currency,
                "quantity": str(e.quantity),
                "amount": str(e.amount),
                "balance_after": str(e.balance_after) if e.balance_after is not None else None,
                "detail": e.detail,
                "created_at": e.created_at.isoformat(),
            }
            for e in rows
        ],
        "next_cursor": None,
    }


# ------------------------------------------------------------
# F28 对账
# ------------------------------------------------------------


@router.get("/accounts/{account_id}/reconciliations")
def list_reconciliations(
    market: str,
    account_id: str,
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    account = _account_or_404(db, market, account_id, auth, ctx.environment)
    rows = list(db.execute(select(Reconciliation).where(Reconciliation.account_id == account.id).order_by(Reconciliation.created_at.desc()).limit(100)).scalars())
    return {"items": [_rec_out(r) for r in rows], "next_cursor": None}


def _rec_out(r: Reconciliation) -> dict[str, Any]:
    return {
        "id": r.id,
        "account_id": r.account_id,
        "status": r.status,
        "trigger": r.trigger,
        "differences": r.differences,
        "snapshot_before": r.snapshot_before,
        "snapshot_after": r.snapshot_after,
        "resolved": r.resolved,
        "resolution_note": r.resolution_note,
        "venue_snapshot": r.venue_snapshot,
        "created_at": r.created_at.isoformat(),
    }


class ReconcileRequest(BaseModel):
    trigger: str = "manual"
    external: dict[str, Any] | None = None


@router.post("/accounts/{account_id}/reconciliations")
def run_reconciliation(
    market: str,
    account_id: str,
    request: Request,
    body: ReconcileRequest | None = None,
    auth: AuthContext = Depends(require_permission("reconcile")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    account = _account_or_404(db, market, account_id, auth, ctx.environment)
    external = body.external if body else None
    venue_snapshot = None
    if account.environment == "LIVE":
        from ...services import live as live_service

        live_external, live_snapshot = live_service.venue_snapshot_for_account(db, account=account)
        if live_external is not None:
            external = live_external
            venue_snapshot = live_snapshot
        elif external is None:
            raise AppError(409, "CONNECTION_MISSING", "实盘账户缺少已验证连接，无法获取场所快照")
    rec = paper_service.reconcile(db, account=account, trigger=(body.trigger if body else "manual"), user=auth.user, external=external, venue_snapshot=venue_snapshot)
    return _rec_out(rec)


class ResolveRequest(BaseModel):
    note: str


@router.post("/reconciliations/{rec_id}/resolve")
def resolve_reconciliation(
    market: str,
    rec_id: str,
    body: ResolveRequest,
    request: Request,
    auth: AuthContext = Depends(require_permission("reconcile")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    rec = db.get(Reconciliation, rec_id)
    if rec is None or rec.market != market:
        raise AppError(404, "NOT_FOUND", "对账记录不存在")
    paper_service.resolve_reconciliation(db, rec=rec, note=body.note, user=auth.user)
    return _rec_out(rec)


# ------------------------------------------------------------
# F29 概览
# ------------------------------------------------------------


@router.get("/overview")
def get_overview(
    market: str,
    account_id: str | None = None,
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return paper_service.overview(db, market=market, user=auth.user, account_id=account_id)


# ------------------------------------------------------------
# F30 暂停与恢复
# ------------------------------------------------------------


class PauseRequest(BaseModel):
    reason: str = "manual"


@router.post("/accounts/{account_id}/pause")
def pause_account(
    market: str,
    account_id: str,
    request: Request,
    body: PauseRequest | None = None,
    auth: AuthContext = Depends(require_permission("pause_resume")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    account = _account_or_404(db, market, account_id, auth, ctx.environment)
    paper_service.pause_account(db, account=account, reason=(body.reason if body else "manual"), user=auth.user, request_id=getattr(request.state, "request_id", ""))
    from .market import account_out

    return account_out(account).model_dump()


class ResumeRequest(BaseModel):
    reauthenticate: bool = False
    confirmed_limits_version: int | None = None
    confirmed_strategy_versions: dict[str, str] | None = None


@router.post("/accounts/{account_id}/resume")
def resume_account(
    market: str,
    account_id: str,
    request: Request,
    body: ResumeRequest | None = None,
    auth: AuthContext = Depends(require_permission("pause_resume")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    account = _account_or_404(db, market, account_id, auth, ctx.environment)
    if account.environment == "LIVE":
        from ...services import live as live_service

        live_service.resume_live_account(db, account=account, payload=(body.model_dump() if body else {}), user=auth.user, request_id=getattr(request.state, "request_id", ""))
    else:
        paper_service.resume_account(db, account=account, user=auth.user, request_id=getattr(request.state, "request_id", ""))
    from .market import account_out

    return account_out(account).model_dump()


# ------------------------------------------------------------
# F31 告警
# ------------------------------------------------------------


def _alert_out(a: Alert) -> dict[str, Any]:
    return {
        "id": a.id,
        "market": a.market,
        "account_id": a.account_id,
        "alert_key": a.alert_key,
        "alert_type": a.alert_type,
        "severity": a.severity,
        "resource_type": a.resource_type,
        "resource_id": a.resource_id,
        "message": a.message,
        "count": a.count,
        "status": a.status,
        "first_seen_at": a.first_seen_at.isoformat(),
        "last_seen_at": a.last_seen_at.isoformat(),
        "acked_by": a.acked_by,
        "acked_at": a.acked_at.isoformat() if a.acked_at else None,
        "resolved_at": a.resolved_at.isoformat() if a.resolved_at else None,
        "timeline": a.timeline,
    }


@router.get("/alerts")
def list_alerts(
    market: str,
    status: str | None = None,
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    stmt = select(Alert).where(Alert.market == market)
    if status:
        stmt = stmt.where(Alert.status == status)
    rows = list(db.execute(stmt.order_by(Alert.last_seen_at.desc()).limit(200)).scalars())
    active = [a for a in rows if a.status in ("ACTIVE", "ACKED")]
    return {"items": [_alert_out(a) for a in rows], "unread": sum(1 for a in active if a.status == "ACTIVE"), "next_cursor": None}


@router.post("/alerts/{alert_id}/ack")
def ack_alert(
    market: str,
    alert_id: str,
    request: Request,
    auth: AuthContext = Depends(require_permission("ack_alert")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    alert = db.get(Alert, alert_id)
    if alert is None or alert.market != market:
        raise AppError(404, "NOT_FOUND", "告警不存在")
    if alert.status == "ACTIVE":
        alert.status = "ACKED"
        alert.acked_by = auth.user.id
        alert.acked_at = datetime.now(timezone.utc)
        alert.timeline = [*(alert.timeline or []), {"at": alert.acked_at.isoformat(), "event": "acked", "by": auth.user.username}]
        audit(db, actor_id=auth.user.id, actor_name=auth.user.username, action="alert.acked", resource_type="alert", resource_id=alert.id, market=market, request_id=getattr(request.state, "request_id", ""))
        emit_event(db, event_type="alert.changed", market=market, resource_id=alert.id, payload={"status": alert.status}, environment="PAPER", account_id=alert.account_id)
        db.flush()
    return _alert_out(alert)


# ------------------------------------------------------------
# F32 审计与运行状态
# ------------------------------------------------------------


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise AppError(422, "INVALID_TIME", "时间格式非法", {"value": value})
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


@router.get("/audit-events")
def list_audit_events(
    market: str,
    actor: str | None = None,
    action: str | None = None,
    request_id: str | None = None,
    since: str | None = None,
    until: str | None = None,
    limit: int = Query(100, le=500),
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    stmt = select(AuditLog).where(AuditLog.market == market)
    if actor:
        stmt = stmt.where(AuditLog.actor_name == actor)
    if action:
        stmt = stmt.where(AuditLog.action == action)
    if request_id:
        stmt = stmt.where(AuditLog.request_id == request_id)
    start = _parse_dt(since)
    end = _parse_dt(until)
    if start:
        stmt = stmt.where(AuditLog.created_at >= start)
    if end:
        stmt = stmt.where(AuditLog.created_at <= end)
    rows = list(db.execute(stmt.order_by(AuditLog.id.desc()).limit(limit)).scalars())
    return {
        "items": [
            {
                "id": r.id,
                "actor_id": r.actor_id,
                "actor_name": r.actor_name,
                "action": r.action,
                "market": r.market,
                "resource_type": r.resource_type,
                "resource_id": r.resource_id,
                "request_id": r.request_id,
                "reason": r.reason,
                "before": _mask(r.before),
                "after": _mask(r.after),
                "result": r.result,
                "created_at": r.created_at.isoformat(),
            }
            for r in rows
        ],
        "next_cursor": None,
    }


def _mask(data: dict[str, Any] | None) -> dict[str, Any] | None:
    if data is None:
        return None
    out = {}
    for k, v in data.items():
        if any(s in k.lower() for s in ("password", "token", "secret", "key")):
            out[k] = "***"
        else:
            out[k] = v
    return out


@router.get("/operations/status")
def operations_status(
    market: str,
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return paper_service.operations_status(db, market=market)
