"""回测服务：参数预检、运行清单、回放执行、报告与任务队列（F09–F13）。"""
from __future__ import annotations

import hashlib
import json
import time
import uuid
from datetime import datetime, timedelta, timezone
from decimal import ROUND_DOWN, Decimal
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ..errors import AppError
from ..events import emit_event
from ..models import (
    BacktestEvent,
    Bar,
    DatasetManifest,
    Decision,
    Job,
    Run,
    StrategyVersion,
    TradePlan,
    new_id,
    utcnow,
)
from ..portfolio.arbiter import ArbitrationResult, EnvironmentState, RawSignal, arbitrate, update_environment
from ..strategies import a as strategy_a
from ..strategies import b as strategy_b
from ..strategies.engine import hit
from ..strategies.indicators import trend_direction
from .market_data import bar_tuples, load_bars

SUPPORTED_STRATEGIES = {"A", "B", "AB", "B_FILTERED"}
FILL_MODELS = {"NEXT_OPEN", "EXECUTABLE"}
DEFAULT_COSTS = {
    "cn": {"fee_rate": "0.0003", "min_fee": "5", "slippage": "0.01", "currency": "CNY"},
    "crypto": {"fee_rate": "0.001", "min_fee": "0", "slippage": "0.01", "currency": "USDT"},
}


def model_catalog(market: str) -> dict[str, Any]:
    return {
        "market": market,
        "fill_models": [
            {"id": "NEXT_OPEN", "label": "次开盘近似", "description": "下一根开盘价加不利滑点，理想成交假设"},
            {"id": "EXECUTABLE", "label": "可执行回放", "description": "使用信号可见后可获得的第一笔有效报价"},
        ],
        "cost_models": [
            {"id": f"{market}_default_cost", "label": "默认成本", **DEFAULT_COSTS[market]},
        ],
        "risk_profiles": [
            {"id": "demo_risk_v1", "label": "样例风控", "max_account_risk": "10000", "max_single_risk": "1000", "lot_size": "100" if market == "cn" else "0.0001"},
        ],
        "strategies": [
            {"id": "A", "label": "系统 A · 波动率压缩后突破"},
            {"id": "B", "label": "系统 B · 趋势回调后恢复"},
            {"id": "AB", "label": "A + B 组合"},
            {"id": "B_FILTERED", "label": "带效率过滤的 B"},
        ],
        "default_strategy_versions": default_strategy_versions(market),
    }


def default_strategy_versions(market: str) -> dict[str, str]:
    suffix = "v1"
    return {
        "A": f"a_{suffix}",
        "B": f"b0_fixed_{suffix}",
        "B_FILTERED": f"b0_fixed_filtered_{suffix}",
        "AB": f"ab_{suffix}",
    }


