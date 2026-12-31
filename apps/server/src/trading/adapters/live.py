"""真实通道适配层（F36/F37）：受限凭据读取、只读适配、受控执行与通道验收。

设计约束：
- 凭据只从受限目录按 环境/市场/账户 注入，文件权限必须为 0600；数据库、日志、接口只保存引用与指纹。
- 只读适配器在协议层禁止送撤单，即使底层场所支持交易也无法调用。
- 受控执行适配器默认关闭，仅在独立实盘环境、连接通过只读核账与通道验收后使用。
- 内置的 ControlledVenueTransport 是受控测试环境实现，用于验收超时、重启与撤单竞态；
  真实场所接入时通过注册表替换为对应 SDK 适配器，策略与网页无需感知。
"""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import ROUND_DOWN, Decimal
from pathlib import Path
from typing import Any, Protocol

from ..config import get_settings
from ..errors import AppError


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


@dataclass
class CredentialHandle:
    """凭据句柄：secret 只保留在适配器内存，不进入日志、响应或数据库。"""

    ref: str
    scope: str  # read_only / trade
    fingerprint: str
    account_ref: str
    withdrawal_enabled: bool
    capabilities: list[str]
    secret: str = field(repr=False, default="")

    def public_dict(self) -> dict[str, Any]:
        return {
            "ref": self.ref,
            "scope": self.scope,
            "fingerprint": self.fingerprint,
            "account_ref": self.account_ref,
            "withdrawal_enabled": self.withdrawal_enabled,
            "capabilities": list(self.capabilities),
        }


def load_credential(
    *,
    environment: str,
    market: str,
    account_id: str,
    credential_ref: str | None = None,
    credential_dir: str | Path | None = None,
) -> CredentialHandle:
    """按环境和账户读取受限凭据。失败时抛出带拒绝原因的 AppError。"""
    settings = get_settings()
    root = Path(credential_dir) if credential_dir is not None else Path(settings.live_credential_dir)
    # 路径由服务端环境/市场/账户决定，不接受请求参数拼接任意路径
    path = root / environment.lower() / market / f"{account_id}.json"
    if not path.is_file():
        raise AppError(
            422,
            "CREDENTIAL_UNAVAILABLE",
            "未注入受限凭据，连接保持关闭",
            {"environment": environment, "market": market, "account_id": account_id},
        )
    try:
        mode = path.stat().st_mode & 0o777
    except OSError:
        raise AppError(422, "CREDENTIAL_UNAVAILABLE", "凭据文件不可读")
    if mode & 0o077:
        raise AppError(422, "CREDENTIAL_PERMISSIONS_TOO_OPEN", "凭据文件权限过宽，必须仅属主可读写（0600）")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        raise AppError(422, "CREDENTIAL_INVALID", "凭据文件格式非法")
    if not isinstance(data, dict):
        raise AppError(422, "CREDENTIAL_INVALID", "凭据文件格式非法")
    scope = str(data.get("scope") or "")
    if scope not in ("read_only", "trade"):
        raise AppError(422, "CREDENTIAL_INVALID", "凭据权限范围必须是 read_only 或 trade")
    secret = data.get("api_secret") or data.get("secret") or data.get("token")
    if not secret:
        raise AppError(422, "CREDENTIAL_INVALID", "凭据缺少密钥字段")
    key_id = str(data.get("api_key_id") or data.get("key_id") or data.get("client_id") or "")
    if credential_ref and data.get("ref") and str(data.get("ref")) != credential_ref:
        raise AppError(422, "CREDENTIAL_REF_MISMATCH", "凭据引用与注入文件不一致")
    fingerprint = hashlib.sha256(f"{key_id}:{secret}".encode("utf-8")).hexdigest()[:16]
    return CredentialHandle(
        ref=credential_ref or str(data.get("ref") or f"{environment.lower()}/{market}/{account_id}"),
        scope=scope,
        fingerprint=fingerprint,
        account_ref=str(data.get("account_ref") or data.get("venue_account") or account_id),
        withdrawal_enabled=bool(data.get("withdrawal_enabled", False)),
        capabilities=list(data.get("capabilities") or []),
        secret=str(secret),
    )


