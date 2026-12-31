"""模拟交易核心：账户限额、行情连接、部署、模拟撮合、持仓保护、对账、告警与审计（F23–F32）。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import ROUND_DOWN, Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..adapters.markets import rules_for
from ..errors import AppError
from ..events import audit, emit_event
from ..models import (
    Account,
    AccountLimitVersion,
    Alert,
    Deployment,
    FeedConnection,
    Fill,
    Instrument,
    LedgerEntry,
    Order,
    Position,
    Reconciliation,
    ServiceHeartbeat,
    new_id,
    utcnow,
)
from ..security import has_permission

DEFAULT_LIMITS = {
    "max_account_risk": "10000",
    "max_single_risk": "1000",
    "max_position_pct": "0.3",
    "max_orders_per_day": "20",
    "slippage": "0.01",
    "quote_max_age_seconds": "60",
    "plan_ttl_seconds": "300",
}


# ------------------------------------------------------------
# 审计与告警
# ------------------------------------------------------------


def _alert(
    db: Session,
    *,
    market: str,
    account_id: str | None,
    alert_key: str,
    alert_type: str,
    severity: str,
    resource_type: str,
    resource_id: str,
    message: str,
    payload: dict[str, Any] | None = None,
    environment: str = "PAPER",
) -> Alert:
    existing = db.execute(
        select(Alert).where(Alert.market == market, Alert.alert_key == alert_key, Alert.status.in_(["ACTIVE", "ACKED"]))
    ).scalars().first()
    now = utcnow()
    if existing is not None:
        existing.count += 1
        existing.last_seen_at = now
        existing.message = message
        existing.timeline = [*(existing.timeline or []), {"at": now.isoformat(), "event": "occurred", "count": existing.count}]
        emit_event(db, event_type="risk.alert", market=market, resource_id=existing.id, payload={"alert_type": alert_type, "severity": severity, "message": message, "count": existing.count}, environment=environment, account_id=account_id)
        db.flush()
        return existing
    alert = Alert(
        id=new_id("alt"),
        market=market,
        account_id=account_id,
        alert_key=alert_key,
        alert_type=alert_type,
        severity=severity,
        resource_type=resource_type,
        resource_id=resource_id,
        message=message,
        count=1,
        status="ACTIVE",
        first_seen_at=now,
        last_seen_at=now,
        timeline=[{"at": now.isoformat(), "event": "occurred"}],
    )
    db.add(alert)
    db.flush()
    emit_event(db, event_type="risk.alert", market=market, resource_id=alert.id, payload={"alert_type": alert_type, "severity": severity, "message": message}, environment=environment, account_id=account_id)
    return alert


def resolve_alert(db: Session, *, market: str, alert_key: str, evidence: str = "") -> Alert | None:
    alert = db.execute(
        select(Alert).where(Alert.market == market, Alert.alert_key == alert_key, Alert.status.in_(["ACTIVE", "ACKED"]))
    ).scalars().first()
    if alert is None:
        return None
    now = utcnow()
    alert.status = "RESOLVED"
    alert.resolved_at = now
    alert.timeline = [*(alert.timeline or []), {"at": now.isoformat(), "event": "resolved", "evidence": evidence}]
    emit_event(db, event_type="alert.changed", market=market, resource_id=alert.id, payload={"status": "RESOLVED"}, environment="PAPER", account_id=alert.account_id)
    return alert


# ------------------------------------------------------------
# F24 模拟账户与限额
# ------------------------------------------------------------


def create_paper_account(db: Session, *, market: str, payload: dict[str, Any], user: Any) -> Account:
    name = (payload.get("name") or "").strip()
    if not name:
        raise AppError(422, "VALIDATION_ERROR", "账户名称不能为空")
    try:
        initial = Decimal(str(payload.get("initial_cash", "0")))
    except Exception:
        raise AppError(422, "INVALID_AMOUNT", "初始资金格式非法")
    if initial <= 0:
        raise AppError(422, "INVALID_AMOUNT", "初始资金必须为正")
    limits = {**DEFAULT_LIMITS, **(payload.get("limits") or {})}
    _validate_limits(limits)
    currency = payload.get("currency") or ("CNY" if market == "cn" else "USDT")
    # 重复创建只入账一次：同名同市场同初始资金视为同一账户
    existing = db.execute(
        select(Account).where(Account.market == market, Account.name == name, Account.kind == "PAPER")
    ).scalars().first()
    if existing is not None:
        return existing
    account = Account(
        id=new_id("acc"),
        market=market,
        name=name,
        kind="PAPER",
        environment="PAPER",
        currency=currency,
        status="ACTIVE",
        initial_cash=initial,
        limits=limits,
        limits_version=1,
        version=1,
    )
    db.add(account)
    db.flush()
    db.add(AccountLimitVersion(account_id=account.id, version=1, limits=limits, created_by=user.id, reason="初始配置"))
    db.add(
        LedgerEntry(
            market=market,
            account_id=account.id,
            seq=1,
            entry_type="CASH",
            currency=currency,
            quantity=Decimal(0),
            amount=initial,
            balance_after=initial,
            detail={"reason": "INITIAL_DEPOSIT"},
        )
    )
    if user.role != "admin":
        user.account_ids = [*(user.account_ids or []), account.id]
    audit(db, actor_id=user.id, actor_name=user.username, action="paper_account.created", resource_type="account", resource_id=account.id, market=market, after={"name": name, "initial_cash": str(initial)})
    return account


def _validate_limits(limits: dict[str, Any]) -> None:
    required = ["max_account_risk", "max_single_risk"]
    for key in required:
        if key not in limits or limits[key] in (None, ""):
            raise AppError(422, "MISSING_LIMIT", f"缺少限额 {key}", {"limit": key})
    for key, value in limits.items():
        try:
            dec = Decimal(str(value))
        except Exception:
            raise AppError(422, "INVALID_LIMIT", f"限额 {key} 必须为数字", {"limit": key})
        if dec < 0:
            raise AppError(422, "NEGATIVE_LIMIT", f"限额 {key} 不能为负数", {"limit": key})
    if Decimal(str(limits["max_single_risk"])) > Decimal(str(limits["max_account_risk"])):
        raise AppError(422, "INVALID_LIMIT", "单笔限额不能大于账户限额")


def update_limits(db: Session, *, account: Account, payload: dict[str, Any], user: Any, request_id: str = "") -> Account:
    if not has_permission(user.role, "manage_limits"):
        raise AppError(403, "FORBIDDEN", "没有调整限额的权限")
    supplied_version = payload.get("version")
    if supplied_version is not None and int(supplied_version) != account.limits_version:
        raise AppError(409, "VERSION_CONFLICT", "版本冲突，请刷新后重试", {"current": account.limits_version, "supplied": supplied_version})
    if payload.get("reauthenticate") is not True:
        raise AppError(403, "REAUTH_REQUIRED", "提额需要再次验证身份")
    new_limits = {**(account.limits or {}), **(payload.get("limits") or {})}
    _validate_limits(new_limits)
    before = dict(account.limits or {})
    account.limits = new_limits
    account.limits_version += 1
    account.version += 1
    db.add(AccountLimitVersion(account_id=account.id, version=account.limits_version, limits=new_limits, created_by=user.id, reason=payload.get("reason", "")))
    audit(db, actor_id=user.id, actor_name=user.username, action="account.limits_updated", resource_type="account", resource_id=account.id, market=account.market, request_id=request_id, reason=payload.get("reason", ""), before=before, after=new_limits)
    return account


def account_cash(db: Session, account: Account) -> Decimal:
    last = db.execute(
        select(LedgerEntry).where(LedgerEntry.account_id == account.id).order_by(LedgerEntry.id.desc()).limit(1)
    ).scalar_one_or_none()
    if last is None or last.balance_after is None:
        return account.initial_cash
    return Decimal(last.balance_after)


def append_ledger(db: Session, *, account: Account, entry_type: str, currency: str, quantity: Decimal, amount: Decimal, instrument_id: str | None = None, detail: dict[str, Any] | None = None) -> LedgerEntry:
    current = account_cash(db, account)
    new_balance = current + amount
    last = db.execute(select(LedgerEntry).where(LedgerEntry.account_id == account.id).order_by(LedgerEntry.id.desc()).limit(1)).scalar_one_or_none()
    seq = (last.seq + 1) if last else 1
    entry = LedgerEntry(
        market=account.market,
        account_id=account.id,
        seq=seq,
        entry_type=entry_type,
        instrument_id=instrument_id,
        currency=currency,
        quantity=quantity,
        amount=amount,
        balance_after=new_balance,
        detail=detail or {},
    )
    db.add(entry)
    db.flush()
    return entry


# ------------------------------------------------------------
# F23 行情连接
# ------------------------------------------------------------


def ensure_sample_feed(db: Session, market: str) -> FeedConnection:
    feed = db.execute(select(FeedConnection).where(FeedConnection.market == market)).scalars().first()
    if feed is None:
        feed = FeedConnection(
            id=new_id("feed"),
            market=market,
            name="样例行情流" if market == "cn" else "样例行情流（现货）",
            kind="sample",
            status="CONNECTED",
            last_heartbeat_at=utcnow(),
            last_final_at=utcnow(),
            last_quote={"symbol": "600519" if market == "cn" else "BTCUSDT", "price": "100.00" if market == "cn" else "42000.00", "at": utcnow().isoformat()},
        )
        db.add(feed)
        db.flush()
    return feed


def feed_out(feed: FeedConnection) -> dict[str, Any]:
    return {
        "id": feed.id,
        "market": feed.market,
        "name": feed.name,
        "kind": feed.kind,
        "status": feed.status,
        "last_heartbeat_at": feed.last_heartbeat_at.isoformat() if feed.last_heartbeat_at else None,
        "last_final_at": feed.last_final_at.isoformat() if feed.last_final_at else None,
        "last_quote": feed.last_quote,
        "missing_ranges": feed.missing_ranges,
        "repair_tasks": feed.repair_tasks,
        "paused_new_positions": feed.paused_new_positions,
        "pause_reason": feed.pause_reason,
        "cursor": feed.cursor,
    }


def simulate_feed_event(db: Session, *, market: str, action: str, payload: dict[str, Any], request_id: str = "") -> FeedConnection:
    """模拟行情事件：heartbeat / disconnect / maintenance / gap / reconnect。"""
    feed = ensure_sample_feed(db, market)
    now = utcnow()
    if action == "heartbeat":
        feed.last_heartbeat_at = now
        feed.cursor += 1
        feed.last_quote = {"symbol": payload.get("symbol", "600519" if market == "cn" else "BTCUSDT"), "price": str(payload.get("price", "100.00" if market == "cn" else "42000.00")), "at": now.isoformat()}
    elif action == "disconnect":
        feed.status = "DISCONNECTED"
        feed.paused_new_positions = True
        feed.pause_reason = "行情断流"
        _alert(db, market=market, account_id=None, alert_key=f"{market}:feed:{feed.id}", alert_type="FEED_DISCONNECTED", severity="CRITICAL", resource_type="feed", resource_id=feed.id, message="行情断流，已暂停受影响标的新仓")
    elif action == "maintenance":
        feed.status = "MAINTENANCE"
        feed.paused_new_positions = True
        feed.pause_reason = "场所维护"
    elif action == "gap":
        start = payload.get("start_at") or (now - timedelta(hours=1)).isoformat()
        end = payload.get("end_at") or now.isoformat()
        feed.missing_ranges = [*(feed.missing_ranges or []), {"start_at": start, "end_at": end}]
        feed.paused_new_positions = True
        feed.pause_reason = "数据缺口"
        feed.status = "DISCONNECTED"
        _alert(db, market=market, account_id=None, alert_key=f"{market}:feed:{feed.id}", alert_type="FEED_GAP", severity="CRITICAL", resource_type="feed", resource_id=feed.id, message="行情缺口，暂停新仓")
    elif action == "reconnect":
        feed.status = "CONNECTED"
        feed.last_heartbeat_at = now
        feed.paused_new_positions = False
        feed.pause_reason = None
        resolve_alert(db, market=market, alert_key=f"{market}:feed:{feed.id}", evidence="reconnected")
    else:
        raise AppError(422, "INVALID_FEED_ACTION", "未知行情事件")
    feed.updated_at = now
    emit_event(db, event_type="feed.changed", market=market, resource_id=feed.id, payload={"status": feed.status, "paused": feed.paused_new_positions}, environment="PAPER")
    audit(db, actor_id=None, actor_name="feed", action=f"feed.{action}", resource_type="feed", resource_id=feed.id, market=market, request_id=request_id)
    db.flush()
    return feed


def request_repair(db: Session, *, feed: FeedConnection, payload: dict[str, Any], user: Any) -> dict[str, Any]:
    """缺口修复：只恢复状态，不补发错过的计划。"""
    ranges = payload.get("ranges") or feed.missing_ranges or []
    task = {"id": new_id("rep"), "ranges": ranges, "status": "COMPLETED", "requested_by": user.username if user else "system", "completed_at": utcnow().isoformat()}
    feed.repair_tasks = [*(feed.repair_tasks or []), task]
    feed.missing_ranges = []
    if feed.status in ("DISCONNECTED", "REPAIRING"):
        feed.status = "CONNECTED"
        feed.paused_new_positions = False
        feed.pause_reason = None
        feed.last_heartbeat_at = utcnow()
        resolve_alert(db, market=feed.market, alert_key=f"{feed.market}:feed:{feed.id}", evidence="repair completed")
    emit_event(db, event_type="feed.changed", market=feed.market, resource_id=feed.id, payload={"status": feed.status, "repaired": True}, environment="PAPER")
    audit(db, actor_id=user.id if user else None, actor_name=user.username if user else "system", action="feed.repair_requested", resource_type="feed", resource_id=feed.id, market=feed.market, after={"ranges": ranges})
    db.flush()
    return task


# ------------------------------------------------------------
# F25 部署与在线决策
# ------------------------------------------------------------


def create_deployment(db: Session, *, market: str, account: Account, payload: dict[str, Any], user: Any) -> Deployment:
    if account.environment != "PAPER":
        raise AppError(409, "ENVIRONMENT_ISOLATION", "模拟执行器只处理模拟账户，实盘需使用独立准入流程")
    instruments = payload.get("instruments") or []
    if not instruments:
        raise AppError(422, "VALIDATION_ERROR", "必须指定标的池")
    if payload.get("strategy_versions") is None:
        from .strategy_versions import ensure_default_versions

        defaults = ensure_default_versions(db, market)
        strategy_versions = {"A": defaults[0].id, "B": defaults[1].id, "PORTFOLIO": defaults[2].id}
    else:
        strategy_versions = payload["strategy_versions"]
        for key in ("A", "B"):
            ref = strategy_versions.get(key)
            if ref:
                from ..models import StrategyVersion

                sv = db.get(StrategyVersion, ref)
                if sv is None or sv.market != market or sv.status != "FROZEN":
                    raise AppError(422, "INVALID_STRATEGY_VERSION", f"{key} 版本不存在或未冻结")
    # 同一账户同一标的同时只能有一个有效部署
    active = db.execute(
        select(Deployment).where(Deployment.account_id == account.id, Deployment.status.in_(["PAUSED", "WARMING", "RUNNING", "BLOCKED"]))
    ).scalars().all()
    for dep in active:
        overlap = set(dep.instruments or []) & set(instruments)
        if overlap:
            raise AppError(409, "DEPLOYMENT_CONFLICT", "同一账户同一标的同时只能有一个有效部署", {"conflict": sorted(overlap), "deployment_id": dep.id})
    checks = run_prechecks(db, market=market, account=account, instruments=instruments)
    dep = Deployment(
        id=new_id("dep"),
        market=market,
        account_id=account.id,
        name=payload.get("name") or f"{account.name} · {', '.join(instruments)}",
        instruments=instruments,
        strategy_versions=strategy_versions,
        portfolio_version=strategy_versions.get("PORTFOLIO"),
        status="PAUSED",
        effective_at=utcnow(),
        checks=checks,
        checkpoint={"last_close_at": None, "env": "WAIT"},
        created_by=user.id,
    )
    db.add(dep)
    db.flush()
    audit(db, actor_id=user.id, actor_name=user.username, action="deployment.created", resource_type="deployment", resource_id=dep.id, market=market, after={"account_id": account.id, "instruments": instruments, "status": "PAUSED"})
    emit_event(db, event_type="deployment.changed", market=market, resource_id=dep.id, payload={"status": dep.status}, environment="PAPER", account_id=account.id)
    return dep


def run_prechecks(db: Session, *, market: str, account: Account, instruments: list[str]) -> dict[str, Any]:
    from ..models import DatasetManifest

    feed = ensure_sample_feed(db, market)
    datasets = list(db.execute(select(DatasetManifest).where(DatasetManifest.market == market)).scalars())
    covered: set[str] = set()
    max_rows = 0
    for ds in datasets:
        covered.update(ds.instruments or [])
        max_rows = max(max_rows, ds.row_count or 0)
    data_coverage = bool(datasets) and (not instruments or all(i in covered for i in instruments))
    checks: dict[str, Any] = {
        "account_active": account.status == "ACTIVE",
        "limits_configured": all((account.limits or {}).get(k) for k in ("max_account_risk", "max_single_risk")),
        "feed_connected": feed.status == "CONNECTED" and not feed.paused_new_positions,
        "data_coverage": data_coverage,
        "warmup": max_rows >= 200 if instruments else True,
        "reconciled": True,
    }
    last_rec = db.execute(
        select(Reconciliation).where(Reconciliation.account_id == account.id).order_by(Reconciliation.created_at.desc()).limit(1)
    ).scalar_one_or_none()
    if last_rec is not None and last_rec.status == "DIFF" and not last_rec.resolved:
        checks["reconciled"] = False
    checks["passed"] = all(checks.values())
    return checks


def start_deployment(db: Session, *, dep: Deployment, user: Any) -> Deployment:
    if dep.environment != "PAPER":
        raise AppError(409, "ENVIRONMENT_ISOLATION", "模拟执行器不能启动实盘部署")
    account = db.get(Account, dep.account_id)
    if account is None or account.environment != "PAPER":
        raise AppError(409, "ENVIRONMENT_ISOLATION", "模拟部署必须绑定模拟账户")
    checks = run_prechecks(db, market=dep.market, account=account, instruments=dep.instruments)
    dep.checks = checks
    if not checks["passed"]:
        dep.status = "PAUSED"
        emit_event(db, event_type="deployment.changed", market=dep.market, resource_id=dep.id, payload={"status": dep.status, "checks": checks}, environment="PAPER", account_id=dep.account_id)
        raise AppError(409, "PRECHECK_FAILED", "部署检查未通过，保持暂停", {"checks": checks})
    dep.status = "RUNNING"
    dep.started_at = utcnow()
    dep.version += 1
    audit(db, actor_id=user.id, actor_name=user.username, action="deployment.started", resource_type="deployment", resource_id=dep.id, market=dep.market, after={"status": "RUNNING"})
    emit_event(db, event_type="deployment.changed", market=dep.market, resource_id=dep.id, payload={"status": dep.status}, environment="PAPER", account_id=dep.account_id)
    db.flush()
    return dep


def rollback_deployment(db: Session, *, dep: Deployment, user: Any) -> Deployment:
    """回滚只影响新计划，已有持仓按原版本退出。"""
    if dep.environment != "PAPER":
        raise AppError(409, "ENVIRONMENT_ISOLATION", "模拟执行器不能回滚实盘部署")
    dep.status = "STOPPED"
    dep.version += 1
    new_dep = Deployment(
        id=new_id("dep"),
        market=dep.market,
        account_id=dep.account_id,
        name=f"{dep.name} · 回滚",
        instruments=dep.instruments,
        strategy_versions=dep.strategy_versions,
        portfolio_version=dep.portfolio_version,
        status="PAUSED",
        rollback_of=dep.id,
        checks=run_prechecks(db, market=dep.market, account=db.get(Account, dep.account_id), instruments=dep.instruments),
        created_by=user.id,
    )
    db.add(new_dep)
    audit(db, actor_id=user.id, actor_name=user.username, action="deployment.rolled_back", resource_type="deployment", resource_id=dep.id, market=dep.market, after={"new_deployment_id": new_dep.id})
    emit_event(db, event_type="deployment.changed", market=dep.market, resource_id=dep.id, payload={"status": "STOPPED"}, environment="PAPER", account_id=dep.account_id)
    db.flush()
    return new_dep


def deployment_out(dep: Deployment) -> dict[str, Any]:
    return {
        "id": dep.id,
        "market": dep.market,
        "account_id": dep.account_id,
        "name": dep.name,
        "instruments": dep.instruments,
        "strategy_versions": dep.strategy_versions,
        "portfolio_version": dep.portfolio_version,
        "status": dep.status,
        "effective_at": dep.effective_at.isoformat() if dep.effective_at else None,
        "version": dep.version,
        "rollback_of": dep.rollback_of,
        "checks": dep.checks,
        "checkpoint": dep.checkpoint,
        "started_at": dep.started_at.isoformat() if dep.started_at else None,
        "environment": dep.environment,
        "connection_id": dep.connection_id,
        "limits_version": dep.limits_version,
        "approval": dep.approval,
    }


# ------------------------------------------------------------
# F26/F27 模拟撮合、委托、成交、持仓与保护
# ------------------------------------------------------------


def _rules_for_instrument(instrument: Any, market: str):
    return rules_for(
        instrument.rules if instrument else {},
        market,
        price_tick=getattr(instrument, "price_tick", Decimal("0.01")),
        quantity_step=getattr(instrument, "quantity_step", Decimal("1")),
        min_notional=getattr(instrument, "min_notional", Decimal("0")),
    )


def create_plan_order(
    db: Session,
    *,
    account: Account,
    deployment: Deployment | None,
    instrument: Any,
    strategy: str,
    side: str,
    quantity: Decimal,
    price: Decimal,
    stop_price: Decimal | None = None,
    target_price: Decimal | None = None,
    decision_id: str | None = None,
) -> Order:
    """先持久化发送意图（SUBMITTING + 稳定客户订单号），再进入撮合。"""
    if account.environment != "PAPER":
        raise AppError(409, "ENVIRONMENT_ISOLATION", "模拟执行器不能为实盘账户创建计划")
    client_order_id = f"ts-{account.id[:8]}-{new_id('c')}"
    order = Order(
        id=new_id("ord"),
        market=account.market,
        account_id=account.id,
        deployment_id=deployment.id if deployment else None,
        decision_id=decision_id,
        instrument_id=instrument.id,
        strategy=strategy,
        side=side,
        order_type="MARKET",
        quantity=quantity,
        price=price,
        stop_price=stop_price,
        status="SUBMITTING",
        client_order_id=client_order_id,
        detail={"target_price": str(target_price) if target_price is not None else None},
        environment="PAPER",
    )
    db.add(order)
    db.flush()
    return order


def execute_order(db: Session, *, order: Order, fill_ratio: float = 1.0, user: Any | None = None, venue_fill_id: str | None = None) -> Order:
    """模拟撮合：去重成交、单事务更新仓位/账本/预留/事件。"""
    if order.environment != "PAPER":
        raise AppError(409, "ENVIRONMENT_ISOLATION", "模拟执行器拒绝处理实盘委托，禁止跨环境转发")
    late_fill = False
    if order.status == "CANCELLED" and venue_fill_id and order.filled_quantity < order.quantity:
        # 撤单前已发生、回报迟到的成交仍入账，但不再改变已撤状态
        late_fill = True
    elif order.status in ("FILLED", "CANCELLED", "REJECTED", "EXPIRED", "UNKNOWN"):
        return order
    if venue_fill_id:
        dup = db.execute(select(Fill).where(Fill.market == order.market, Fill.venue_fill_id == venue_fill_id)).scalars().first()
        if dup is not None:
            # 重复回报：不重复入账、不增加仓位
            return order
    account = db.get(Account, order.account_id)
    instrument = db.get(Instrument, order.instrument_id)
    rules = _rules_for_instrument(instrument, order.market)
    feed = ensure_sample_feed(db, order.market)
    # 暂停/断流/对账差异时阻止新开仓（退出不受阻）
    if order.side == "BUY":
        if account.paused:
            order.status = "REJECTED"
            order.reason = "ACCOUNT_PAUSED"
            db.flush()
            return order
        if feed.paused_new_positions:
            order.status = "REJECTED"
            order.reason = "FEED_PAUSED"
            db.flush()
            return order
        if _has_unresolved_diff(db, account.id):
            order.status = "REJECTED"
            order.reason = "RECONCILIATION_REQUIRED"
            db.flush()
            return order
    # 挂单状态
    if not late_fill:
        order.status = "WORKING"
    order.version += 1
    db.flush()
    # 确定成交数量
    remaining = order.quantity - order.filled_quantity
    if remaining <= 0:
        order.status = "FILLED"
        return order
    fill_qty = (remaining * Decimal(str(fill_ratio)) / rules.quantity_step).to_integral_value(rounding=ROUND_DOWN) * rules.quantity_step
    if order.side == "SELL" and fill_ratio >= 1.0:
        # 只能卖出可用/可卖数量
        pos = db.execute(select(Position).where(Position.account_id == account.id, Position.instrument_id == order.instrument_id, Position.status != "FLAT")).scalars().first()
        if pos is not None:
            fill_qty = min(fill_qty, pos.available_quantity)
            if fill_qty <= 0:
                order.status = "REJECTED"
                order.reason = pos.exit_block_reason or "T_PLUS_ONE"
                db.flush()
                return order
    if fill_qty <= 0:
        return order
    price = order.price or Decimal(0)
    if price <= 0:
        order.status = "REJECTED"
        order.reason = "INVALID_PRICE"
        return order
    notional = price * fill_qty
    # 费用：A 股从现金扣；现货从基础资产扣（买入少入账、卖出少得基础资产）
    if order.market == "crypto" and rules.fee_asset == "base":
        # 基础资产计价：费额 = 成交数量 * 费率
        fee = max(Decimal(0), fill_qty * rules.fee_rate)
    else:
        fee = max(rules.min_fee, notional * rules.fee_rate)
    cash = account_cash(db, account)
    if order.side == "BUY":
        if cash < notional + fee:
            order.status = "REJECTED"
            order.reason = "INSUFFICIENT_CASH"
            db.flush()
            return order
    feed.last_quote = {"symbol": instrument.symbol if instrument else order.instrument_id, "price": str(price), "at": utcnow().isoformat()}
    feed.cursor += 1
    fill = Fill(
        id=new_id("fill"),
        market=order.market,
        account_id=account.id,
        order_id=order.id,
        instrument_id=order.instrument_id,
        venue_fill_id=venue_fill_id or new_id("vf"),
        quantity=fill_qty,
        price=price,
        fee=fee,
        fee_currency=rules.fee_asset if order.market == "crypto" else account.currency,
        occurred_at=utcnow(),
    )
    db.add(fill)
    order.filled_quantity += fill_qty
    if late_fill:
        order.status = "CANCELLED"
        order.detail = {**(order.detail or {}), "late_fill_recorded": str(fill_qty)}
    elif order.filled_quantity >= order.quantity:
        order.status = "FILLED"
    else:
        order.status = "PARTIAL"
    now = utcnow()
    if order.side == "BUY":
        net_base = fill_qty - (fee if rules.fee_asset == "base" else Decimal(0))
        cash_delta = -(notional + (Decimal(0) if rules.fee_asset == "base" else fee))
        append_ledger(db, account=account, entry_type="CASH", currency=account.currency, quantity=Decimal(0), amount=cash_delta, instrument_id=order.instrument_id, detail={"side": "BUY", "price": str(price), "order_id": order.id, "fill_id": fill.id})
        append_ledger(db, account=account, entry_type="FEE", currency=rules.fee_asset if order.market == "crypto" else account.currency, quantity=Decimal(0), amount=-(Decimal(0) if rules.fee_asset == "base" else fee), instrument_id=order.instrument_id, detail={"order_id": order.id, "fee": str(fee)})
        pos = db.execute(select(Position).where(Position.environment == "PAPER", Position.account_id == account.id, Position.instrument_id == order.instrument_id)).scalars().first()
        if pos is None:
            pos = Position(
                id=new_id("pos"),
                market=order.market,
                environment="PAPER",
                account_id=account.id,
                instrument_id=order.instrument_id,
                strategy=order.strategy,
                deployment_id=order.deployment_id,
                quantity=Decimal(0),
                avg_cost=Decimal(0),
                status="OPEN",
            )
            db.add(pos)
            db.flush()
        total_cost = pos.avg_cost * pos.quantity + notional
        pos.quantity += net_base
        pos.avg_cost = total_cost / pos.quantity if pos.quantity > 0 else Decimal(0)
        # 可卖/可用数量：A 股 T+1 当日不可卖；现货立即可用
        if order.market == "cn":
            pos.frozen_quantity += net_base
            pos.available_quantity = pos.quantity - pos.frozen_quantity
        else:
            pos.available_quantity = pos.quantity
        # 保护：部分成交只保护已成交数量
        if order.stop_price is not None and pos.stop_price is None:
            pos.stop_price = order.stop_price
        target = (order.detail or {}).get("target_price")
        if target and pos.target_price is None:
            pos.target_price = Decimal(target)
        pos.protection_quantity = pos.quantity
        pos.protection_status = "ACTIVE" if pos.stop_price is not None else "UNAVAILABLE"
        pos.protection_source = "LOCAL"
        pos.last_verified_at = now
        pos.version += 1
        pos.status = "OPEN"
        pos.exit_blocked = False
        append_ledger(db, account=account, entry_type="POSITION", currency="", quantity=net_base, amount=notional, instrument_id=order.instrument_id, detail={"side": "BUY", "price": str(price), "order_id": order.id})
        if order.market == "cn" and order.stop_price is not None and pos.quantity > 0:
            # 买入当日不可卖：止损被触发时进入 EXIT_BLOCKED / T_PLUS_ONE
            pos.available_quantity = Decimal(0)
        emit_event(db, event_type="position.changed", market=order.market, resource_id=pos.id, payload={"quantity": str(pos.quantity), "status": pos.status}, environment="PAPER", account_id=account.id)
    else:
        pos = db.execute(select(Position).where(Position.environment == "PAPER", Position.account_id == account.id, Position.instrument_id == order.instrument_id)).scalars().first()
        if pos is None or pos.available_quantity < fill_qty:
            order.status = "REJECTED"
            order.reason = "T_PLUS_ONE" if pos is not None else "NO_POSITION"
            return order
        # 现货费用从基础资产扣：卖出净入账 fill_qty - fee；A 股费用从现金扣
        if rules.fee_asset == "base" and order.market == "crypto":
            proceeds_qty = fill_qty - fee
            cash_delta = price * proceeds_qty
            base_delta = -(fill_qty)
        else:
            proceeds_qty = fill_qty
            cash_delta = price * fill_qty - fee
            base_delta = -fill_qty
        append_ledger(db, account=account, entry_type="CASH", currency=account.currency, quantity=Decimal(0), amount=cash_delta, instrument_id=order.instrument_id, detail={"side": "SELL", "price": str(price), "order_id": order.id})
        if rules.fee_asset != "base" or order.market != "crypto":
            append_ledger(db, account=account, entry_type="FEE", currency=account.currency, quantity=Decimal(0), amount=-fee, instrument_id=order.instrument_id, detail={"order_id": order.id, "fee": str(fee)})
        pos.quantity += base_delta
        pos.available_quantity = max(Decimal(0), pos.available_quantity - fill_qty)
        pos.protection_quantity = pos.quantity
        pos.last_verified_at = now
        pos.version += 1
        append_ledger(db, account=account, entry_type="POSITION", currency="", quantity=base_delta, amount=notional, instrument_id=order.instrument_id, detail={"side": "SELL", "price": str(price), "order_id": order.id})
        if pos.quantity <= 0:
            pos.quantity = Decimal(0)
            pos.available_quantity = Decimal(0)
            pos.frozen_quantity = Decimal(0)
            pos.status = "FLAT"
            pos.protection_status = "UNAVAILABLE"
            pos.stop_price = None
            pos.target_price = None
            pos.protection_quantity = Decimal(0)
        else:
            pos.status = "OPEN"
        emit_event(db, event_type="position.changed", market=order.market, resource_id=pos.id, payload={"quantity": str(pos.quantity), "status": pos.status}, environment="PAPER", account_id=account.id)
    emit_event(db, event_type="order.changed", market=order.market, resource_id=order.id, payload={"status": order.status, "filled": str(order.filled_quantity)}, environment="PAPER", account_id=account.id)
    db.flush()
    return order


def mark_order_unknown(db: Session, *, order: Order) -> Order:
    """超时/失联进入 UNKNOWN：查明结果前不得重发。"""
    if order.status in ("FILLED", "CANCELLED", "REJECTED", "EXPIRED", "UNKNOWN"):
        return order
    order.status = "UNKNOWN"
    order.version += 1
    emit_event(db, event_type="order.changed", market=order.market, resource_id=order.id, payload={"status": "UNKNOWN"}, environment="PAPER", account_id=order.account_id)
    db.flush()
    return order


def cancel_order(db: Session, *, order: Order, user: Any | None, reason: str = "manual") -> Order:
    if order.environment != "PAPER":
        raise AppError(409, "ENVIRONMENT_ISOLATION", "模拟执行器不能撤销实盘委托")
    if order.status in ("FILLED", "CANCELLED", "REJECTED", "EXPIRED"):
        return order
    if order.status in ("WORKING", "PARTIAL"):
        # 部分成交后仅撤剩余数量，已成交部分保留
        order.status = "CANCELLED"
        order.reason = reason
        order.detail = {**(order.detail or {}), "cancelled_remaining": str(order.quantity - order.filled_quantity)}
        order.version += 1
        emit_event(db, event_type="order.changed", market=order.market, resource_id=order.id, payload={"status": "CANCELLED"}, environment="PAPER", account_id=order.account_id)
    elif order.status == "UNKNOWN":
        # 状态未知先对账，不能自动撤销或重发
        raise AppError(409, "ORDER_UNKNOWN", "订单状态未知，需先对账")
    db.flush()
    return order


def apply_stop_trigger(db: Session, *, position: Position, price: Decimal, reason: str = "STOP", user: Any | None = None) -> dict[str, Any]:
    """止损/目标/退出触发：A 股当日不可卖时保留仓位并记录 EXIT_BLOCKED。"""
    if position.environment != "PAPER":
        raise AppError(409, "ENVIRONMENT_ISOLATION", "模拟执行器不能处理实盘持仓，需走实盘只减风险流程")
    if position.quantity <= 0:
        return {"status": "NO_POSITION"}
    account = db.get(Account, position.account_id)
    now = utcnow()
    if position.available_quantity <= 0 and position.market == "cn":
        position.exit_blocked = True
        position.exit_block_reason = "T_PLUS_ONE"
        position.exit_blocked_since = position.exit_blocked_since or now
        position.status = "OPEN"
        position.version += 1
        _alert(db, market=position.market, account_id=account.id, alert_key=f"{position.market}:{account.id}:{position.instrument_id}:exit_blocked", alert_type="EXIT_BLOCKED", severity="WARNING", resource_type="position", resource_id=position.id, message="止损触发但当日不可卖，保留仓位")
        emit_event(db, event_type="position.changed", market=position.market, resource_id=position.id, payload={"exit_blocked": True, "reason": "T_PLUS_ONE"}, environment="PAPER", account_id=account.id)
        db.flush()
        return {"status": "EXIT_BLOCKED", "reason": "T_PLUS_ONE"}
    order = create_plan_order(db, account=account, deployment=None, instrument=db.get(Instrument, position.instrument_id), strategy=position.strategy, side="SELL", quantity=position.available_quantity, price=price)
    order.detail = {**order.detail, "exit_reason": reason}
    execute_order(db, order=order, fill_ratio=1.0, user=user)
    if position.exit_blocked:
        position.exit_blocked = False
        position.exit_block_reason = None
        position.exit_blocked_since = None
    if order.status == "FILLED":
        resolve_alert(db, market=position.market, alert_key=f"{position.market}:{account.id}:{position.instrument_id}:exit_blocked", evidence="exit executed")
    db.flush()
    return {"status": order.status, "order_id": order.id}


def retry_blocked_exits(db: Session, *, account: Account, now: datetime | None = None) -> int:
    """可执行窗口复核受阻退出。"""
    now = now or utcnow()
    positions = list(db.execute(select(Position).where(Position.account_id == account.id, Position.status == "OPEN", Position.quantity > 0)).scalars())
    count = 0
    for pos in positions:
        if pos.market == "cn":
            # 模拟 T+1 解锁：下一交易日 9:30（此处按 24h 后的可执行窗口简化）
            if pos.exit_blocked and pos.exit_blocked_since and now - pos.exit_blocked_since >= timedelta(hours=24):
                pos.available_quantity = pos.quantity
                pos.frozen_quantity = Decimal(0)
                price = pos.stop_price or pos.avg_cost
                if account.environment == "LIVE":
                    from . import live as live_service

                    res = live_service.apply_live_exit(db, position=pos, price=price, reason="STOP_BLOCKED_RETRY")
                else:
                    res = apply_stop_trigger(db, position=pos, price=price, reason="STOP_BLOCKED_RETRY")
                if res["status"] != "EXIT_BLOCKED":
                    resolve_alert(db, market=pos.market, alert_key=f"{pos.market}:{account.id}:{pos.instrument_id}:exit_blocked", evidence="exit executed")
                    count += 1
    return count


# ------------------------------------------------------------
# F28 对账
# ------------------------------------------------------------


def _has_unresolved_diff(db: Session, account_id: str) -> bool:
    rec = db.execute(
        select(Reconciliation).where(Reconciliation.account_id == account_id, Reconciliation.status == "DIFF", Reconciliation.resolved.is_(False)).limit(1)
    ).scalars().first()
    return rec is not None


def _account_snapshot(db: Session, account: Account) -> dict[str, Any]:
    positions = list(db.execute(select(Position).where(Position.account_id == account.id, Position.environment == account.environment, Position.status != "FLAT")).scalars())
    orders = list(db.execute(select(Order).where(Order.account_id == account.id, Order.environment == account.environment, Order.status.in_(["WORKING", "PARTIAL", "UNKNOWN", "SUBMITTING"])).order_by(Order.created_at)).scalars())
    return {
        "cash": str(account_cash(db, account)),
        "positions": [{"instrument_id": p.instrument_id, "quantity": str(p.quantity), "available": str(p.available_quantity), "stop": str(p.stop_price) if p.stop_price else None} for p in positions],
        "open_orders": [{"id": o.id, "client_order_id": o.client_order_id, "side": o.side, "quantity": str(o.quantity), "filled": str(o.filled_quantity), "status": o.status} for o in orders],
    }


def reconcile(db: Session, *, account: Account, trigger: str = "manual", user: Any | None = None, external: dict[str, Any] | None = None, venue_snapshot: dict[str, Any] | None = None) -> Reconciliation:
    """核对资金、持仓、挂单与成交。external 模拟执行端回报，缺省视为一致。"""
    before = _account_snapshot(db, account)
    diffs: list[dict[str, Any]] = []
    # 1) 状态未知订单：按客户订单号与成交记录核对
    unknown_orders = list(db.execute(select(Order).where(Order.account_id == account.id, Order.environment == account.environment, Order.status == "UNKNOWN")).scalars())
    for order in unknown_orders:
        fills = list(db.execute(select(Fill).where(Fill.order_id == order.id)).scalars())
        filled = sum((f.quantity for f in fills), Decimal(0))
        if filled >= order.quantity:
            order.status = "FILLED"
        elif filled > 0:
            order.status = "PARTIAL"
        else:
            order.status = "CANCELLED"
            order.reason = "UNKNOWN_RECONCILED_NOT_FOUND"
        order.version += 1
    # 2) 外部差异（若提供）
    if external:
        ext_cash = Decimal(str(external.get("cash", before["cash"])))
        if abs(ext_cash - Decimal(before["cash"])) > Decimal("0.0001"):
            diffs.append({"type": "CASH", "system": before["cash"], "external": str(ext_cash), "exception_id": new_id("exc")})
        ext_positions = {p["instrument_id"]: Decimal(str(p["quantity"])) for p in external.get("positions", [])}
        sys_positions = {p["instrument_id"]: Decimal(p["quantity"]) for p in before["positions"]}
        for inst_id in set(ext_positions) | set(sys_positions):
            if ext_positions.get(inst_id, Decimal(0)) != sys_positions.get(inst_id, Decimal(0)):
                diffs.append({"type": "POSITION", "instrument_id": inst_id, "system": str(sys_positions.get(inst_id, Decimal(0))), "external": str(ext_positions.get(inst_id, Decimal(0))), "exception_id": new_id("exc")})
        ext_orders = {o.get("client_order_id") for o in external.get("orders", [])}
        sys_orders = {o["client_order_id"] for o in before["open_orders"]}
        for missing in sorted(ext_orders - sys_orders):
            diffs.append({"type": "ORDER", "client_order_id": missing, "system": "missing", "external": "present", "exception_id": new_id("exc")})
    after = _account_snapshot(db, account)
    status = "DIFF" if diffs else "MATCHED"
    rec = Reconciliation(
        id=new_id("rec"),
        market=account.market,
        account_id=account.id,
        status=status,
        trigger=trigger,
        differences=diffs,
        snapshot_before=before,
        snapshot_after=after,
        resolved=not diffs,
        created_by=user.id if user else None,
        venue_snapshot=venue_snapshot or {},
    )
    db.add(rec)
    db.flush()
    if diffs:
        _alert(db, market=account.market, account_id=account.id, alert_key=f"{account.market}:{account.id}:reconcile", alert_type="RECONCILIATION_DIFF", severity="CRITICAL", resource_type="reconciliation", resource_id=rec.id, message="对账发现差异，已冻结新增风险", environment=account.environment)
    else:
        resolve_alert(db, market=account.market, alert_key=f"{account.market}:{account.id}:reconcile", evidence="matched")
    if user is not None:
        audit(db, actor_id=user.id, actor_name=user.username, action="reconciliation.run", resource_type="reconciliation", resource_id=rec.id, market=account.market, after={"status": status, "differences": len(diffs)})
    return rec


def resolve_reconciliation(db: Session, *, rec: Reconciliation, note: str, user: Any) -> Reconciliation:
    rec.resolved = True
    rec.status = "RESOLVED"
    rec.resolution_note = note
    resolve_alert(db, market=rec.market, alert_key=f"{rec.market}:{rec.account_id}:reconcile", evidence=note)
    audit(db, actor_id=user.id, actor_name=user.username, action="reconciliation.resolved", resource_type="reconciliation", resource_id=rec.id, market=rec.market, reason=note)
    db.flush()
    return rec


# ------------------------------------------------------------
# F30 暂停/恢复/人工处置
# ------------------------------------------------------------


def pause_account(db: Session, *, account: Account, reason: str, user: Any, request_id: str = "") -> Account:
    before = {"paused": account.paused, "version": account.version}
    account.paused = True
    account.pause_reason = reason
    account.version += 1
    audit(db, actor_id=user.id, actor_name=user.username, action="account.paused", resource_type="account", resource_id=account.id, market=account.market, request_id=request_id, reason=reason, before=before, after={"paused": True, "version": account.version, "pause_reason": reason})
    db.flush()
    return account


def resume_account(db: Session, *, account: Account, user: Any, request_id: str = "") -> Account:
    if account.environment != "PAPER":
        raise AppError(409, "ENVIRONMENT_ISOLATION", "实盘账户恢复需二次认证并走实盘准入流程")
    checks = run_prechecks(db, market=account.market, account=account, instruments=[])
    if not checks["reconciled"] or not checks["feed_connected"]:
        raise AppError(409, "RESUME_BLOCKED", "恢复前检查未通过", {"checks": checks})
    account.paused = False
    account.pause_reason = None
    account.version += 1
    audit(db, actor_id=user.id, actor_name=user.username, action="account.resumed", resource_type="account", resource_id=account.id, market=account.market, request_id=request_id, after={"checks": checks})
    db.flush()
    return account


# ------------------------------------------------------------
# F29 概览
# ------------------------------------------------------------


def overview(db: Session, *, market: str, user: Any, account_id: str | None = None) -> dict[str, Any]:
    from ..models import DatasetManifest, Run

    accounts = list(db.execute(select(Account).where(Account.market == market)).scalars())
    allowed = set(user.account_ids or [])
    if user.role != "admin":
        accounts = [a for a in accounts if a.id in allowed]
    if account_id:
        accounts = [a for a in accounts if a.id == account_id]
    account = accounts[0] if accounts else None
    as_of = utcnow()
    if account is None:
        datasets = list(db.execute(select(DatasetManifest).where(DatasetManifest.market == market)).scalars())
        runs = list(db.execute(select(Run).where(Run.market == market).order_by(Run.created_at.desc()).limit(5)).scalars())
        return {
            "market": market,
            "mode": "RESEARCH",
            "as_of": as_of.isoformat(),
            "freshness": {"datasets": len(datasets), "runs": len(runs)},
            "account": None,
            "sections": {
                "datasets": {"available": True, "count": len(datasets)},
                "runs": {"available": True, "items": [{"id": r.id, "status": r.status} for r in runs]},
                "positions": {"available": False, "reason": "NO_ACCOUNT"},
                "risk": {"available": False, "reason": "NO_ACCOUNT"},
            },
            "status": "EMPTY" if not datasets and not runs else "OK",
        }
    from ..models import Decision, Job

    positions = list(db.execute(select(Position).where(Position.account_id == account.id, Position.environment == account.environment, Position.status != "FLAT")).scalars())
    alerts = list(db.execute(select(Alert).where(Alert.market == market, Alert.account_id.in_([account.id, None]), Alert.status.in_(["ACTIVE", "ACKED"]))).scalars())
    recent_decisions = list(db.execute(select(Decision).where(Decision.market == market).order_by(Decision.id.desc()).limit(5)).scalars())
    jobs = list(db.execute(select(Job).where(Job.market == market)).scalars())
    feed = ensure_sample_feed(db, market)
    last_rec = db.execute(select(Reconciliation).where(Reconciliation.account_id == account.id).order_by(Reconciliation.created_at.desc()).limit(1)).scalar_one_or_none()
    pending_exit = [p for p in positions if p.exit_blocked]
    risk_used = sum((p.quantity * (p.stop_price or p.avg_cost) for p in positions), Decimal(0))
    return {
        "market": market,
        "mode": "LIVE" if account.environment == "LIVE" else "PAPER",
        "environment": account.environment,
        "as_of": as_of.isoformat(),
        "freshness": {
            "feed_status": feed.status,
            "feed_last_final_at": feed.last_final_at.isoformat() if feed.last_final_at else None,
            "last_reconciliation_at": last_rec.created_at.isoformat() if last_rec else None,
        },
        "account": {
            "id": account.id,
            "name": account.name,
            "environment": account.environment,
            "currency": account.currency,
            "paused": account.paused,
            "pause_reason": account.pause_reason,
            "cash": str(account_cash(db, account)),
            "initial_cash": str(account.initial_cash),
            "limits": account.limits,
            "limits_version": account.limits_version,
        },
        "sections": {
            "feed": {"available": True, "status": feed.status},
            "positions": {"available": True, "count": len(positions), "items": [{"id": p.id, "instrument_id": p.instrument_id, "quantity": str(p.quantity), "available": str(p.available_quantity), "exit_blocked": p.exit_blocked} for p in positions]},
            "risk": {"available": True, "risk_used": str(risk_used), "active_alerts": len(alerts), "pending_exit": len(pending_exit)},
            "reconciliation": {"available": True, "status": last_rec.status if last_rec else "NEVER"},
            "decisions": {"available": True, "items": [{"id": d.id, "instrument_id": d.instrument_id, "reason_code": d.reason_code, "selected_strategy": d.selected_strategy, "stage": d.stage} for d in recent_decisions]},
            "jobs": {"available": True, "queued": sum(1 for j in jobs if j.status == "QUEUED"), "running": sum(1 for j in jobs if j.status == "RUNNING")},
        },
        "status": "OK" if positions or account.initial_cash > 0 else "EMPTY",
    }


# ------------------------------------------------------------
# F32 运行状态
# ------------------------------------------------------------


def record_heartbeat(db: Session, *, service: str, backlog: int = 0, detail: dict[str, Any] | None = None) -> ServiceHeartbeat:
    hb = db.get(ServiceHeartbeat, service)
    now = utcnow()
    if hb is None:
        hb = ServiceHeartbeat(service=service, last_heartbeat_at=now, backlog=backlog, detail=detail or {})
        db.add(hb)
    else:
        hb.last_heartbeat_at = now
        hb.backlog = backlog
        hb.detail = detail or {}
    db.flush()
    return hb


def operations_status(db: Session, *, market: str) -> dict[str, Any]:
    from ..models import ExportJob, Job, Run

    jobs = list(db.execute(select(Job).where(Job.market == market)).scalars())
    queued = [j for j in jobs if j.status == "QUEUED"]
    running = [j for j in jobs if j.status == "RUNNING"]
    heartbeats = list(db.execute(select(ServiceHeartbeat)).scalars())
    return {
        "market": market,
        "jobs": {"queued": len(queued), "running": len(running), "total": len(jobs), "oldest_queued_at": min((j.created_at.isoformat() for j in queued), default=None)},
        "heartbeats": [{"service": h.service, "last_heartbeat_at": h.last_heartbeat_at.isoformat(), "backlog": h.backlog, "detail": h.detail} for h in heartbeats],
        "backup": {"last_drill_at": None, "note": "恢复演练需在隔离环境执行，恢复后先只读对账"},
    }