def validate_request(db: Session, market: str, payload: dict[str, Any]) -> dict[str, Any]:
    """参数预检：数据覆盖、预热根数、参数与权限。返回规范化的运行请求。"""
    dataset_id = payload.get("dataset_id")
    if not dataset_id:
        raise AppError(422, "VALIDATION_ERROR", "缺少 dataset_id")
    ds = db.get(DatasetManifest, dataset_id)
    if ds is None:
        raise AppError(404, "NOT_FOUND", "数据集不存在", {"dataset_id": dataset_id})
    if ds.market != market:
        raise AppError(422, "MARKET_MISMATCH", "数据集不属于当前市场", {"dataset_id": dataset_id, "market": market})
    timeframes = payload.get("timeframes") or {}
    slow_tf = timeframes.get("slow") or ("1d" if market == "cn" else "4h")
    fast_tf = timeframes.get("fast") or ("60m" if market == "cn" else "1h")
    if slow_tf not in (ds.timeframes or []):
        raise AppError(422, "DATASET_MISSING_TIMEFRAME", f"数据集缺少 {slow_tf} 周期", {"timeframe": slow_tf})
    strategies = payload.get("strategies") or ["A"]
    if isinstance(strategies, str):
        strategies = [strategies]
    for s in strategies:
        if s not in SUPPORTED_STRATEGIES:
            raise AppError(422, "UNSUPPORTED_STRATEGY", f"不支持的策略 {s}", {"strategy": s})
    if "AB" in strategies and ("A" not in strategies and "B" not in strategies):
        strategies = ["A", "B"]
    if "AB" in strategies:
        strategies = [s for s in strategies if s != "AB"] + ["A", "B"]
    fill_model = payload.get("fill_model") or "NEXT_OPEN"
    if fill_model not in FILL_MODELS:
        raise AppError(422, "INVALID_FILL_MODEL", "未知撮合模型", {"fill_model": fill_model})
    initial_cash = payload.get("initial_cash") or {}
    if isinstance(initial_cash, dict):
        amount = str(initial_cash.get("amount", "100000"))
    else:
        amount = str(initial_cash)
    try:
        cash = Decimal(amount)
    except Exception:
        raise AppError(422, "INVALID_AMOUNT", "初始资金格式非法")
    if cash <= 0:
        raise AppError(422, "INVALID_AMOUNT", "初始资金必须为正")
    start_at = _parse_dt(payload.get("start_at"))
    end_exclusive = _parse_dt(payload.get("end_exclusive") or payload.get("end_at"))
    # 预热检查：按数据集实际最大根数
    instrument_id = payload.get("instrument_id")
    from .instruments import find_instrument, seed_instruments

    seed_instruments(db, market)
    if not instrument_id:
        universe_id = payload.get("universe_id")
        if universe_id:
            from ..models import Universe, UniverseMember

            uni = db.get(Universe, universe_id)
            if uni is None or uni.market != market:
                raise AppError(404, "NOT_FOUND", "标的池不存在")
            member = db.execute(select(UniverseMember).where(UniverseMember.universe_id == uni.id)).scalars().first()
            instrument_id = member.instrument_id if member else None
        if not instrument_id:
            inst = find_instrument(db, market, ds.instruments[0] if ds.instruments else "")
            instrument_id = inst.id if inst else None
    inst = find_instrument(db, market, instrument_id or "")
    if inst is None:
        raise AppError(422, "INSTRUMENT_NOT_FOUND", "找不到可用标的")
    bars = load_bars(db, dataset_id=ds.id, instrument_id=inst.id, timeframe=slow_tf)
    required = 200 if any(s in ("B", "B_FILTERED") for s in strategies) else 140
    warnings: list[str] = []
    if len(bars) < required:
        raise AppError(
            422,
            "WARMUP_REQUIRED",
            f"预热不足，需要 {required} 根 {slow_tf}，当前 {len(bars)} 根，缺少 {required - len(bars)} 根",
            {"required": required, "available": len(bars), "missing": required - len(bars), "timeframe": slow_tf},
        )
    if fill_model == "EXECUTABLE":
        warnings.append("当前样例仅支持次开盘近似，已按 NEXT_OPEN 执行")
        fill_model = "NEXT_OPEN"
    strategy_versions = payload.get("strategy_versions") or default_strategy_versions(market)
    b_mode = payload.get("b_mode") or "fixed"
    b_branch = payload.get("b_branch") or "B0"
    return {
        "market": market,
        "dataset_id": ds.id,
        "instrument_id": inst.id,
        "universe_id": payload.get("universe_id"),
        "strategies": strategies,
        "timeframes": {"slow": slow_tf, "fast": fast_tf},
        "start_at": start_at.isoformat() if start_at else None,
        "end_exclusive": end_exclusive.isoformat() if end_exclusive else None,
        "initial_cash": str(cash),
        "cost_model_id": payload.get("cost_model_id") or f"{market}_default_cost",
        "risk_profile_id": payload.get("risk_profile_id") or "demo_risk_v1",
        "fill_model": fill_model,
        "seed": int(payload.get("seed", 42)),
        "strategy_versions": strategy_versions,
        "portfolio_version": payload.get("portfolio_version") or "ab_v1",
        "b_branch": b_branch,
        "b_mode": b_mode,
        "bar_count": len(bars),
        "warmup_required": required,
        "warnings": warnings,
    }