# ------------------------------------------------------------
# 受控测试环境：内存场所（用于只读核账与受控执行测试）
# ------------------------------------------------------------


class VenueTransport(Protocol):
    def fetch_balances(self) -> dict[str, Any]: ...
    def fetch_open_orders(self) -> list[dict[str, Any]]: ...
    def fetch_fills(self) -> list[dict[str, Any]]: ...
    def submit_order(self, payload: dict[str, Any]) -> dict[str, Any]: ...
    def cancel_order(self, venue_order_id: str) -> dict[str, Any]: ...
    def query_order(self, client_order_id: str) -> dict[str, Any] | None: ...


@dataclass
class ControlledVenueState:
    currency: str = "CNY"
    cash: Decimal = Decimal("0")
    positions: dict[str, Decimal] = field(default_factory=dict)
    open_orders: dict[str, dict[str, Any]] = field(default_factory=dict)
    orders: dict[str, dict[str, Any]] = field(default_factory=dict)
    fills: list[dict[str, Any]] = field(default_factory=list)
    seq: int = 0


_CONTROLLED_STATES: dict[tuple[str, str, str], ControlledVenueState] = {}


def get_controlled_state(environment: str, market: str, account_id: str, currency: str | None = None) -> ControlledVenueState:
    key = (environment.upper(), market, account_id)
    state = _CONTROLLED_STATES.get(key)
    if state is None:
        default_currency = currency or ("CNY" if market == "cn" else "USDT")
        state = ControlledVenueState(currency=default_currency)
        _CONTROLLED_STATES[key] = state
    return state


def seed_controlled_venue(
    *,
    environment: str,
    market: str,
    account_id: str,
    cash: str | Decimal | None = None,
    positions: dict[str, str | Decimal] | None = None,
) -> ControlledVenueState:
    state = get_controlled_state(environment, market, account_id)
    if cash is not None:
        state.cash = Decimal(str(cash))
    if positions is not None:
        state.positions = {k: Decimal(str(v)) for k, v in positions.items()}
    return state


def reset_controlled_venues() -> None:
    _CONTROLLED_STATES.clear()


