"""通用历史回放引擎：A、B（双周期）与 A+B 组合，共用账本、成交与报告口径（F09/F10/F14/F15/F18/F19/F21）。"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import ROUND_DOWN, Decimal
from typing import Any

from ..adapters.markets import (
    Lot,
    apply_corporate_action,
    can_sell,
    consume_lots,
    create_lot,
    is_cn_trading_time,
    rules_for,
    sellable_quantity,
)
from ..portfolio.arbiter import EnvironmentState, RawSignal, arbitrate, update_environment
from ..strategies import a as strategy_a
from ..strategies import b as strategy_b
from ..strategies.engine import hit
from .market_data import bar_tuples

SCALE = 100


@dataclass
class ReplayConfig:
    market: str
    strategy_mode: str  # "A" | "B" | "AB" | "B_FILTERED"
    initial_cash: Decimal
    fee_rate: Decimal
    min_fee: Decimal
    slippage_ticks: int
    lot_size: Decimal
    b_branch: str = "B0"
    b_mode: str = "fixed"
    efficiency_filter: bool = False
    allow_short: bool = False
    max_single_risk: Decimal = Decimal("20000")
    a_params: dict[str, Any] = field(default_factory=dict)
    b_params: dict[str, Any] = field(default_factory=dict)
    instrument_rules: dict[str, Any] = field(default_factory=dict)
    start_at: datetime | None = None
    end_at: datetime | None = None
    seed: int = 42
    intraday: bool = False


@dataclass
class Position:
    strategy: str
    direction: int
    entry_bar: int
    entry_ts: datetime
    entry_price: Decimal
    quantity: Decimal
    stop: int  # integer price units (for A/B kernels)
    initial_stop: Decimal
    target: int | None
    decision_id: str | None
    signal_bar: int
    mode: str = "fixed"
    P: int | None = None
    active: bool = False
    exit_reason: str | None = None
    fee_entry: Decimal = Decimal(0)
    lots: list[Lot] = field(default_factory=list)
    blocked_events: list[dict[str, Any]] = field(default_factory=list)
    exit_blocked: bool = False
    exit_block_reason: str | None = None
    protection: str = "ACTIVE"

    def kernel(self) -> dict[str, Any]:
        return {
            "d": self.direction,
            "stop": self.stop,
            "S0": self.stop,
            "tp": self.target,
            "mode": self.mode,
            "P": self.P,
            "active": self.active,
            "entry": self.entry_bar,
            **({"exit": self.exit_reason} if self.exit_reason else {}),
        }


@dataclass
class ReplayResult:
    decisions: list[dict[str, Any]] = field(default_factory=list)
    plans: list[dict[str, Any]] = field(default_factory=list)
    fills: list[dict[str, Any]] = field(default_factory=list)
    trades: list[dict[str, Any]] = field(default_factory=list)
    ledger: list[dict[str, Any]] = field(default_factory=list)
    timeline: list[dict[str, Any]] = field(default_factory=list)
    open_position: dict[str, Any] | None = None
    final_cash: Decimal = Decimal(0)
    final_equity: Decimal = Decimal(0)
    equity_curve: list[dict[str, Any]] = field(default_factory=list)
    cash_currency: str = ""
    blocked_exits: list[dict[str, Any]] = field(default_factory=list)
    reconciliation: list[dict[str, Any]] = field(default_factory=list)


class ReplayEngine:
    """事件顺序推进的历史回放器。策略内核只产生候选，本类负责裁决、风控、成交、账本与报告。"""

    def __init__(self, cfg: ReplayConfig, bars: list[Any], fast_bars: list[Any] | None = None, instrument: Any | None = None):
        self.cfg = cfg
        self.bars = bars
        self.fast_bars = fast_bars or []
        self.tuples = bar_tuples(bars, SCALE)
        self.fast_tuples = bar_tuples(self.fast_bars, SCALE)
        self.instrument = instrument
        self.rules = rules_for(
            cfg.instrument_rules,
            cfg.market,
            price_tick=getattr(instrument, "price_tick", Decimal("0.01")) if instrument else Decimal("0.01"),
            quantity_step=getattr(instrument, "quantity_step", cfg.lot_size) if instrument else cfg.lot_size,
            min_notional=getattr(instrument, "min_notional", Decimal("0")) if instrument else Decimal("0"),
        )
        self.cash = cfg.initial_cash
        self.position: Position | None = None
        self.pending: dict[str, Any] | None = None
        self.env = EnvironmentState()
        self.a_ctx: dict[str, Any] = {}
        self.b_ctx: dict[str, Any] = {}
        self.seq = 0
        self.res = ReplayResult(final_cash=cfg.initial_cash, final_equity=cfg.initial_cash)
        self.equity_curve: list[dict[str, Any]] = []
        self._mark_price: Decimal = Decimal(0)
        self._last_decision_key: dict[str, str] = {}
        self._b_watch: dict[str, Any] | None = None

    # ---- helpers ----
    def _event(self, kind: str, payload: dict[str, Any], occurred_at: datetime | None = None) -> None:
        self.seq += 1
        self.res.timeline.append({"seq": self.seq, "kind": kind, "occurred_at": occurred_at, "payload": payload})

    def _ledger(self, entry_type: str, *, instrument_id: str, currency: str, quantity: Decimal, amount: Decimal, detail: dict[str, Any]) -> None:
        self.res.ledger.append(
            {
                "seq": len(self.res.ledger) + 1,
                "entry_type": entry_type,
                "instrument_id": instrument_id,
                "currency": currency,
                "quantity": str(quantity),
                "amount": str(amount),
                "balance_after": str(self.cash),
                "detail": detail,
            }
        )

    def _in_window(self, close_at: datetime) -> bool:
        if self.cfg.start_at and close_at < self.cfg.start_at:
            return False
        if self.cfg.end_at and close_at >= self.cfg.end_at:
            return False
        return True

    def _direction_for_b(self, i: int, close_at: datetime) -> int:
        """双周期：取收盘时间不晚于当前快周期收盘的最后一根慢周期趋势。"""
        if self.fast_tuples:
            # 慢周期方向：用截至当前可见的慢线数据（未来不可见）
            slow_idx = -1
            for j, fb in enumerate(self.fast_bars):
                if fb.close_at <= close_at:
                    slow_idx = j
            if slow_idx < 0:
                return 0
            return strategy_b.trend(self.tuples[: slow_idx + 1])
        return strategy_b.trend(self.tuples[: i + 1])

    def _quantity(self, price: Decimal, stop: Decimal) -> Decimal:
        unit_risk = abs(price - stop)
        if unit_risk <= 0 or price <= 0:
            return Decimal(0)
        qty = self.cfg.max_single_risk / unit_risk
        qty = min(qty, self.cash / price)
        qty = (qty / self.cfg.lot_size).to_integral_value(rounding=ROUND_DOWN) * self.cfg.lot_size
        if qty <= 0:
            qty = (self.cash * Decimal("0.2") / price / self.cfg.lot_size).to_integral_value(rounding=ROUND_DOWN) * self.cfg.lot_size
        return qty

    def _fee(self, notional: Decimal) -> Decimal:
        return max(self.cfg.min_fee, notional * self.cfg.fee_rate)

    def _buy(self, i: int, close_at: datetime, price: Decimal, stop: Decimal, target: Decimal | None, strategy: str, decision_id: str | None, qty: Decimal, mode: str = "fixed", P: int | None = None, signal_bar: int = 0) -> None:
        if self.cfg.market == "cn" and self.cfg.intraday and not is_cn_trading_time(close_at):
            return
        notional = price * qty
        fee = self._fee(notional)
        if notional + fee > self.cash:
            qty = ((self.cash - fee) / price / self.cfg.lot_size).to_integral_value(rounding=ROUND_DOWN) * self.cfg.lot_size
            if qty <= 0:
                return
            notional = price * qty
            fee = self._fee(notional)
        self.cash -= notional + fee
        lot = create_lot(self.cfg.market, qty, close_at, price)
        self.position = Position(
            strategy=strategy,
            direction=1,
            entry_bar=i,
            entry_ts=close_at,
            entry_price=price,
            quantity=qty,
            stop=int((stop * SCALE).to_integral_value()),
            initial_stop=stop,
            target=int((target * SCALE).to_integral_value()) if target is not None else None,
            decision_id=decision_id,
            signal_bar=signal_bar,
            mode=mode,
            P=P,
            fee_entry=fee,
            lots=[lot],
        )
        self._ledger("CASH", instrument_id=getattr(self.instrument, "id", ""), currency=self.cfg.market == "cn" and "CNY" or "USDT", quantity=qty, amount=-(notional + fee), detail={"side": "BUY", "price": str(price)})
        self._ledger("POSITION", instrument_id=getattr(self.instrument, "id", ""), currency="", quantity=qty, amount=notional, detail={"side": "BUY", "price": str(price)})
        self.res.fills.append({"bar": i, "at": close_at.isoformat(), "side": "BUY", "price": str(price), "quantity": str(qty), "fee": str(fee), "strategy": strategy, "decision_id": decision_id})
        self._event("fill", {"side": "BUY", "price": str(price), "quantity": str(qty), "fee": str(fee), "strategy": strategy, "decision_id": decision_id}, close_at)

    def _sell(self, i: int, close_at: datetime, price: Decimal, qty: Decimal, reason: str) -> bool:
        """卖出（可卖量受限时只卖可卖部分并保留受阻记录）。"""
        pos = self.position
        if pos is None or qty <= 0:
            return False
        ok, block_reason = can_sell(pos.lots, qty, close_at)
        if not ok:
            # 只卖可卖部分
            sellable = sellable_quantity(pos.lots, close_at)
            if sellable <= 0:
                pos.exit_blocked = True
                pos.exit_block_reason = block_reason
                self.res.blocked_exits.append({"bar": i, "at": close_at.isoformat(), "reason": block_reason, "quantity": str(qty), "strategy": pos.strategy})
                self._event("exit_blocked", {"reason": block_reason, "quantity": str(qty)}, close_at)
                return False
            qty = sellable
        sold, _cost = consume_lots(pos.lots, qty, close_at)
        proceeds = price * sold
        fee = self._fee(proceeds)
        self.cash += proceeds - fee
        pos.quantity -= sold
        remaining = sum((lot.remaining for lot in pos.lots), Decimal(0))
        self._ledger("CASH", instrument_id=getattr(self.instrument, "id", ""), currency=self.cfg.market == "cn" and "CNY" or "USDT", quantity=sold, amount=proceeds - fee, detail={"side": "SELL", "price": str(price), "reason": reason})
        self._ledger("FEE", instrument_id=getattr(self.instrument, "id", ""), currency=self.cfg.market == "cn" and "CNY" or "USDT", quantity=Decimal(0), amount=-fee, detail={"reason": reason})
        self.res.fills.append({"bar": i, "at": close_at.isoformat(), "side": "SELL", "price": str(price), "quantity": str(sold), "fee": str(fee), "strategy": pos.strategy, "decision_id": pos.decision_id})
        self._event("fill", {"side": "SELL", "price": str(price), "quantity": str(sold), "fee": str(fee), "strategy": pos.strategy, "reason": reason}, close_at)
        if remaining <= 0:
            # 归并为一笔交易
            self._close_trade(i, close_at, price, reason, sold)
            self.position = None
        else:
            pos.exit_blocked = True
            pos.exit_block_reason = "T_PLUS_ONE" if remaining > 0 else None
            self.res.blocked_exits.append({"bar": i, "at": close_at.isoformat(), "reason": block_reason or "T_PLUS_ONE", "quantity": str(remaining), "strategy": pos.strategy})
        return True

    def _close_trade(self, i: int, close_at: datetime, exit_price: Decimal, reason: str, sold_qty: Decimal) -> None:
        pos = self.position
        assert pos is not None
        entry_price = pos.entry_price
        gross = (exit_price - entry_price) * pos.quantity if False else (exit_price - entry_price) * sold_qty
        total_fee = pos.fee_entry + self._fee(exit_price * sold_qty)
        net = gross - total_fee
        risk_per_unit = abs(entry_price - pos.initial_stop)
        net_r = float(net / (risk_per_unit * sold_qty)) if risk_per_unit > 0 else None
        trade = {
            "strategy": pos.strategy,
            "decision_id": pos.decision_id,
            "entry_at": pos.entry_ts.isoformat(),
            "exit_at": close_at.isoformat(),
            "entry_price": str(entry_price),
            "exit_price": str(exit_price),
            "quantity": str(sold_qty),
            "fee": str(total_fee),
            "net": str(net),
            "net_r": net_r,
            "reason": reason,
            "stop": str(pos.initial_stop),
            "exit_bar": i,
        }
        self.res.trades.append(trade)
        self._event("exit", trade, close_at)

    # ---- main loop ----
    def run(self) -> ReplayResult:
        total = len(self.tuples)
        if total == 0:
            return self.res
        for i in range(total):
            bar = self.tuples[i]
            o, h, l, c = bar
            bar_row = self.bars[i]
            close_at = bar_row.close_at
            # 评价窗口右开：到达终点即停止推进，避免窗口外交易计入本窗口
            if self.cfg.end_at and close_at >= self.cfg.end_at:
                break
            self._mark_price = Decimal(c) / SCALE

            # 1. 开盘：执行待入场计划
            if self.pending is not None:
                q, self.pending = self.pending, None
                if self.cfg.end_at and close_at > self.cfg.end_at:
                    self._event("rejected", {"reason": "WINDOW_END", "signal_at": q.get("signal_at")}, close_at)
                    q = None
                e = o + q["d"] * self.cfg.slippage_ticks if q is not None else 0
                plan = None if q is None else (strategy_a.enter(q, o, e) if q["strategy"] == "A" else strategy_b.enter(q, o, e))
                if plan is not None and plan["stop"] > self.cfg.slippage_ticks:
                    price = Decimal(e) / SCALE
                    stop = Decimal(plan["stop"]) / SCALE
                    qty = self._quantity(price, stop)
                    if qty > 0:
                        target = Decimal(plan["tp"]) / SCALE if plan.get("tp") is not None else None
                        self._buy(
                            i,
                            close_at,
                            price,
                            stop,
                            target,
                            q["strategy"],
                            q.get("decision_id"),
                            qty,
                            mode=q.get("mode", "fixed"),
                            P=q.get("P"),
                            signal_bar=q.get("signal_at", i - 1),
                        )
                else:
                    self._event("rejected", {"reason": "PRICE_OUT_OF_RANGE", "signal_at": q.get("signal_at")}, close_at)

            # 2. 持仓管理
            if self.position is not None:
                pos = self.position
                # 非交易时段：A 股停牌/非交易时间不成交
                if self.cfg.market == "cn" and self.cfg.intraday and not is_cn_trading_time(close_at) and not pos.exit_blocked:
                    pass
                kernel = pos.kernel()
                fill = hit(kernel, bar, self.cfg.slippage_ticks)
                if fill is None:
                    if pos.strategy == "B":
                        # 仅用可见数据
                        prev_stop = kernel["stop"]
                        prev_active = kernel.get("active", False)
                        strategy_b.manage(self.tuples[: i + 1], kernel)
                        pos.stop = kernel["stop"]
                        pos.active = kernel.get("active", pos.active)
                        # F34：移损只收紧且次根生效；保护生效时间可见
                        if not prev_active and kernel.get("active"):
                            self._event(
                                "protection_active",
                                {
                                    "strategy": "B",
                                    "mode": self.cfg.b_mode,
                                    "stop": str(Decimal(kernel["stop"]) / SCALE),
                                    "effective_at": close_at.isoformat(),
                                    "swing_center": kernel.get("swing"),
                                },
                                close_at,
                            )
                        if kernel["stop"] != prev_stop:
                            tightened = (kernel["stop"] - prev_stop) * (1 if kernel.get("d", 1) > 0 else -1) > 0
                            self._event(
                                "stop_moved",
                                {
                                    "strategy": "B",
                                    "from": str(Decimal(prev_stop) / SCALE),
                                    "to": str(Decimal(kernel["stop"]) / SCALE),
                                    "tightened_only": bool(tightened),
                                    "swing_center": kernel.get("swing"),
                                    "confirmed_at": close_at.isoformat(),
                                    "effective_from_bar": i + 1,
                                    "effective_at": self.bars[i + 1].close_at.isoformat() if i + 1 < total else None,
                                },
                                close_at,
                            )
                    else:
                        strategy_a.manage(self.tuples[: i + 1], kernel)
                    if kernel.get("exit"):
                        pos.exit_reason = kernel["exit"]
                    if pos.exit_blocked and pos.exit_block_reason == "T_PLUS_ONE":
                        # 之前因 T+1 受阻的止损，在可卖窗口重新尝试
                        ok, _ = can_sell(pos.lots, pos.quantity, close_at)
                        if ok and self.cfg.market == "cn" and (is_cn_trading_time(close_at) or not self.cfg.intraday):
                            self._sell(i, close_at, Decimal(c) / SCALE, pos.quantity, "STOP_BLOCKED_RETRY")
                            if self.position is None:
                                continue
                else:
                    why, x = fill
                    self._sell(i, close_at, Decimal(x) / SCALE, pos.quantity, why)

            # 3. 收盘：决策
            if not self._in_window(close_at):
                continue
            in_slow_warmup = i >= 139
            # 慢周期环境
            if i >= 199:
                self.env = update_environment(self.env, self.tuples[: i + 1])

            raw_a: RawSignal | None = None
            raw_b: RawSignal | None = None
            if self.cfg.strategy_mode in ("A", "AB") and in_slow_warmup:
                qa = strategy_a.signal(self.tuples[: i + 1], self.a_ctx, **({"compressed": self.cfg.a_params.get("compressed", True)} if self.cfg.a_params else {}))
                if qa is not None:
                    raw_a = RawSignal("A", qa["d"], True, qa)
            if self.cfg.strategy_mode in ("B", "AB", "B_FILTERED"):
                # B 的确认在快周期；若快周期无数据（如日线样例）则退回用当前根
                qb = strategy_b.signal(self.tuples[: i + 1], self.b_ctx, branch=self.cfg.b_branch, mode=self.cfg.b_mode)
                if qb is not None:
                    raw_b = RawSignal("B", qb["d"], True, qb)

            occupied = self.position is not None or self.pending is not None
            # 只在存在信号或需要记录状态时创建决策：每根满足预热后的慢线收盘都记录
            if in_slow_warmup:
                # 单独运行 B 时按原始条件执行，不叠加组合层的效率许可
                arb_env = self.env
                if self.cfg.strategy_mode == "B":
                    if raw_b is not None and raw_b.direction != 0:
                        arb_env = EnvironmentState(state="B_LONG" if raw_b.direction > 0 else "B_SHORT")
                    else:
                        arb_env = EnvironmentState(state="WAIT")
                result = arbitrate(a=raw_a, b=raw_b, env=arb_env, occupied=occupied, short_allowed=self.cfg.allow_short)
                # 效率过滤：仅影响 B
                if result.selected == "B" and self.cfg.efficiency_filter and raw_b is not None:
                    score = self.env.score
                    if self.env.direction != raw_b.direction or score is None or score < 0.35:
                        result = type(result)(None, "STRATEGY", "B_NOT_ALLOWED", result.regime, result.raw_signals)
                dec_id = f"d_{len(self.res.decisions)+1:05d}"
                plan_payload: dict[str, Any] | None = None
                selected = result.selected
                reason = result.reason_code
                stage = result.stage
                if raw_b is not None:
                    b_detail = raw_b.detail
                    confirm_at = close_at
                    swing_center_bar = b_detail.get("r", b_detail.get("u", b_detail.get("a", b_detail.get("k"))))
                    if swing_center_bar is not None and isinstance(swing_center_bar, int) and 0 <= swing_center_bar < len(self.bars):
                        swing_center_at = self.bars[swing_center_bar].close_at.isoformat()
                    else:
                        swing_center_at = None
                    self._event(
                        "b_signal",
                        {
                            "branch": self.cfg.b_branch,
                            "mode": self.cfg.b_mode,
                            "direction": raw_b.direction,
                            "stage": b_detail.get("stage"),
                            "swing_center": swing_center_bar,
                            "swing_center_at": swing_center_at,
                            "confirmed_at": confirm_at.isoformat(),
                            "confirm_bar": i,
                            "protection_at_entry": b_detail.get("initial") is not None,
                            "initial_stop": str(Decimal(b_detail["initial"]) / SCALE) if b_detail.get("initial") is not None else None,
                            "target": str(Decimal(b_detail["target"]) / SCALE) if b_detail.get("target") is not None else None,
                            "experiment_only": self.cfg.strategy_mode != "B" and (self.cfg.b_branch != "B0" or self.cfg.b_mode != "fixed"),
                        },
                        close_at,
                    )
                if selected is not None:
                    src = raw_a if selected == "A" else raw_b
                    assert src is not None
                    if selected == "A":
                        next_open = Decimal(self.tuples[i + 1][0]) / SCALE if i + 1 < total else Decimal(c) / SCALE
                        stop_price = next_open - Decimal(src.detail["distance"]) / SCALE
                        qty = self._quantity(next_open, stop_price)
                        plan_payload = {"strategy": "A", "quantity": str(qty), "entry_price": str(next_open), "stop_price": str(stop_price), "target_price": None, "distance": src.detail["distance"]}
                        pending_q = dict(src.detail, strategy="A", decision_id=dec_id, signal_at=i, plan_id=f"plan_{dec_id}")
                        self.pending = pending_q
                        stage = "RISK"
                        reason = "PLAN_CREATED" if qty > 0 else "QUANTITY_TOO_SMALL"
                    else:
                        # B：下一根开盘执行；确认价已冻结在 detail 中
                        next_open = Decimal(self.tuples[i + 1][0]) / SCALE if i + 1 < total else Decimal(c) / SCALE
                        # 入场价校验在次开盘由 enter() 完成
                        plan_payload = {
                            "strategy": "B",
                            "quantity": str(self._quantity(next_open, Decimal(src.detail["initial"]) / SCALE)),
                            "entry_price": str(next_open),
                            "stop_price": str(Decimal(src.detail["initial"]) / SCALE),
                            "target_price": str(Decimal(src.detail["target"]) / SCALE),
                            "branch": self.cfg.b_branch,
                            "mode": self.cfg.b_mode,
                            "swing_center": src.detail.get("r", src.detail.get("u", src.detail.get("a", src.detail.get("k")))),
                            "confirmed_at": close_at.isoformat(),
                        }
                        pending_q = dict(src.detail, strategy="B", decision_id=dec_id, signal_at=i, plan_id=f"plan_{dec_id}", mode=self.cfg.b_mode)
                        self.pending = pending_q
                        stage = "RISK"
                        reason = "PLAN_CREATED"
                    self.res.plans.append({"id": f"plan_{dec_id}", "decision_id": dec_id, "strategy": selected, **plan_payload, "status": "RESERVED"})
                decision = {
                    "id": dec_id,
                    "close_at": close_at.isoformat(),
                    "raw_signals": result.raw_signals,
                    "regime": result.regime,
                    "selected_strategy": selected,
                    "stage": stage,
                    "reason_code": reason,
                    "plan_id": f"plan_{dec_id}" if plan_payload else None,
                    "evidence": {
                        "environment": {"state": self.env.state, "score": self.env.score, "efficiency": self.env.efficiency, "direction": self.env.direction},
                        "signal": {k: str(v) for k, v in (raw_a.detail if raw_a else raw_b.detail if raw_b else {}).items()},
                        "plan": plan_payload,
                    },
                }
                self.res.decisions.append(decision)
                self._event("decision", {"decision_id": dec_id, "reason_code": reason, "selected_strategy": selected, "stage": stage, "raw_signals": result.raw_signals}, close_at)

            # 净值曲线
            if i % max(1, total // 100) == 0 or i == total - 1:
                equity = self.cash + (self.position.quantity * self._mark_price if self.position else Decimal(0))
                self.equity_curve.append({"t": close_at.isoformat(), "equity": str(equity), "cash": str(self.cash)})

        # 收尾
        if self.position is not None:
            pos = self.position
            self.res.open_position = {
                "strategy": pos.strategy,
                "entry_at": pos.entry_ts.isoformat(),
                "entry_price": str(pos.entry_price),
                "quantity": str(pos.quantity),
                "stop": str(pos.initial_stop),
                "decision_id": pos.decision_id,
                "exit_blocked": pos.exit_blocked,
                "exit_block_reason": pos.exit_block_reason,
            }
        self.res.final_cash = self.cash
        self.res.final_equity = self.cash + (self.position.quantity * self._mark_price if self.position else Decimal(0))
        self.res.equity_curve = self.equity_curve
        return self.res

    def _b_signal_fast(self, f_idx: int) -> dict[str, Any] | None:
        """快周期 B 信号：方向来自慢周期，形态来自快周期。"""
        # 简化：在快周期序列上运行 B 状态机，但方向强制为慢周期方向
        hist = self.fast_tuples[: f_idx + 1]
        d = self._direction_for_b(0, self.fast_bars[f_idx].close_at)
        if d == 0:
            self.b_ctx.pop("watch", None)
            return None
        # 用 B 的 signal 逻辑：临时把方向注入
        q = strategy_b.signal(hist, self.b_ctx, branch=self.cfg.b_branch, mode=self.cfg.b_mode)
        if q is not None and q["d"] == d:
            return q
        return None