def _parse_dt(value: Any) -> datetime | None:
    if not value:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    text = str(value)
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def create_run(db: Session, *, market: str, payload: dict[str, Any], user_id: str | None) -> Run:
    normalized = validate_request(db, market, payload)
    run_id = new_id("run")
    run = Run(
        id=run_id,
        market=market,
        status="QUEUED",
        request=normalized,
        manifest={
            "dataset_id": normalized["dataset_id"],
            "instrument_id": normalized["instrument_id"],
            "strategies": normalized["strategies"],
            "timeframes": normalized["timeframes"],
            "fill_model": normalized["fill_model"],
            "strategy_versions": normalized["strategy_versions"],
            "portfolio_version": normalized["portfolio_version"],
            "cost_model_id": normalized["cost_model_id"],
            "risk_profile_id": normalized["risk_profile_id"],
            "seed": normalized["seed"],
            "code_version": "0.1.0",
        },
        dataset_id=normalized["dataset_id"],
        universe_id=normalized.get("universe_id"),
        strategy_versions=normalized["strategy_versions"],
        portfolio_version=normalized["portfolio_version"],
        start_at=_parse_dt(normalized["start_at"]),
        end_at=_parse_dt(normalized["end_exclusive"]),
        initial_cash=Decimal(normalized["initial_cash"]),
        cost_model_id=normalized["cost_model_id"],
        risk_profile_id=normalized["risk_profile_id"],
        fill_model=normalized["fill_model"],
        seed=normalized["seed"],
        owner_id=user_id,
        owner_scope={"user_id": user_id, "market": market},
        worker_generation=0,
    )
    db.add(run)
    db.flush()
    job = Job(kind="BACKTEST", market=market, resource_id=run_id, status="QUEUED", payload={"run_id": run_id})
    db.add(job)
    emit_event(db, event_type="run.progress", market=market, resource_id=run_id, payload={"status": "QUEUED"}, version=1)
    db.flush()
    return run


# ------------------------------------------------------------
# 回放执行
# ------------------------------------------------------------


def _plan_quantity(price: Decimal, stop: Decimal, cash: Decimal, risk_profile: dict[str, Any], market: str, lot_size: Decimal) -> Decimal:
    budget = Decimal(str(risk_profile.get("max_single_risk", "1000")))
    unit_risk = abs(price - stop)
    if unit_risk <= 0:
        return Decimal(0)
    qty = budget / unit_risk
    max_affordable = cash / price if price > 0 else Decimal(0)
    qty = min(qty, max_affordable)
    return (qty / lot_size).to_integral_value(rounding=ROUND_DOWN) * lot_size