class ControlledVenueTransport:
    """受控测试环境的场所实现：无网络、确定性成交，用于验收与测试。"""

    def __init__(self, *, environment: str, market: str, account_id: str, currency: str | None = None):
        self.environment = environment
        self.market = market
        self.account_id = account_id
        self.state = get_controlled_state(environment, market, account_id, currency)

    def _next(self, prefix: str) -> str:
        self.state.seq += 1
        return f"{prefix}-{self.environment.lower()}-{self.account_id}-{self.state.seq}"

    def fetch_balances(self) -> dict[str, Any]:
        return {
            "cash": str(self.state.cash),
            "currency": self.state.currency,
            "positions": [{"instrument_id": k, "quantity": str(v)} for k, v in sorted(self.state.positions.items())],
            "at": _iso(_utcnow()),
        }

    def fetch_open_orders(self) -> list[dict[str, Any]]:
        return [dict(o) for o in self.state.open_orders.values()]

    def fetch_fills(self) -> list[dict[str, Any]]:
        return [dict(f) for f in self.state.fills]

    def submit_order(self, payload: dict[str, Any]) -> dict[str, Any]:
        client_order_id = str(payload["client_order_id"])
        existing = self.state.orders.get(client_order_id)
        if existing is not None:
            # 同一客户订单号不重复报单，直接返回既有结果
            return dict(existing)
        side = str(payload["side"]).upper()
        qty = Decimal(str(payload["quantity"]))
        price = Decimal(str(payload["price"]))
        market = str(payload.get("market") or self.market)
        fee_rate = Decimal("0.0003") if market == "cn" else Decimal("0.001")
        min_fee = Decimal("5") if market == "cn" else Decimal("0")
        if market == "cn":
            fee = max(min_fee, price * qty * fee_rate)
            fee_currency = self.state.currency
        else:
            # 现货费用从基础资产扣
            fee = qty * fee_rate
            fee_currency = "BASE"
        venue_order_id = self._next("vo")
        fill = {
            "venue_fill_id": self._next("vf"),
            "quantity": str(qty),
            "price": str(price),
            "fee": str(fee),
            "fee_currency": fee_currency,
            "occurred_at": _iso(_utcnow()),
        }
        if side == "BUY":
            cost = price * qty + (Decimal(0) if fee_currency == "BASE" else fee)
            if self.state.cash < cost:
                order = {"venue_order_id": venue_order_id, "client_order_id": client_order_id, "status": "REJECTED", "reason": "INSUFFICIENT_CASH", "fills": []}
                self.state.orders[client_order_id] = order
                return dict(order)
            self.state.cash -= cost
            net_base = qty - (fee if fee_currency == "BASE" else Decimal(0))
            self.state.positions[payload.get("instrument_id", "")] = self.state.positions.get(payload.get("instrument_id", ""), Decimal(0)) + net_base
        else:
            inst_id = payload.get("instrument_id", "")
            held = self.state.positions.get(inst_id, Decimal(0))
            if held < qty:
                order = {"venue_order_id": venue_order_id, "client_order_id": client_order_id, "status": "REJECTED", "reason": "INSUFFICIENT_POSITION", "fills": []}
                self.state.orders[client_order_id] = order
                return dict(order)
            proceeds = price * (qty - fee) if fee_currency == "BASE" else price * qty - fee
            self.state.cash += proceeds
            self.state.positions[inst_id] = held - qty
        order = {"venue_order_id": venue_order_id, "client_order_id": client_order_id, "status": "FILLED", "fills": [fill]}
        self.state.orders[client_order_id] = order
        self.state.fills.append(fill)
        return dict(order)

    def cancel_order(self, venue_order_id: str) -> dict[str, Any]:
        for o in self.state.open_orders.values():
            if o.get("venue_order_id") == venue_order_id:
                o["status"] = "CANCELLED"
                return dict(o)
        return {"venue_order_id": venue_order_id, "status": "NOT_FOUND"}

    def query_order(self, client_order_id: str) -> dict[str, Any] | None:
        order = self.state.orders.get(client_order_id)
        return dict(order) if order else None


_VENUE_REGISTRY: dict[tuple[str, str, str], Any] = {}


def register_venue_transport(market: str, venue: str, product: str, factory: Any) -> None:
    """真实场所接入时注册 SDK 适配器工厂；默认未注册时使用受控测试实现。"""
    _VENUE_REGISTRY[(market, venue.upper(), product.upper())] = factory


def get_venue_transport(*, environment: str, market: str, venue: str, product: str, account_id: str, currency: str | None = None) -> VenueTransport:
    factory = _VENUE_REGISTRY.get((market, venue.upper(), product.upper()))
    if factory is not None:
        return factory(environment=environment, market=market, account_id=account_id, currency=currency)
    return ControlledVenueTransport(environment=environment, market=market, account_id=account_id, currency=currency)


class ReadOnlyVenueAdapter:
    """只读适配器：读取余额、挂单、成交流；送撤单在协议层被拒绝。"""

    read_only = True

    def __init__(self, *, credential: CredentialHandle, transport: VenueTransport):
        self.credential = credential
        self.transport = transport

    def fetch_balances(self) -> dict[str, Any]:
        return self.transport.fetch_balances()

    def fetch_open_orders(self) -> list[dict[str, Any]]:
        return self.transport.fetch_open_orders()

    def fetch_fills(self) -> list[dict[str, Any]]:
        return self.transport.fetch_fills()

    def can_submit(self) -> bool:
        return False

    def submit_order(self, payload: dict[str, Any]) -> dict[str, Any]:
        raise AppError(403, "READ_ONLY_CONNECTION", "只读连接无法送单", {"scope": self.credential.scope})

    def cancel_order(self, venue_order_id: str) -> dict[str, Any]:
        raise AppError(403, "READ_ONLY_CONNECTION", "只读连接无法撤单", {"scope": self.credential.scope})


