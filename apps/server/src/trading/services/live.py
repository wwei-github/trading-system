"""真实通道准入、只读核账与受控实盘执行（F36/F37）。

核心约束：
- 默认关闭：settings.live_enabled 为 False 时，任何实盘账户、连接登记与核验均被拒绝并保持关闭。
- 凭据只从受限目录注入，按 环境/市场/账户 定位；接口与审计只返回连接引用与指纹，绝不返回密钥。
- 只读连接只能读余额、挂单、成交流，协议层无法送单。
- 模拟账户无法通过请求参数切换到实盘；模拟执行器拒绝处理 LIVE 委托，实盘执行器拒绝 PAPER 委托。
- 实盘部署/恢复要求二次认证确认限额与策略版本、连接已完成只读核账与通道验收、单写者租约与心跳正常。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..adapters.live import (
    AcceptanceVenue,
    ControlledExecutionAdapter,
    CredentialHandle,
    ReadOnlyVenueAdapter,
    get_venue_transport,
    load_credential,
    run_acceptance_scenarios,
)
from ..config import get_settings
from ..errors import AppError
from ..events import audit, emit_event
from ..models import (
    Account,
    AccountLimitVersion,
    Deployment,
    Fill,
    Instrument,
    LedgerEntry,
    LiveConnection,
    Order,
    Position,
    Reconciliation,
    StrategyVersion,
    new_id,
    utcnow,
)

READ_ONLY_CAPABILITIES = ("balances", "open_orders", "fills")
TRADE_CAPABILITIES = ("balances", "open_orders", "fills", "submit_order", "cancel_order", "order_query")
DEFAULT_LIMITS = {
    "max_account_risk": "10000",
    "max_single_risk": "1000",
    "max_position_pct": "0.3",
    "max_orders_per_day": "20",
    "slippage": "0.01",
    "quote_max_age_seconds": "60",
    "plan_ttl_seconds": "300",
}


def _parse_dt(value: Any, field: str) -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        try:
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            raise AppError(422, "INVALID_TIME", f"{field} 时间格式非法", {"field": field})
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _iso(dt: datetime | None) -> str | None:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z") if dt else None


def _reject(code: str, message: str) -> dict[str, str]:
    return {"code": code, "message": message}


# ------------------------------------------------------------
# 实盘账户与连接登记
# ------------------------------------------------------------


def create_live_account(db: Session, *, market: str, payload: dict[str, Any], user: Any) -> Account:
    settings = get_settings()
    if not settings.live_enabled:
        raise AppError(403, "LIVE_DISABLED", "实盘能力默认关闭，当前部署未启用真实通道", {"live_enabled": False})
    if payload.get("reauthenticate") is not True:
        raise AppError(403, "REAUTH_REQUIRED", "创建实盘账户需要二次认证")
    name = (payload.get("name") or "").strip()
    if not name:
        raise AppError(422, "VALIDATION_ERROR", "账户名称不能为空")
    existing = db.execute(select(Account).where(Account.market == market, Account.name == name, Account.environment == "LIVE")).scalars().first()
    if existing is not None:
        return existing
    try:
        initial = Decimal(str(payload.get("initial_cash", "0")))
    except Exception:
        raise AppError(422, "INVALID_AMOUNT", "初始资金格式非法")
    if initial < 0:
        raise AppError(422, "INVALID_AMOUNT", "初始资金不能为负")
    limits = {**DEFAULT_LIMITS, **(payload.get("limits") or {})}
    currency = payload.get("currency") or ("CNY" if market == "cn" else "USDT")
    account = Account(
        id=new_id("acc"),
        market=market,
        name=name,
        kind="LIVE",
        environment="LIVE",
        currency=currency,
        status="ACTIVE",
        initial_cash=initial,
        limits=limits,
        limits_version=1,
        version=1,
    )
    db.add(account)
    db.flush()
    db.add(AccountLimitVersion(account_id=account.id, version=1, limits=limits, created_by=user.id, reason="实盘初始配置"))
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
            detail={"reason": "LIVE_INITIAL", "environment": "LIVE"},
        )
    )
    if account.id not in (user.account_ids or []):
        user.account_ids = [*(user.account_ids or []), account.id]
    audit(db, actor_id=user.id, actor_name=user.username, action="live_account.created", resource_type="account", resource_id=account.id, market=market, after={"name": name, "environment": "LIVE"})
    return account


def register_connection(db: Session, *, market: str, payload: dict[str, Any], user: Any, request_id: str = "") -> LiveConnection:
    settings = get_settings()
    if not settings.live_enabled:
        raise AppError(403, "LIVE_DISABLED", "实盘能力默认关闭，当前部署未启用真实通道", {"live_enabled": False})
    if payload.get("reauthenticate") is not True:
        raise AppError(403, "REAUTH_REQUIRED", "登记或更新真实通道连接需要二次认证")
    account = db.get(Account, payload.get("account_id", ""))
    if account is None or account.market != market or account.environment != "LIVE":
        raise AppError(404, "LIVE_ACCOUNT_NOT_FOUND", "实盘账户不存在或不属于当前市场")
    venue = str(payload.get("venue") or "").strip()
    product = str(payload.get("product") or "").strip()
    if not venue or not product:
        raise AppError(422, "VALIDATION_ERROR", "场所与产品不能为空")
    if market == "crypto" and product.upper() not in ("SPOT", "CRYPTO_SPOT"):
        raise AppError(422, "UNSUPPORTED_PRODUCT", "首版仅支持无杠杆现货产品")
    if market == "cn" and product.upper() not in ("EQUITY", "STOCK", "CASH_EQUITY"):
        raise AppError(422, "UNSUPPORTED_PRODUCT", "A 股首版仅支持普通股票现金账户")
    conn = db.execute(select(LiveConnection).where(LiveConnection.market == market, LiveConnection.account_id == account.id)).scalars().first()
    created = conn is None
    if conn is None:
        conn = LiveConnection(
            id=new_id("conn"),
            market=market,
            environment="LIVE",
            account_id=account.id,
            version=1,
        )
        db.add(conn)
        db.flush()
    before = None if created else connection_out(conn)
    conn.venue = venue
    conn.product = product
    conn.name = payload.get("name") or f"{account.name} · {venue} {product}"
    conn.approved = bool(payload.get("approved"))
    conn.approved_market = payload.get("approved_market") or (market if conn.approved else None)
    conn.approved_product = payload.get("approved_product") or (product if conn.approved else None)
    conn.approved_account = payload.get("approved_account")
    conn.approved_by = user.id if conn.approved else None
    conn.approved_at = utcnow() if conn.approved else None
    conn.authorized_from = _parse_dt(payload.get("authorized_from"), "authorized_from")
    conn.authorized_until = _parse_dt(payload.get("authorized_until"), "authorized_until")
    # 登记阶段未提供的字段保持关闭状态，不能被默认值打开
    conn.data_authorized = bool(payload.get("data_authorized"))
    conn.data_authorized_until = _parse_dt(payload.get("data_authorized_until"), "data_authorized_until") if conn.data_authorized else None
    conn.compliance = dict(payload.get("compliance") or {})
    conn.credential_ref = payload.get("credential_ref")
    conn.credential_scope = None
    conn.credential_fingerprint = None
    conn.credential_account_ref = None
    conn.withdrawal_enabled = False
    conn.capabilities = list(payload.get("capabilities") or [])
    conn.status = "CLOSED"
    conn.verification = {}
    conn.acceptance = {}
    conn.rejection_reasons = []
    conn.connected = False
    conn.last_heartbeat_at = None
    conn.writer_deployment_id = None
    conn.writer_lease_until = None
    conn.version += 1
    db.flush()
    audit(
        db,
        actor_id=user.id,
        actor_name=user.username,
        action="live_connection.registered",
        resource_type="live_connection",
        resource_id=conn.id,
        market=market,
        request_id=request_id,
        before=before,
        after={k: v for k, v in connection_out(conn).items() if k not in ("verification", "acceptance")},
    )
    emit_event(db, event_type="connection.changed", market=market, resource_id=conn.id, payload={"status": conn.status, "approved": conn.approved}, environment="LIVE", account_id=conn.account_id)
    return conn


def connection_out(conn: LiveConnection) -> dict[str, Any]:
    """连接引用：仅返回元数据与核验证据，不包含任何密钥。"""
    return {
        "id": conn.id,
        "connection_ref": conn.credential_ref or f"conn:{conn.id}",
        "market": conn.market,
        "environment": conn.environment,
        "venue": conn.venue,
        "product": conn.product,
        "account_id": conn.account_id,
        "name": conn.name,
        "status": conn.status,
        "approved": conn.approved,
        "approved_market": conn.approved_market,
        "approved_product": conn.approved_product,
        "approved_account": conn.approved_account,
        "approved_by": conn.approved_by,
        "approved_at": _iso(conn.approved_at),
        "authorized_from": _iso(conn.authorized_from),
        "authorized_until": _iso(conn.authorized_until),
        "data_authorized": conn.data_authorized,
        "data_authorized_until": _iso(conn.data_authorized_until),
        "compliance": conn.compliance,
        "credential": {
            "ref": conn.credential_ref,
            "scope": conn.credential_scope,
            "fingerprint": conn.credential_fingerprint,
            "account_ref": conn.credential_account_ref,
            "withdrawal_enabled": conn.withdrawal_enabled,
        },
        "capabilities": list(conn.capabilities or []),
        "verification": conn.verification,
        "acceptance": conn.acceptance,
        "rejection_reasons": conn.rejection_reasons,
        "last_verified_at": _iso(conn.last_verified_at),
        "last_verified_by": conn.last_verified_by,
        "connected": conn.connected,
        "last_heartbeat_at": _iso(conn.last_heartbeat_at),
        "writer_deployment_id": conn.writer_deployment_id,
        "writer_lease_until": _iso(conn.writer_lease_until),
        "writer_generation": conn.writer_generation,
        "version": conn.version,
        "read_only": conn.credential_scope == "read_only" or conn.status == "READ_ONLY_VERIFIED",
        "trade_enabled": conn.status == "TRADE_VERIFIED",
    }


def list_connections(db: Session, *, market: str) -> dict[str, Any]:
    settings = get_settings()
    rows = list(db.execute(select(LiveConnection).where(LiveConnection.market == market).order_by(LiveConnection.created_at)).scalars())
    return {
        "live_enabled": settings.live_enabled,
        "default_closed": not settings.live_enabled,
        "items": [connection_out(c) for c in rows],
        "next_cursor": None,
    }


def _connection_or_404(db: Session, market: str, connection_id: str) -> LiveConnection:
    conn = db.get(LiveConnection, connection_id)
    if conn is None or conn.market != market:
        raise AppError(404, "NOT_FOUND", "连接不存在")
    return conn


def _load_credential_or_reason(conn: LiveConnection, *, credential_dir: Any = None) -> tuple[CredentialHandle | None, dict[str, str] | None]:
    try:
        handle = load_credential(
            environment=conn.environment,
            market=conn.market,
            account_id=conn.account_id,
            credential_ref=conn.credential_ref,
            credential_dir=credential_dir,
        )
        return handle, None
    except AppError as exc:
        return None, _reject(exc.code, exc.message)


def _check_conditions(conn: LiveConnection, *, now: datetime, credential_dir: Any = None) -> tuple[list[dict[str, str]], CredentialHandle | None]:
    settings = get_settings()
    reasons: list[dict[str, str]] = []
    if not settings.live_enabled:
        reasons.append(_reject("LIVE_DISABLED", "实盘能力默认关闭"))
    if not conn.approved:
        reasons.append(_reject("NOT_APPROVED", "通道尚未获得管理员审批"))
    if conn.approved_market != conn.market:
        reasons.append(_reject("MARKET_NOT_APPROVED", "已批准市场与当前市场不一致"))
    if not conn.approved_product or (conn.approved_product or "").upper() != (conn.product or "").upper():
        reasons.append(_reject("PRODUCT_NOT_APPROVED", "已批准产品与连接产品不一致"))
    if not conn.approved_account:
        reasons.append(_reject("ACCOUNT_NOT_APPROVED", "缺少已批准账户"))
    # 适用资格与数据授权
    if conn.market == "cn":
        if not (conn.compliance or {}).get("program_trading_reported"):
            reasons.append(_reject("PROGRAM_TRADING_REPORT_REQUIRED", "A 股程序化交易报告与会员核查确认未完成"))
    elif conn.market == "crypto":
        jurisdiction = str((conn.compliance or {}).get("jurisdiction") or "").upper()
        if jurisdiction in ("CN", "CHN", "CHINA", "中国大陆") or (conn.compliance or {}).get("cn_mainland"):
            reasons.append(_reject("JURISDICTION_FORBIDDEN", "中国境内禁止接入虚拟货币交易通道"))
        elif not (conn.compliance or {}).get("jurisdiction_allowed"):
            reasons.append(_reject("JURISDICTION_NOT_VERIFIED", "部署地、服务对象与产品合法性尚未核验"))
    if conn.authorized_from is not None and conn.authorized_from > now:
        reasons.append(_reject("AUTHORIZATION_NOT_STARTED", "授权尚未生效"))
    if conn.authorized_until is None or conn.authorized_until <= now:
        reasons.append(_reject("AUTHORIZATION_EXPIRED", "通道授权已过期或未登记有效期"))
    if not conn.data_authorized:
        reasons.append(_reject("DATA_NOT_AUTHORIZED", "行情数据授权未确认"))
    elif conn.data_authorized_until is not None and conn.data_authorized_until <= now:
        reasons.append(_reject("DATA_AUTHORIZATION_EXPIRED", "数据授权已过期"))
    handle, cred_reason = _load_credential_or_reason(conn, credential_dir=credential_dir)
    if cred_reason:
        reasons.append(cred_reason)
    if handle is not None:
        if handle.withdrawal_enabled:
            reasons.append(_reject("WITHDRAWAL_ENABLED", "凭据启用了提现或转账权限，必须禁用"))
        if handle.scope == "trade" and conn.credential_scope == "read_only":
            reasons.append(_reject("CREDENTIAL_SCOPE_ESCALATION", "只读连接不得升级为交易凭据"))
        required = TRADE_CAPABILITIES if handle.scope == "trade" else READ_ONLY_CAPABILITIES
        caps = {c.lower() for c in (list(conn.capabilities or []) + list(handle.capabilities or []))}
        missing = [c for c in required if c not in caps]
        if missing:
            reasons.append(_reject("CAPABILITY_MISSING", f"接口能力不足：{', '.join(missing)}"))
    return reasons, handle


def verify_connection(
    db: Session,
    *,
    conn: LiveConnection,
    user: Any,
    request_id: str = "",
    credential_dir: Any = None,
    acceptance_runner: Any = None,
) -> dict[str, Any]:
    """只读核账：核实资格、授权、能力与凭据，读取余额/挂单/成交流并记录证据。

    任一必需条件未满足时记录拒绝原因并保持关闭；交易凭据还需通过受控测试环境验收。
    """
    now = utcnow()
    reasons, handle = _check_conditions(conn, now=now, credential_dir=credential_dir)
    evidence: dict[str, Any] = {}
    rec: Reconciliation | None = None
    if not reasons and handle is not None:
        try:
            transport = get_venue_transport(environment=conn.environment, market=conn.market, venue=conn.venue, product=conn.product, account_id=conn.account_id)
            adapter = ReadOnlyVenueAdapter(credential=handle, transport=transport)
            balances = adapter.fetch_balances()
            open_orders = adapter.fetch_open_orders()
            fills = adapter.fetch_fills()
            evidence = {
                "balances": balances,
                "open_orders_count": len(open_orders),
                "fills_count": len(fills),
                "open_orders": open_orders,
                "fills": fills,
                "read_only_adapter": True,
                "can_submit": adapter.can_submit(),
                "fetched_at": _iso(now),
            }
            # 记录只读核账：与本地实盘账本比对，差异进入对账记录等待人工核对
            from . import paper as paper_service

            account = db.get(Account, conn.account_id)
            external = {
                "cash": balances.get("cash", "0"),
                "positions": balances.get("positions", []),
                "orders": open_orders,
            }
            rec = paper_service.reconcile(
                db,
                account=account,
                trigger="live_readonly",
                user=user,
                external=external,
                venue_snapshot={"balances": balances, "open_orders": open_orders, "fills": fills},
            )
            evidence["reconciliation_id"] = rec.id
            evidence["reconciliation_status"] = rec.status
        except AppError as exc:
            reasons.append(_reject(exc.code, exc.message))
        except Exception as exc:  # 场所适配失败必须阻止启用
            reasons.append(_reject("READONLY_FETCH_FAILED", f"只读接口调用失败：{exc.__class__.__name__}"))

    acceptance: dict[str, Any] = {}
    if not reasons and handle is not None and handle.scope == "trade":
        runner = acceptance_runner or run_acceptance_scenarios
        try:
            acceptance = runner(lambda: AcceptanceVenue())
        except Exception:
            acceptance = {"passed": False, "status": "FAILED", "runs": [], "failures": ["ACCEPTANCE_RUNNER_ERROR"]}
        if not acceptance.get("passed"):
            failures = acceptance.get("failures") or ["ACCEPTANCE_FAILED"]
            reasons.append(_reject("ACCEPTANCE_FAILED", f"通道验收未通过：{', '.join(failures)}"))

    # 保存凭据元数据（不含密钥）
    if handle is not None:
        conn.credential_scope = handle.scope
        conn.credential_fingerprint = handle.fingerprint
        conn.credential_account_ref = handle.account_ref
        conn.withdrawal_enabled = handle.withdrawal_enabled
        if handle.scope == "read_only":
            # 只读连接记录交易能力缺失，确保无法送单
            conn.capabilities = [c for c in (conn.capabilities or []) if c.lower() not in ("submit_order", "cancel_order")]
    conn.last_verified_at = now
    conn.last_verified_by = user.id
    conn.acceptance = acceptance
    conn.rejection_reasons = reasons
    conn.version += 1
    if reasons:
        conn.status = "CLOSED"
        conn.connected = False
        conn.verification = {
            "at": _iso(now),
            "by": user.username,
            "credential": handle.public_dict() if handle else None,
            "evidence": evidence or None,
            "rejected": True,
        }
        audit(
            db,
            actor_id=user.id,
            actor_name=user.username,
            action="live_connection.verify_rejected",
            resource_type="live_connection",
            resource_id=conn.id,
            market=conn.market,
            request_id=request_id,
            result="rejected",
            after={"reasons": reasons, "status": conn.status},
        )
        emit_event(db, event_type="connection.changed", market=conn.market, resource_id=conn.id, payload={"status": conn.status, "rejected": True}, environment="LIVE", account_id=conn.account_id)
        db.flush()
        raise AppError(
            409,
            "LIVE_ADMISSION_REJECTED",
            "真实通道准入条件未满足，保持关闭",
            {"reasons": reasons, "connection_id": conn.id, "status": conn.status},
        )
    conn.status = "TRADE_VERIFIED" if handle and handle.scope == "trade" else "READ_ONLY_VERIFIED"
    conn.connected = True
    conn.last_heartbeat_at = now
    conn.verification = {
        "at": _iso(now),
        "by": user.username,
        "credential": handle.public_dict() if handle else None,
        "evidence": evidence,
        "rejected": False,
    }
    audit(
        db,
        actor_id=user.id,
        actor_name=user.username,
        action="live_connection.verified",
        resource_type="live_connection",
        resource_id=conn.id,
        market=conn.market,
        request_id=request_id,
        after={
            "status": conn.status,
            "credential_ref": conn.credential_ref,
            "credential_scope": conn.credential_scope,
            "credential_fingerprint": conn.credential_fingerprint,
            "reconciliation_id": evidence.get("reconciliation_id"),
            "acceptance_passed": acceptance.get("passed") if acceptance else None,
        },
    )
    emit_event(db, event_type="connection.changed", market=conn.market, resource_id=conn.id, payload={"status": conn.status}, environment="LIVE", account_id=conn.account_id)
    db.flush()
    return connection_out(conn)


def record_live_heartbeat(db: Session, *, conn: LiveConnection, connected: bool = True) -> LiveConnection:
    now = utcnow()
    conn.connected = connected
    if connected:
        conn.last_heartbeat_at = now
    db.flush()
    emit_event(db, event_type="connection.changed", market=conn.market, resource_id=conn.id, payload={"connected": connected}, environment="LIVE", account_id=conn.account_id)
    return conn


def heartbeat_fresh(conn: LiveConnection | None, now: datetime | None = None) -> bool:
    if conn is None or not conn.connected or conn.last_heartbeat_at is None:
        return False
    now = now or utcnow()
    hb = conn.last_heartbeat_at
    if hb.tzinfo is None:
        hb = hb.replace(tzinfo=timezone.utc)
    return (now - hb).total_seconds() <= get_settings().live_heartbeat_max_age_seconds


def connection_for_account(db: Session, account: Account) -> LiveConnection | None:
    return db.execute(select(LiveConnection).where(LiveConnection.market == account.market, LiveConnection.account_id == account.id)).scalars().first()


# ------------------------------------------------------------
# 准入校验：实盘部署 / 恢复 / 委托
# ------------------------------------------------------------


def admission_reasons(db: Session, *, account: Account, require_trade: bool = True, require_heartbeat: bool = True) -> list[dict[str, str]]:
    settings = get_settings()
    reasons: list[dict[str, str]] = []
    if account.environment != "LIVE":
        return reasons
    if not settings.live_enabled:
        reasons.append(_reject("LIVE_DISABLED", "实盘能力默认关闭"))
    conn = connection_for_account(db, account)
    if conn is None:
        reasons.append(_reject("CONNECTION_MISSING", "尚未登记真实通道连接"))
        return reasons
    if conn.environment != "LIVE":
        reasons.append(_reject("ENVIRONMENT_ISOLATION", "连接环境与账户环境不一致"))
    if not conn.approved:
        reasons.append(_reject("NOT_APPROVED", "通道尚未获得管理员审批"))
    if require_trade:
        if conn.status != "TRADE_VERIFIED":
            reasons.append(_reject("TRADE_NOT_VERIFIED", "通道尚未通过交易凭据核验与验收"))
        if conn.credential_scope != "trade":
            reasons.append(_reject("READ_ONLY_CONNECTION", "只读连接无法启用交易"))
        if not (conn.acceptance or {}).get("passed"):
            reasons.append(_reject("ACCEPTANCE_REQUIRED", "通道验收尚未通过"))
        if require_heartbeat and not heartbeat_fresh(conn):
            reasons.append(_reject("CONNECTION_LOST", "执行连接失联或心跳超时"))
    else:
        if conn.status not in ("READ_ONLY_VERIFIED", "TRADE_VERIFIED"):
            reasons.append(_reject("NOT_VERIFIED", "通道尚未完成只读核账"))
    return reasons


def _confirmation_payload(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "reauthenticate": payload.get("reauthenticate") is True,
        "confirmed_limits_version": payload.get("confirmed_limits_version"),
        "confirmed_strategy_versions": payload.get("confirmed_strategy_versions"),
    }


def require_live_confirmation(
    *,
    account: Account,
    strategy_versions: dict[str, Any],
    payload: dict[str, Any],
    limits_version: int | None = None,
) -> None:
    if payload.get("reauthenticate") is not True:
        raise AppError(403, "REAUTH_REQUIRED", "实盘操作需要二次认证并确认限额与策略版本")
    expected_limits = limits_version if limits_version is not None else account.limits_version
    supplied_limits = payload.get("confirmed_limits_version")
    if supplied_limits is not None and int(supplied_limits) != expected_limits:
        raise AppError(409, "CONFIRMATION_MISMATCH", "确认的限额版本已变化，请刷新后重新确认", {"current": expected_limits, "supplied": supplied_limits})
    supplied_versions = payload.get("confirmed_strategy_versions")
    if supplied_versions is not None:
        for key in ("A", "B", "PORTFOLIO"):
            expected = strategy_versions.get(key)
            supplied = supplied_versions.get(key)
            if expected and supplied and supplied != expected:
                raise AppError(409, "CONFIRMATION_MISMATCH", "确认的策略版本已变化，请刷新后重新确认", {"strategy": key, "current": expected, "supplied": supplied})


def create_live_deployment_checks(db: Session, *, account: Account, instruments: list[str], deployment_id: str | None = None) -> dict[str, Any]:
    from . import paper as paper_service

    checks = paper_service.run_prechecks(db, market=account.market, account=account, instruments=instruments)
    conn = connection_for_account(db, account)
    checks["live_connection"] = bool(conn and conn.status == "TRADE_VERIFIED" and conn.approved and heartbeat_fresh(conn))
    lease = conn.writer_lease_until if conn else None
    if lease is not None and lease.tzinfo is None:
        lease = lease.replace(tzinfo=timezone.utc)
    checks["live_single_writer"] = bool(
        conn is None
        or not conn.writer_deployment_id
        or conn.writer_deployment_id == deployment_id
        or lease is None
        or lease <= utcnow()
    )
    checks["passed"] = all(v for k, v in checks.items() if k != "passed")
    return checks


def create_live_deployment(db: Session, *, account: Account, payload: dict[str, Any], user: Any, market: str, instruments: list[str], strategy_versions: dict[str, Any], checks: dict[str, Any]) -> Deployment:
    reasons = admission_reasons(db, account=account, require_trade=True)
    if reasons:
        raise AppError(409, "LIVE_ADMISSION_REJECTED", "实盘准入条件未满足，部署保持关闭", {"reasons": reasons})
    require_live_confirmation(account=account, strategy_versions=strategy_versions, payload=payload)
    conn = connection_for_account(db, account)
    assert conn is not None
    # 同一账户同一标的同时只能有一个有效部署
    active = db.execute(
        select(Deployment).where(Deployment.account_id == account.id, Deployment.status.in_(["PAUSED", "WARMING", "RUNNING", "BLOCKED"]))
    ).scalars().all()
    for dep in active:
        overlap = set(dep.instruments or []) & set(instruments)
        if overlap:
            raise AppError(409, "DEPLOYMENT_CONFLICT", "同一账户同一标的同时只能有一个有效部署", {"conflict": sorted(overlap), "deployment_id": dep.id})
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
        checkpoint={"last_close_at": None, "env": "LIVE"},
        created_by=user.id,
        environment="LIVE",
        connection_id=conn.id,
        limits_version=account.limits_version,
        approval={
            "confirmed_by": user.id,
            "confirmed_by_name": user.username,
            "confirmed_at": _iso(utcnow()),
            "reauthenticated": True,
            "limits_version": account.limits_version,
            "limits": account.limits,
            "strategy_versions": strategy_versions,
            "connection_ref": conn.credential_ref or f"conn:{conn.id}",
        },
    )
    db.add(dep)
    db.flush()
    audit(
        db,
        actor_id=user.id,
        actor_name=user.username,
        action="live_deployment.created",
        resource_type="deployment",
        resource_id=dep.id,
        market=market,
        after={"account_id": account.id, "environment": "LIVE", "limits_version": account.limits_version, "strategy_versions": strategy_versions, "status": "PAUSED"},
    )
    emit_event(db, event_type="deployment.changed", market=market, resource_id=dep.id, payload={"status": dep.status, "environment": "LIVE"}, environment="LIVE", account_id=account.id)
    return dep


def start_live_deployment(db: Session, *, dep: Deployment, payload: dict[str, Any], user: Any, request_id: str = "") -> Deployment:
    account = db.get(Account, dep.account_id)
    if account is None or account.environment != "LIVE":
        raise AppError(409, "ENVIRONMENT_ISOLATION", "实盘部署必须绑定实盘账户")
    reasons = admission_reasons(db, account=account, require_trade=True)
    if reasons:
        dep.status = "PAUSED"
        emit_event(db, event_type="deployment.changed", market=dep.market, resource_id=dep.id, payload={"status": dep.status, "reasons": reasons}, environment="LIVE", account_id=dep.account_id)
        db.flush()
        raise AppError(409, "LIVE_ADMISSION_REJECTED", "实盘准入条件未满足，保持暂停", {"reasons": reasons})
    require_live_confirmation(account=account, strategy_versions=dep.strategy_versions or {}, payload=payload, limits_version=dep.limits_version)
    if account.limits_version != dep.limits_version:
        raise AppError(409, "CONFIRMATION_MISMATCH", "部署确认的限额版本已变化，请重新确认", {"current": account.limits_version, "deployment": dep.limits_version})
    conn = connection_for_account(db, account)
    assert conn is not None
    now = utcnow()
    # 单写者：同一连接同一时刻只允许一个有效执行者持有租约
    lease_until = conn.writer_lease_until
    if lease_until is not None and lease_until.tzinfo is None:
        lease_until = lease_until.replace(tzinfo=timezone.utc)
    if conn.writer_deployment_id and conn.writer_deployment_id != dep.id and lease_until is not None and lease_until > now:
        raise AppError(409, "SINGLE_WRITER_CONFLICT", "同一账户已有其他实盘执行者持有租约", {"writer_deployment_id": conn.writer_deployment_id, "lease_until": _iso(lease_until)})
    checks = create_live_deployment_checks(db, account=account, instruments=dep.instruments or [], deployment_id=dep.id)
    dep.checks = checks
    if not checks["passed"]:
        dep.status = "PAUSED"
        emit_event(db, event_type="deployment.changed", market=dep.market, resource_id=dep.id, payload={"status": dep.status, "checks": checks}, environment="LIVE", account_id=dep.account_id)
        db.flush()
        raise AppError(409, "PRECHECK_FAILED", "部署检查未通过，保持暂停", {"checks": checks})
    conn.writer_deployment_id = dep.id
    conn.writer_lease_until = now + timedelta(seconds=get_settings().live_writer_lease_seconds)
    conn.writer_generation += 1
    conn.version += 1
    dep.status = "RUNNING"
    dep.started_at = now
    dep.version += 1
    audit(
        db,
        actor_id=user.id,
        actor_name=user.username,
        action="live_deployment.started",
        resource_type="deployment",
        resource_id=dep.id,
        market=dep.market,
        request_id=request_id,
        after={"status": "RUNNING", "environment": "LIVE", "writer_generation": conn.writer_generation, "limits_version": dep.limits_version},
    )
    emit_event(db, event_type="deployment.changed", market=dep.market, resource_id=dep.id, payload={"status": dep.status, "environment": "LIVE"}, environment="LIVE", account_id=dep.account_id)
    db.flush()
    return dep


def stop_live_deployment(db: Session, *, dep: Deployment, user: Any, request_id: str = "") -> Deployment:
    """停止实盘部署（只减风险）：释放写者租约，不自动平仓，已有持仓保留保护。"""
    if dep.environment != "LIVE":
        raise AppError(409, "ENVIRONMENT_ISOLATION", "非实盘部署不能使用实盘停止流程")
    conn = connection_for_account(db, db.get(Account, dep.account_id))
    dep.status = "STOPPED"
    dep.version += 1
    if conn is not None and conn.writer_deployment_id == dep.id:
        conn.writer_deployment_id = None
        conn.writer_lease_until = None
        conn.version += 1
    audit(
        db,
        actor_id=user.id,
        actor_name=user.username,
        action="live_deployment.stopped",
        resource_type="deployment",
        resource_id=dep.id,
        market=dep.market,
        request_id=request_id,
        after={"status": "STOPPED", "environment": "LIVE"},
    )
    emit_event(db, event_type="deployment.changed", market=dep.market, resource_id=dep.id, payload={"status": dep.status, "environment": "LIVE"}, environment="LIVE", account_id=dep.account_id)
    db.flush()
    return dep


def resume_live_account(db: Session, *, account: Account, payload: dict[str, Any], user: Any, request_id: str = "") -> Account:
    if account.environment != "LIVE":
        raise AppError(409, "ENVIRONMENT_ISOLATION", "仅实盘账户使用实盘恢复流程")
    reasons = admission_reasons(db, account=account, require_trade=True)
    if reasons:
        raise AppError(409, "LIVE_ADMISSION_REJECTED", "实盘准入条件未满足，保持暂停", {"reasons": reasons})
    require_live_confirmation(account=account, strategy_versions={}, payload=payload)
    from . import paper as paper_service

    checks = paper_service.run_prechecks(db, market=account.market, account=account, instruments=[])
    if not checks["reconciled"] or not checks["feed_connected"]:
        raise AppError(409, "RESUME_BLOCKED", "恢复前检查未通过", {"checks": checks})
    account.paused = False
    account.pause_reason = None
    account.version += 1
    audit(
        db,
        actor_id=user.id,
        actor_name=user.username,
        action="live_account.resumed",
        resource_type="account",
        resource_id=account.id,
        market=account.market,
        request_id=request_id,
        after={"checks": checks, "limits_version": account.limits_version, "reauthenticated": True},
    )
    emit_event(db, event_type="account.changed", market=account.market, resource_id=account.id, payload={"paused": False, "environment": "LIVE"}, environment="LIVE", account_id=account.id)
    db.flush()
    return account


def is_writer(db: Session, account: Account, deployment_id: str | None) -> bool:
    if not deployment_id:
        return False
    dep = db.get(Deployment, deployment_id)
    conn = connection_for_account(db, account)
    if dep is None or conn is None or dep.environment != "LIVE":
        return False
    lease = conn.writer_lease_until
    if lease is not None and lease.tzinfo is None:
        lease = lease.replace(tzinfo=timezone.utc)
    return dep.status == "RUNNING" and conn.writer_deployment_id == dep.id and lease is not None and lease > utcnow()


# ------------------------------------------------------------
# 受控执行适配器：实盘送单、回报、撤单、退出
# ------------------------------------------------------------


def _rules_for_instrument(instrument: Any, market: str):
    from ..adapters.markets import rules_for

    return rules_for(
        instrument.rules if instrument else {},
        market,
        price_tick=getattr(instrument, "price_tick", Decimal("0.01")),
        quantity_step=getattr(instrument, "quantity_step", Decimal("1")),
        min_notional=getattr(instrument, "min_notional", Decimal("0")),
    )


def _execution_adapter(db: Session, account: Account, *, for_exit: bool = False) -> ControlledExecutionAdapter:
    reasons = admission_reasons(db, account=account, require_trade=True, require_heartbeat=not for_exit)
    if reasons:
        raise AppError(409, "LIVE_ADMISSION_REJECTED", "实盘准入条件未满足，拒绝送单", {"reasons": reasons})
    conn = connection_for_account(db, account)
    assert conn is not None
    handle, cred_reason = _load_credential_or_reason(conn)
    if cred_reason or handle is None:
        raise AppError(409, "CREDENTIAL_UNAVAILABLE", "凭据不可用，拒绝送单", {"reason": cred_reason})
    if handle.scope != "trade":
        raise AppError(403, "READ_ONLY_CONNECTION", "只读连接无法送单")
    transport = get_venue_transport(environment=conn.environment, market=account.market, venue=conn.venue, product=conn.product, account_id=account.id, currency=account.currency)
    return ControlledExecutionAdapter(credential=handle, transport=transport)


def _ensure_connection_live(db: Session, account: Account) -> LiveConnection:
    conn = connection_for_account(db, account)
    if conn is None:
        raise AppError(409, "CONNECTION_MISSING", "尚未登记真实通道连接")
    return conn


def _daily_order_count(db: Session, account: Account) -> int:
    start = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    rows = list(db.execute(select(Order).where(Order.account_id == account.id, Order.environment == "LIVE", Order.created_at >= start)).scalars())
    return len(rows)


def _apply_live_fill(db: Session, *, order: Order, account: Account, instrument: Instrument | None, fill_data: dict[str, Any]) -> None:
    from . import paper as paper_service

    venue_fill_id = str(fill_data.get("venue_fill_id") or new_id("vf"))
    dup = db.execute(select(Fill).where(Fill.market == order.market, Fill.venue_fill_id == venue_fill_id)).scalars().first()
    if dup is not None:
        return
    qty = Decimal(str(fill_data.get("quantity", "0")))
    price = Decimal(str(fill_data.get("price", order.price or "0")))
    fee = Decimal(str(fill_data.get("fee", "0")))
    fee_currency = str(fill_data.get("fee_currency") or (account.currency if order.market == "cn" else "BASE"))
    occurred_raw = fill_data.get("occurred_at")
    occurred_at = _parse_dt(occurred_raw, "occurred_at") or utcnow()
    fill = Fill(
        id=new_id("fill"),
        market=order.market,
        account_id=account.id,
        order_id=order.id,
        instrument_id=order.instrument_id,
        venue_fill_id=venue_fill_id,
        quantity=qty,
        price=price,
        fee=fee,
        fee_currency=fee_currency,
        occurred_at=occurred_at,
        environment="LIVE",
    )
    db.add(fill)
    order.filled_quantity += qty
    now = utcnow()
    pos = db.execute(
        select(Position).where(Position.environment == "LIVE", Position.account_id == account.id, Position.instrument_id == order.instrument_id)
    ).scalars().first()
    if order.side == "BUY":
        fee_base = fee if fee_currency == "BASE" else Decimal(0)
        net_base = qty - fee_base
        notional = price * qty
        cash_delta = -(notional + (Decimal(0) if fee_currency == "BASE" else fee))
        paper_service.append_ledger(db, account=account, entry_type="CASH", currency=account.currency, quantity=Decimal(0), amount=cash_delta, instrument_id=order.instrument_id, detail={"side": "BUY", "price": str(price), "order_id": order.id, "environment": "LIVE"})
        if fee_currency != "BASE":
            paper_service.append_ledger(db, account=account, entry_type="FEE", currency=account.currency, quantity=Decimal(0), amount=-fee, instrument_id=order.instrument_id, detail={"order_id": order.id, "fee": str(fee), "environment": "LIVE"})
        if pos is None:
            pos = Position(
                id=new_id("pos"),
                market=order.market,
                environment="LIVE",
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
        if order.market == "cn":
            pos.frozen_quantity += net_base
            pos.available_quantity = pos.quantity - pos.frozen_quantity
        else:
            pos.available_quantity = pos.quantity
        if order.stop_price is not None and pos.stop_price is None:
            pos.stop_price = order.stop_price
        target = (order.detail or {}).get("target_price")
        if target and pos.target_price is None:
            pos.target_price = Decimal(target)
        pos.protection_quantity = pos.quantity
        pos.protection_status = "ACTIVE" if pos.stop_price is not None else "UNAVAILABLE"
        pos.protection_source = "VENUE" if pos.stop_price is not None else "LOCAL"
        pos.last_verified_at = now
        pos.version += 1
        pos.status = "OPEN"
        pos.exit_blocked = False
        paper_service.append_ledger(db, account=account, entry_type="POSITION", currency="", quantity=net_base, amount=notional, instrument_id=order.instrument_id, detail={"side": "BUY", "price": str(price), "order_id": order.id, "environment": "LIVE"})
    else:
        notional = price * qty
        if fee_currency == "BASE":
            proceeds = qty - fee
            cash_delta = price * proceeds
        else:
            cash_delta = price * qty - fee
        paper_service.append_ledger(db, account=account, entry_type="CASH", currency=account.currency, quantity=Decimal(0), amount=cash_delta, instrument_id=order.instrument_id, detail={"side": "SELL", "price": str(price), "order_id": order.id, "environment": "LIVE"})
        if fee_currency != "BASE":
            paper_service.append_ledger(db, account=account, entry_type="FEE", currency=account.currency, quantity=Decimal(0), amount=-fee, instrument_id=order.instrument_id, detail={"order_id": order.id, "fee": str(fee), "environment": "LIVE"})
        if pos is not None:
            pos.quantity = max(Decimal(0), pos.quantity - qty)
            pos.available_quantity = max(Decimal(0), pos.available_quantity - qty)
            pos.protection_quantity = pos.quantity
            pos.last_verified_at = now
            pos.version += 1
            if pos.quantity <= 0:
                pos.quantity = Decimal(0)
                pos.available_quantity = Decimal(0)
                pos.frozen_quantity = Decimal(0)
                pos.status = "FLAT"
                pos.protection_status = "UNAVAILABLE"
                pos.stop_price = None
                pos.target_price = None
                pos.protection_quantity = Decimal(0)
        paper_service.append_ledger(db, account=account, entry_type="POSITION", currency="", quantity=-qty, amount=notional, instrument_id=order.instrument_id, detail={"side": "SELL", "price": str(price), "order_id": order.id, "environment": "LIVE"})
    if pos is not None:
        emit_event(db, event_type="position.changed", market=order.market, resource_id=pos.id, payload={"quantity": str(pos.quantity), "status": pos.status, "environment": "LIVE"}, environment="LIVE", account_id=account.id)


def execute_live_order(
    db: Session,
    *,
    account: Account,
    deployment: Deployment | None,
    instrument: Instrument | None,
    strategy: str,
    side: str,
    quantity: Decimal,
    price: Decimal,
    stop_price: Decimal | None = None,
    target_price: Decimal | None = None,
    decision_id: str | None = None,
    user: Any | None = None,
) -> Order:
    """实盘送单：先持久化发送意图与稳定客户订单号，再调用受控执行适配器。"""
    if account.environment != "LIVE":
        raise AppError(409, "ENVIRONMENT_ISOLATION", "模拟账户不能使用实盘执行适配器")
    if not get_settings().live_enabled:
        raise AppError(403, "LIVE_DISABLED", "实盘能力默认关闭")
    # 退出（只减风险）不受失联阻断；新仓必须检查心跳
    adapter = _execution_adapter(db, account, for_exit=(side == "SELL"))
    conn = _ensure_connection_live(db, account)
    if deployment is not None:
        if deployment.account_id != account.id or deployment.environment != "LIVE":
            raise AppError(409, "ENVIRONMENT_ISOLATION", "部署与账户环境不一致")
        if not is_writer(db, account, deployment.id):
            raise AppError(409, "SINGLE_WRITER_REQUIRED", "当前部署未持有执行租约，拒绝送单")
    # 新开仓检查：暂停、失联、对账差异均阻断；退出不受阻
    if side == "BUY":
        if account.paused:
            raise AppError(409, "ACCOUNT_PAUSED", "账户已暂停新仓，拒绝实盘买入")
        if not heartbeat_fresh(conn):
            raise AppError(409, "CONNECTION_LOST", "执行连接失联，阻断新仓")
        from . import paper as paper_service

        if paper_service._has_unresolved_diff(db, account.id):
            raise AppError(409, "RECONCILIATION_REQUIRED", "存在未解决对账差异，阻断新仓")
        limits = account.limits or {}
        if not limits.get("max_account_risk") or not limits.get("max_single_risk"):
            raise AppError(409, "LIMITS_REQUIRED", "资金与限额未配置，拒绝实盘订单")
        max_orders = int(Decimal(str(limits.get("max_orders_per_day") or "20")))
        if _daily_order_count(db, account) >= max_orders:
            raise AppError(409, "ORDER_LIMIT_REACHED", "超过每日最大委托数")
    if instrument is None:
        raise AppError(422, "INSTRUMENT_NOT_FOUND", "标的不存在")
    client_order_id = f"live-{account.id[:8]}-{new_id('c')}"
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
        environment="LIVE",
        connection_id=conn.id,
    )
    db.add(order)
    db.flush()
    payload = {
        "client_order_id": client_order_id,
        "instrument_id": instrument.id,
        "symbol": instrument.symbol,
        "side": side,
        "quantity": str(quantity),
        "price": str(price),
        "market": account.market,
        "stop_price": str(stop_price) if stop_price is not None else None,
    }
    try:
        response = adapter.submit_order(payload)
    except TimeoutError:
        # 超时不得视为拒单重发：标记 UNKNOWN，等待按客户订单号核对
        order.status = "UNKNOWN"
        order.reason = "SUBMIT_TIMEOUT"
        order.version += 1
        emit_event(db, event_type="order.changed", market=order.market, resource_id=order.id, payload={"status": "UNKNOWN", "environment": "LIVE"}, environment="LIVE", account_id=account.id)
        db.flush()
        return order
    except AppError:
        order.status = "REJECTED"
        order.reason = "VENUE_REJECTED"
        db.flush()
        raise
    order.venue_order_id = str(response.get("venue_order_id") or "") or None
    status = str(response.get("status") or "WORKING")
    if status == "REJECTED":
        order.status = "REJECTED"
        order.reason = response.get("reason") or "VENUE_REJECTED"
        order.version += 1
        db.flush()
        return order
    fills = list(response.get("fills") or [])
    if not fills:
        # 回报尚未到达：保持 WORKING，等待查询/对账
        order.status = "WORKING"
        order.version += 1
        db.flush()
        return order
    for fill_data in fills:
        _apply_live_fill(db, order=order, account=account, instrument=instrument, fill_data=fill_data)
    order.status = "FILLED" if order.filled_quantity >= order.quantity else "PARTIAL"
    order.version += 1
    emit_event(db, event_type="order.changed", market=order.market, resource_id=order.id, payload={"status": order.status, "filled": str(order.filled_quantity), "environment": "LIVE"}, environment="LIVE", account_id=account.id)
    if user is not None:
        audit(
            db,
            actor_id=user.id,
            actor_name=user.username,
            action="live_order.submitted",
            resource_type="order",
            resource_id=order.id,
            market=order.market,
            after={"side": side, "quantity": str(quantity), "price": str(price), "status": order.status, "client_order_id": client_order_id},
        )
    db.flush()
    return order


def cancel_live_order(db: Session, *, order: Order, user: Any | None, reason: str = "manual") -> Order:
    if order.environment != "LIVE":
        raise AppError(409, "ENVIRONMENT_ISOLATION", "非实盘委托不能调用实盘撤单")
    if order.status in ("FILLED", "CANCELLED", "REJECTED", "EXPIRED"):
        return order
    account = db.get(Account, order.account_id)
    conn = connection_for_account(db, account)
    if conn is None or conn.status != "TRADE_VERIFIED":
        raise AppError(409, "LIVE_ADMISSION_REJECTED", "连接未就绪，无法撤单")
    handle, cred_reason = _load_credential_or_reason(conn)
    if handle is None or cred_reason:
        raise AppError(409, "CREDENTIAL_UNAVAILABLE", "凭据不可用，无法撤单")
    transport = get_venue_transport(environment=conn.environment, market=conn.market, venue=conn.venue, product=conn.product, account_id=conn.account_id, currency=account.currency)
    adapter = ControlledExecutionAdapter(credential=handle, transport=transport)
    try:
        if not order.venue_order_id:
            res = adapter.query_order(order.client_order_id)
            if res and res.get("venue_order_id"):
                order.venue_order_id = str(res["venue_order_id"])
        if order.venue_order_id:
            res = adapter.cancel_order(order.venue_order_id)
        else:
            res = {"status": "CANCELLED"}
    except TimeoutError:
        order.status = "UNKNOWN"
        order.version += 1
        db.flush()
        return order
    if str(res.get("status")) in ("CANCELLED", "NOT_FOUND"):
        order.status = "CANCELLED"
        order.reason = reason
        order.detail = {**(order.detail or {}), "cancelled_remaining": str(order.quantity - order.filled_quantity)}
        order.version += 1
        emit_event(db, event_type="order.changed", market=order.market, resource_id=order.id, payload={"status": "CANCELLED", "environment": "LIVE"}, environment="LIVE", account_id=order.account_id)
    db.flush()
    return order


def apply_live_exit(db: Session, *, position: Position, price: Decimal, reason: str = "STOP", user: Any | None = None) -> dict[str, Any]:
    """只减风险处置：实盘退出请求走受控执行适配器。"""
    if position.environment != "LIVE":
        raise AppError(409, "ENVIRONMENT_ISOLATION", "非实盘持仓不能调用实盘退出")
    if position.quantity <= 0:
        return {"status": "NO_POSITION"}
    account = db.get(Account, position.account_id)
    if account is None or account.environment != "LIVE":
        raise AppError(409, "ENVIRONMENT_ISOLATION", "持仓账户环境不一致")
    if position.available_quantity <= 0 and position.market == "cn":
        now = utcnow()
        position.exit_blocked = True
        position.exit_block_reason = "T_PLUS_ONE"
        position.exit_blocked_since = position.exit_blocked_since or now
        position.version += 1
        db.flush()
        return {"status": "EXIT_BLOCKED", "reason": "T_PLUS_ONE"}
    qty = position.available_quantity if position.available_quantity > 0 else position.quantity
    instrument = db.get(Instrument, position.instrument_id)
    order = execute_live_order(
        db,
        account=account,
        deployment=None,
        instrument=instrument,
        strategy=position.strategy,
        side="SELL",
        quantity=qty,
        price=price,
        user=user,
    )
    order.detail = {**(order.detail or {}), "exit_reason": reason}
    if position.exit_blocked and order.status in ("FILLED", "PARTIAL"):
        position.exit_blocked = False
        position.exit_block_reason = None
        position.exit_blocked_since = None
    db.flush()
    return {"status": order.status, "order_id": order.id}


def venue_snapshot_for_account(db: Session, *, account: Account) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """读取实盘账户的场所快照（只读适配），用于重新对账/复核。"""
    conn = connection_for_account(db, account)
    if conn is None or conn.status not in ("READ_ONLY_VERIFIED", "TRADE_VERIFIED"):
        return None, None
    handle, cred_reason = _load_credential_or_reason(conn)
    if handle is None or cred_reason:
        return None, None
    try:
        transport = get_venue_transport(environment=conn.environment, market=conn.market, venue=conn.venue, product=conn.product, account_id=conn.account_id)
        adapter = ReadOnlyVenueAdapter(credential=handle, transport=transport)
        balances = adapter.fetch_balances()
        open_orders = adapter.fetch_open_orders()
        fills = adapter.fetch_fills()
        external = {"cash": balances.get("cash", "0"), "positions": balances.get("positions", []), "orders": open_orders}
        venue_snapshot = {"balances": balances, "open_orders": open_orders, "fills": fills}
        return external, venue_snapshot
    except Exception:
        return None, None


def connection_for_audit(conn: LiveConnection) -> dict[str, Any]:
    """审计脱敏视图：只保留引用与状态。"""
    return {
        "id": conn.id,
        "market": conn.market,
        "account_id": conn.account_id,
        "venue": conn.venue,
        "product": conn.product,
        "status": conn.status,
        "credential_ref": conn.credential_ref,
        "credential_scope": conn.credential_scope,
        "credential_fingerprint": conn.credential_fingerprint,
    }