def execute_run(db: Session, run_id: str, *, worker_generation: int = 1) -> Run:
    """执行一次回测：按事件顺序推进，保存逐笔决策、计划、成交与报告。"""
    run = db.get(Run, run_id)
    if run is None:
        raise AppError(404, "NOT_FOUND", "回测不存在")
    if run.status in ("SUCCEEDED", "FAILED", "CANCELLED"):
        return run
    request = run.request
    market = run.market
    slow_tf = request["timeframes"]["slow"]
    fast_tf = request["timeframes"]["fast"]
    strategies = request["strategies"]
    instrument_id = request["instrument_id"]
    scale = 100
    run.status = "RUNNING"
    run.started_at = utcnow()
    run.heartbeat_at = utcnow()
    run.worker_generation = worker_generation
    run.attempt += 1
    run.version += 1
    db.flush()
    emit_event(db, event_type="run.progress", market=market, resource_id=run.id, payload={"status": "RUNNING", "progress": 0.0}, version=run.version)
    db.commit()

    bars = load_bars(db, dataset_id=request["dataset_id"], instrument_id=instrument_id, timeframe=slow_tf)
    tuples = bar_tuples(bars, scale)
    cost = DEFAULT_COSTS[market]
    fee_rate = Decimal(cost["fee_rate"])
    min_fee = Decimal(cost["min_fee"])
    slip = int(Decimal(cost["slippage"]) * scale)
    lot_size = Decimal("100") if market == "cn" else Decimal("0.0001")
    risk_profile = {"max_single_risk": "20000"}
    cash = Decimal(request["initial_cash"])
    position: dict[str, Any] | None = None
    pending: dict[str, Any] | None = None
    env = EnvironmentState()
    decision_rows: list[Decision] = []
    plan_rows: list[TradePlan] = []
    events: list[dict[str, Any]] = []
    closed_trades: list[dict[str, Any]] = []
    seq = 0
    total = len(tuples)
    start_at = run.start_at
    end_at = run.end_at
    last_decisions: dict[int, tuple[Any, ...]] = {}

    def add_event(kind: str, payload: dict[str, Any], occurred_at: datetime | None = None) -> None:
        nonlocal seq
        seq += 1
        events.append({"seq": seq, "kind": kind, "payload": payload, "occurred_at": occurred_at})

    def make_decision(close_at: datetime, result: ArbitrationResult, plan: dict[str, Any] | None, extra: dict[str, Any] | None = None) -> Decision:
        evidence = {
            "raw_signals": result.raw_signals,
            "environment": env.state,
            "environment_score": env.score,
            "environment_efficiency": env.efficiency,
            "close_at": close_at.isoformat(),
            **(extra or {}),
        }
        dec = Decision(
            id=new_id("dec"),
            market=market,
            run_id=run.id,
            environment="BACKTEST",
            instrument_id=instrument_id,
            close_at=close_at,
            dataset_id=request["dataset_id"],
            raw_signals=result.raw_signals,
            regime=result.regime,
            selected_strategy=result.selected,
            stage=result.stage,
            reason_code=result.reason_code,
            plan_id=None,
            evidence=evidence,
            version=1,
        )
        db.add(dec)
        db.flush()
        if plan is not None:
            tp = TradePlan(
                id=new_id("plan"),
                market=market,
                run_id=run.id,
                decision_id=dec.id,
                instrument_id=instrument_id,
                strategy=result.selected or "",
                direction="LONG",
                quantity=plan["quantity"],
                entry_price=plan["entry_price"],
                stop_price=plan["stop_price"],
                target_price=plan.get("target_price"),
                status="FILLED",
                detail=plan,
            )
            db.add(tp)
            db.flush()
            dec.plan_id = tp.id
            plan_rows.append(tp)
            evidence["plan"] = plan
        decision_rows.append(dec)
        add_event("decision", {"decision_id": dec.id, "reason_code": dec.reason_code, "selected_strategy": dec.selected_strategy, "stage": dec.stage, "raw_signals": dec.raw_signals}, close_at)
        return dec

    for i, bar in enumerate(tuples):
        o, h, l, c = bar
        bar_row = bars[i]
        close_at = bar_row.close_at
        if run.cancel_requested or _cancel_requested(db, run.id):
            run.status = "CANCELLED"
            run.finished_at = utcnow()
            run.version += 1
            emit_event(db, event_type="run.progress", market=market, resource_id=run.id, payload={"status": "CANCELLED", "progress": float(run.progress)}, version=run.version)
            db.commit()
            return run

        # 1. 开盘：执行待入场计划
        if pending is not None:
            q, pending = pending, None
            e = o + q["d"] * slip
            plan = strategy_a.enter(q, o, e)
            if plan is not None and plan["stop"] > slip:
                price_dec = Decimal(e) / scale
                stop_dec = Decimal(plan["stop"]) / scale
                qty = _plan_quantity(price_dec, stop_dec, cash, risk_profile, market, lot_size)
                if qty > 0:
                    notional = price_dec * qty
                    fee = max(min_fee, notional * fee_rate)
                    cash -= notional + fee
                    position = {
                        "d": q["d"],
                        "strategy": q.get("strategy", "A"),
                        "entry": i,
                        "E": e,
                        "stop": plan["stop"],
                        "S0": plan["stop"],
                        "tp": plan.get("tp"),
                        "qty": qty,
                        "fee_entry": fee,
                        "entry_price": price_dec,
                        "signal_at": q.get("signal_at", i - 1),
                        "decision_id": q.get("decision_id"),
                        "mode": q.get("mode", "fixed"),
                        "P": q.get("P"),
                        "active": q.get("active", False),
                        "plan_id": q.get("plan_id"),
                    }
                    add_event("fill", {"side": "BUY", "price": str(price_dec), "quantity": str(qty), "fee": str(fee), "strategy": position["strategy"], "decision_id": position["decision_id"]}, close_at)
            else:
                add_event("rejected", {"reason": "PRICE_OUT_OF_RANGE", "signal_at": q.get("signal_at")}, close_at)

        # 2. 持仓管理
        if position is not None:
            fill = hit(position, bar, slip)
            if fill is None:
                if position["strategy"] == "B":
                    strategy_b.manage(tuples[: i + 1], position)
                else:
                    strategy_a.manage(tuples[: i + 1], position)
            else:
                why, x = fill
                exit_price = Decimal(x) / scale
                proceeds = exit_price * position["qty"]
                fee_exit = max(min_fee, proceeds * fee_rate)
                cash += proceeds - fee_exit
                entry_price = position["entry_price"]
                gross = (exit_price - entry_price) * position["qty"]
                net = gross - position["fee_entry"] - fee_exit
                risk_per_unit = abs(position["entry_price"] - Decimal(position["S0"]) / scale)
                net_r = float(net / (risk_per_unit * position["qty"])) if risk_per_unit > 0 else None
                trade = {
                    "strategy": position["strategy"],
                    "decision_id": position["decision_id"],
                    "entry_at": bars[position["entry"]].close_at.isoformat(),
                    "exit_at": close_at.isoformat(),
                    "entry_price": str(entry_price),
                    "exit_price": str(exit_price),
                    "quantity": str(position["qty"]),
                    "fee": str(position["fee_entry"] + fee_exit),
                    "net": str(net),
                    "net_r": net_r,
                    "reason": why,
                    "stop": str(Decimal(position["S0"]) / scale),
                    "exit_bar": i,
                }
                closed_trades.append(trade)
                add_event("exit", trade, close_at)
                position = None

        # 3. 收盘：环境与信号
        if i >= 199 and slow_tf in ("1d", "4h", "1h"):
            env = update_environment(env, tuples[: i + 1])
        raw_a: RawSignal | None = None
        raw_b: RawSignal | None = None
        a_ctx: dict[str, Any] = {}
        if "A" in strategies:
            qa = strategy_a.signal(tuples[: i + 1], a_ctx)
            if qa is not None:
                raw_a = RawSignal(strategy="A", direction=qa["d"], confirmed=True, detail=qa)
        if "B" in strategies or "B_FILTERED" in strategies:
            # 系统 B 在快周期确认；慢周期按日线演示时，以当前根作为交易周期简化
            b_ctx: dict[str, Any] = {}
            qb = strategy_b.signal(tuples[: i + 1], b_ctx, branch=request.get("b_branch", "B0"), mode=request.get("b_mode", "fixed"))
            if qb is not None:
                raw_b = RawSignal(strategy="B", direction=qb["d"], confirmed=True, detail=qb)

        occupied = position is not None or pending is not None
        # 同刻裁决：只有存在候选信号或到达评价区间时记录决策
        in_window = True
        if start_at is not None and close_at < start_at:
            in_window = False
        if end_at is not None and close_at > end_at:
            in_window = False
        if in_window and i >= 139:
            result = arbitrate(a=raw_a, b=raw_b, env=env, occupied=occupied, short_allowed=False)
            plan_payload = None
            if result.selected == "A" and raw_a is not None and not occupied and in_window:
                # 下一根开盘成交：冻结距离与止损在下一根开盘时计算
                q = dict(raw_a.detail)
                q["strategy"] = "A"
                q["decision_id"] = None
                # 先创建决策以取得 ID
                dec = make_decision(close_at, result, None, {"signal": {k: str(v) for k, v in q.items()}})
                q["decision_id"] = dec.id
                next_open = Decimal(tuples[i + 1][0]) / scale if i + 1 < total else Decimal(c) / scale
                stop = next_open - Decimal(q["distance"]) / scale
                # 风险预算按名义金额的 20% 上限，避免单位风险过大导致零数量
                qty = _plan_quantity(next_open, stop, cash, risk_profile, market, lot_size)
                if qty <= 0:
                    max_qty = (cash * Decimal("0.2") / next_open / lot_size).to_integral_value(rounding=ROUND_DOWN) * lot_size
                    qty = max_qty if max_qty > 0 else lot_size
                plan_payload = {"quantity": qty, "entry_price": next_open, "stop_price": stop, "target_price": None, "distance": q["distance"], "boundary": q["boundary"]}
                dec.selected_strategy = "A"
                dec.stage = "RISK"
                dec.reason_code = "PLAN_CREATED"
                dec.evidence = {**dec.evidence, "plan": {k: str(v) for k, v in plan_payload.items()}}
                pending = q
                # 记录 plan 行
                tp = TradePlan(
                    id=new_id("plan"),
                    market=market,
                    run_id=run.id,
                    decision_id=dec.id,
                    instrument_id=instrument_id,
                    strategy="A",
                    direction="LONG",
                    quantity=qty,
                    entry_price=next_open,
                    stop_price=stop,
                    status="RESERVED",
                    detail={k: str(v) for k, v in plan_payload.items()},
                )
                db.add(tp)
                db.flush()
                dec.plan_id = tp.id
                q["plan_id"] = tp.id
                plan_rows.append(tp)
            else:
                make_decision(close_at, result, None, {"signal": _signal_evidence(raw_a, raw_b)})
        # 进度与心跳
        if i % max(1, total // 20) == 0 or i == total - 1:
            run.progress = Decimal(min(0.99, (i + 1) / total))
            run.heartbeat_at = utcnow()
            run.version += 1
            emit_event(db, event_type="run.progress", market=market, resource_id=run.id, payload={"status": "RUNNING", "progress": float(run.progress)}, version=run.version)
            db.commit()

    # 收尾
    report = build_report(run, closed_trades, cash, request, position)
    run.result = report
    run.status = "SUCCEEDED"
    run.progress = Decimal(1)
    run.finished_at = utcnow()
    run.version += 1
    for ev in events:
        db.add(
            BacktestEvent(
                run_id=run.id,
                seq=ev["seq"],
                kind=ev["kind"],
                instrument_id=instrument_id,
                occurred_at=ev["occurred_at"],
                payload=ev["payload"],
            )
        )
    emit_event(db, event_type="run.progress", market=market, resource_id=run.id, payload={"status": "SUCCEEDED", "progress": 1.0}, version=run.version)
    db.commit()
    return run


def _signal_evidence(raw_a: RawSignal | None, raw_b: RawSignal | None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if raw_a is not None:
        out["A"] = {k: (str(v) if not isinstance(v, (int, float, bool, type(None))) else v) for k, v in raw_a.detail.items()}
    if raw_b is not None:
        out["B"] = {k: (str(v) if not isinstance(v, (int, float, bool, type(None))) else v) for k, v in raw_b.detail.items()}
    return out


def _cancel_requested(db: Session, run_id: str) -> bool:
    value = db.execute(select(Run.cancel_requested).where(Run.id == run_id)).scalar_one_or_none()
    return bool(value)


def build_report(run: Run, trades: list[dict[str, Any]], final_cash: Decimal, request: dict[str, Any], open_position: dict[str, Any] | None) -> dict[str, Any]:
    initial = Decimal(request["initial_cash"])
    wins = [t for t in trades if Decimal(t["net"]) > 0]
    losses = [t for t in trades if Decimal(t["net"]) < 0]
    closed = len(trades)
    win_rate = len(wins) / closed if closed else None
    if wins and losses:
        avg_win = sum(Decimal(t["net"]) for t in wins) / len(wins)
        avg_loss = abs(sum(Decimal(t["net"]) for t in losses) / len(losses))
        payoff = float(avg_win / avg_loss) if avg_loss > 0 else None
    else:
        payoff = None
    total_net = sum((Decimal(t["net"]) for t in trades), Decimal(0))
    equity = initial + total_net
    return {
        "run_id": run.id,
        "market": run.market,
        "initial_cash": str(initial),
        "final_cash": str(final_cash),
        "closed_trades": closed,
        "open_position": bool(open_position),
        "win_rate": win_rate,
        "win_rate_note": None if win_rate is not None else "无闭合交易，不可计算",
        "payoff_ratio": payoff,
        "payoff_ratio_note": None if payoff is not None else "缺少盈利或亏损样本，不可计算",
        "total_net": str(total_net),
        "return_pct": float(total_net / initial) if initial > 0 else None,
        "trades": trades,
        "equity_curve": [{"t": t["exit_at"], "equity": str(initial + Decimal(t["net"]))} for t in trades],
        "strategy": request.get("strategies", []),
        "fill_model": request.get("fill_model"),
        "disclaimer": "样例回测采用次开盘近似模型，不含真实盘口与流动性限制",
    }


# ------------------------------------------------------------
# 任务队列：PostgreSQL 租约 + 心跳 + 代次
# ------------------------------------------------------------


def claim_job(db: Session, worker_id: str, lease_seconds: int = 60) -> Job | None:
    now = utcnow()
    stmt = (
        select(Job)
        .where(Job.status == "QUEUED")
        .order_by(Job.created_at)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    job = db.execute(stmt).scalar_one_or_none()
    if job is None:
        return None
    job.status = "RUNNING"
    job.owner = worker_id
    job.generation += 1
    job.attempts += 1
    job.lease_until = now + timedelta(seconds=lease_seconds)
    job.heartbeat_at = now
    db.flush()
    return job


def requeue_expired_jobs(db: Session) -> int:
    now = utcnow()
    rows = list(db.execute(select(Job).where(Job.status == "RUNNING", Job.lease_until < now)).scalars())
    for job in rows:
        job.status = "QUEUED"
        job.owner = None
    db.flush()
    return len(rows)


def run_pending_jobs(db: Session, *, max_jobs: int = 10, worker_id: str | None = None) -> int:
    worker_id = worker_id or f"worker-{uuid.uuid4().hex[:8]}"
    processed = 0
    while processed < max_jobs:
        job = claim_job(db, worker_id)
        if job is None:
            break
        db.commit()
        try:
            if job.kind == "BACKTEST":
                run = db.get(Run, job.resource_id)
                if run is not None and run.status in ("QUEUED", "RUNNING", "CANCEL_REQUESTED"):
                    if run.cancel_requested or run.status == "CANCEL_REQUESTED":
                        run.status = "CANCELLED"
                        run.finished_at = utcnow()
                        run.version += 1
                        emit_event(db, event_type="run.progress", market=run.market, resource_id=run.id, payload={"status": "CANCELLED"}, version=run.version)
                    else:
                        execute_run(db, run.id, worker_generation=job.generation)
            job.status = "DONE"
            job.lease_until = None
        except Exception as exc:  # noqa: BLE001
            db.rollback()
            job = db.get(Job, job.id)
            if job is not None:
                job.status = "FAILED"
            run = db.get(Run, job.resource_id) if job else None
            if run is not None:
                run.status = "FAILED"
                run.error = str(exc)[:500]
                run.finished_at = utcnow()
        db.commit()
        processed += 1
    return processed