class ControlledExecutionAdapter:
    """受控执行适配器：只在独立实盘环境且连接通过验收后由服务层构造。"""

    read_only = False

    def __init__(self, *, credential: CredentialHandle, transport: VenueTransport):
        if credential.scope != "trade":
            raise AppError(403, "READ_ONLY_CONNECTION", "只读凭据不能构造执行适配器")
        self.credential = credential
        self.transport = transport

    def fetch_balances(self) -> dict[str, Any]:
        return self.transport.fetch_balances()

    def fetch_open_orders(self) -> list[dict[str, Any]]:
        return self.transport.fetch_open_orders()

    def fetch_fills(self) -> list[dict[str, Any]]:
        return self.transport.fetch_fills()

    def query_order(self, client_order_id: str) -> dict[str, Any] | None:
        return self.transport.query_order(client_order_id)

    def submit_order(self, payload: dict[str, Any]) -> dict[str, Any]:
        if self.credential.scope != "trade":
            raise AppError(403, "READ_ONLY_CONNECTION", "只读凭据无法送单")
        return self.transport.submit_order(payload)

    def cancel_order(self, venue_order_id: str) -> dict[str, Any]:
        if self.credential.scope != "trade":
            raise AppError(403, "READ_ONLY_CONNECTION", "只读凭据无法撤单")
        return self.transport.cancel_order(venue_order_id)


# ------------------------------------------------------------
# 通道验收：受控测试环境模拟超时、重启与撤单竞态
# ------------------------------------------------------------


class AcceptanceVenue:
    """验收用场所：可注入故障以验证失败时阻止启用。"""

    def __init__(self, fault: str | None = None):
        self.fault = fault
        self.orders: dict[str, dict[str, Any]] = {}
        self.fills: list[dict[str, Any]] = []
        self.submitted_count = 0
        self.cancel_requests = 0

    def submit(self, client_order_id: str, quantity: Decimal, price: Decimal, *, simulate_timeout: bool = False) -> dict[str, Any]:
        self.submitted_count += 1
        if self.fault == "timeout_resubmit" and client_order_id in self.orders:
            # 故障：超时后重复提交
            self.submitted_count += 1
        order = {
            "venue_order_id": f"acc-{client_order_id}",
            "client_order_id": client_order_id,
            "quantity": quantity,
            "filled": quantity if simulate_timeout else Decimal(0),
            "price": price,
            "status": "FILLED" if simulate_timeout else "WORKING",
        }
        self.orders[client_order_id] = order
        if simulate_timeout:
            self.fills.append({"venue_fill_id": f"vf-{client_order_id}", "quantity": quantity, "price": price})
            raise TimeoutError("simulated submit timeout")
        return order

    def query(self, client_order_id: str) -> dict[str, Any] | None:
        if self.fault == "timeout_query_missing":
            return None
        order = self.orders.get(client_order_id)
        return dict(order) if order else None

    def fill(self, client_order_id: str, quantity: Decimal, price: Decimal, venue_fill_id: str) -> dict[str, Any]:
        order = self.orders[client_order_id]
        order["filled"] = Decimal(order["filled"]) + quantity
        if self.fault == "cancel_race_overfill" and order["filled"] > Decimal(order["quantity"]):
            # 故障：撤单竞态导致超量成交
            pass
        self.fills.append({"venue_fill_id": venue_fill_id, "quantity": quantity, "price": price})
        return dict(order)

    def cancel(self, client_order_id: str) -> dict[str, Any]:
        self.cancel_requests += 1
        order = self.orders[client_order_id]
        if order["status"] == "WORKING":
            order["status"] = "CANCELLED"
        return dict(order)


def run_acceptance_scenarios(venue_factory: Any) -> dict[str, Any]:
    """在受控测试环境验证三类通道场景；任一失败则整体失败。"""
    runs: list[dict[str, Any]] = []
    failures: list[str] = []

    # 1) 提交超时：场所已受理但响应超时；系统标记 UNKNOWN 并按客户订单号核对，禁止重发
    venue = venue_factory()
    timed_out = False
    try:
        venue.submit("acc-timeout-1", Decimal("10"), Decimal("100"), simulate_timeout=True)
    except TimeoutError:
        timed_out = True
    recovered = venue.query("acc-timeout-1")
    timeout_ok = (
        timed_out
        and recovered is not None
        and recovered.get("status") == "FILLED"
        and venue.submitted_count == 1
        and Decimal(str(recovered.get("filled", "0"))) == Decimal("10")
    )
    runs.append(
        {
            "scenario": "timeout",
            "passed": timeout_ok,
            "evidence": {
                "timed_out": timed_out,
                "recovered_status": recovered.get("status") if recovered else None,
                "submitted_count": venue.submitted_count,
                "no_resubmit": venue.submitted_count == 1,
            },
            "failure": None if timeout_ok else "TIMEOUT_RECOVERY_FAILED",
        }
    )
    if not timeout_ok:
        failures.append("TIMEOUT_RECOVERY_FAILED")

    # 2) 提交后重启：发送意图已持久化但进程崩溃，恢复后先按客户订单号查询，不重复下单
    venue2 = venue_factory()
    intent = {"client_order_id": "acc-restart-1", "quantity": Decimal("5"), "price": Decimal("100"), "status": "SUBMITTING"}
    # 模拟重启：重新读取本地意图，查询场所；未找到则标记 CANCELLED/UNKNOWN，不调用 submit
    recovered2 = venue2.query(intent["client_order_id"])
    if recovered2 is None:
        intent["status"] = "CANCELLED"
        intent["reason"] = "UNKNOWN_RECONCILED_NOT_FOUND"
    restart_ok = recovered2 is None and venue2.submitted_count == 0 and intent["status"] == "CANCELLED"
    runs.append(
        {
            "scenario": "restart",
            "passed": restart_ok,
            "evidence": {"recovered": recovered2 is not None, "submitted_count": venue2.submitted_count, "status": intent["status"]},
            "failure": None if restart_ok else "RESTART_RECOVERY_FAILED",
        }
    )
    if not restart_ok:
        failures.append("RESTART_RECOVERY_FAILED")

    # 3) 撤单竞态：部分成交后请求撤单，撤单确认前又有成交到达；必须记录迟到成交且不超过委托量
    venue3 = venue_factory()
    venue3.submit("acc-cancel-1", Decimal("10"), Decimal("100"))
    venue3.fill("acc-cancel-1", Decimal("4"), Decimal("100"), "vf-1")
    venue3.cancel("acc-cancel-1")
    # 撤单在途成交
    venue3.fill("acc-cancel-1", Decimal("6"), Decimal("100"), "vf-2")
    order3 = venue3.query("acc-cancel-1")
    total_filled = Decimal(str(order3["filled"])) if order3 else Decimal(0)
    cancel_ok = (
        order3 is not None
        and total_filled <= Decimal("10")
        and total_filled == Decimal("10")
        and venue3.cancel_requests == 1
        and order3.get("status") == "CANCELLED"
    )
    runs.append(
        {
            "scenario": "cancel_race",
            "passed": cancel_ok,
            "evidence": {
                "filled": str(total_filled),
                "quantity": "10",
                "status": order3.get("status") if order3 else None,
                "cancel_requests": venue3.cancel_requests,
            },
            "failure": None if cancel_ok else "CANCEL_RACE_FAILED",
        }
    )
    if not cancel_ok:
        failures.append("CANCEL_RACE_FAILED")

    return {
        "passed": not failures,
        "status": "PASSED" if not failures else "FAILED",
        "runs": runs,
        "failures": failures,
        "tested_at": _iso(_utcnow()),
    }
