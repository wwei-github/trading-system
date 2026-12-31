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
    Instrument,
    Job,
    LedgerEntry,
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
from .replay import ReplayConfig, ReplayEngine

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
    from .strategy_versions import ensure_default_versions

    defaults = ensure_default_versions(db, market)
    default_ids = {"A": defaults[0].id, "B": defaults[1].id, "PORTFOLIO": defaults[2].id}
    supplied = payload.get("strategy_versions") or {}
    strategy_versions = {}
    for key in ("A", "B", "PORTFOLIO"):
        ref = supplied.get(key)
        if ref:
            sv = db.get(StrategyVersion, ref)
            if sv is None or sv.market != market or sv.status != "FROZEN":
                raise AppError(422, "INVALID_STRATEGY_VERSION", f"策略版本不存在或未冻结：{key}", {"reference": ref})
            strategy_versions[key] = ref
        else:
            strategy_versions[key] = default_ids[key]
    # B 分支与退出方式来自版本参数（若未显式传入）
    b_version = db.get(StrategyVersion, strategy_versions["B"])
    b_params = b_version.params if b_version else {}
    b_mode = payload.get("b_mode") or b_params.get("mode") or "fixed"
    b_branch = payload.get("b_branch") or b_params.get("branch") or "B0"
    if b_branch not in ("B0", "B1", "B2", "B3") or b_mode not in ("fixed", "trail"):
        raise AppError(422, "INVALID_B_CONFIG", "B 的分支或退出方式不合法")
    # 单次运行只启用一个分支与一种退出；实验配置不参与正式组合裁决
    if "A" in strategies and "B" in strategies and (b_branch != "B0" or b_mode != "fixed"):
        raise AppError(422, "EXPERIMENT_CONFIG_NOT_ALLOWED", "正式组合 A+B 固定使用 B0 与 fixed，分支/退出实验请单独运行 B", {"b_branch": b_branch, "b_mode": b_mode})
    # 成本假设（F35 成本敏感性）：显式覆盖默认成本模型
    cost = dict(DEFAULT_COSTS[market])
    supplied_cost = payload.get("cost_assumptions")
    if supplied_cost:
        if not isinstance(supplied_cost, dict):
            raise AppError(422, "INVALID_COST_ASSUMPTIONS", "成本假设格式非法")
        for key in ("fee_rate", "min_fee", "slippage"):
            if key in supplied_cost and supplied_cost[key] is not None:
                try:
                    value = Decimal(str(supplied_cost[key]))
                except Exception:
                    raise AppError(422, "INVALID_COST_ASSUMPTIONS", f"成本假设 {key} 非法")
                if value < 0:
                    raise AppError(422, "INVALID_COST_ASSUMPTIONS", f"成本假设 {key} 不能为负数")
                if key == "fee_rate" and value >= 1:
                    raise AppError(422, "INVALID_COST_ASSUMPTIONS", "费率必须小于 1")
                cost[key] = str(value)
    cost_assumptions = {"fee_rate": cost["fee_rate"], "min_fee": cost["min_fee"], "slippage": cost["slippage"], "currency": cost.get("currency", "CNY")}
    cost_model_id = payload.get("cost_model_id") or f"{market}_default_cost"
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
        "cost_model_id": cost_model_id,
        "cost_assumptions": cost_assumptions,
        "cost_scenario": payload.get("cost_scenario"),
        "window_name": payload.get("window_name"),
        "risk_profile_id": payload.get("risk_profile_id") or "demo_risk_v1",
        "fill_model": fill_model,
        "seed": int(payload.get("seed", 42)),
        "strategy_versions": strategy_versions,
        "portfolio_version": payload.get("portfolio_version") or strategy_versions["PORTFOLIO"],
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
            "cost_assumptions": normalized.get("cost_assumptions"),
            "cost_scenario": normalized.get("cost_scenario"),
            "window_name": normalized.get("window_name"),
            "start_at": normalized.get("start_at"),
            "end_exclusive": normalized.get("end_exclusive"),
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
    fast_tf = request["timeframes"].get("fast", slow_tf)
    strategies = request["strategies"]
    instrument_id = request["instrument_id"]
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
    fast_bars: list[Bar] = []
    if fast_tf and fast_tf != slow_tf:
        fast_bars = load_bars(db, dataset_id=request["dataset_id"], instrument_id=instrument_id, timeframe=fast_tf)
    inst = db.get(Instrument, instrument_id)
    cost = request.get("cost_assumptions") or DEFAULT_COSTS[market]
    strategy_mode = _strategy_mode(strategies, request)
    cfg = ReplayConfig(
        market=market,
        strategy_mode=strategy_mode,
        initial_cash=Decimal(request["initial_cash"]),
        fee_rate=Decimal(cost["fee_rate"]),
        min_fee=Decimal(cost["min_fee"]),
        slippage_ticks=int(Decimal(cost["slippage"]) * 100),
        lot_size=Decimal("100") if market == "cn" else Decimal("0.0001"),
        b_branch=request.get("b_branch", "B0"),
        b_mode=request.get("b_mode", "fixed"),
        efficiency_filter="B_FILTERED" in strategies,
        allow_short=False,
        start_at=run.start_at,
        end_at=run.end_at,
        seed=request.get("seed", 42),
        intraday=slow_tf not in ("1d",),
        instrument_rules=(inst.rules if inst else {}),
    )
    engine = ReplayEngine(cfg, bars, fast_bars, inst)
    result = engine.run()

    # 持久化决策与计划：ID 按运行重新生成，保证跨运行唯一
    dec_id_map: dict[str, str] = {}
    for dec in result.decisions:
        close_at = _parse_dt(dec["close_at"])
        new_dec_id = new_id("dec")
        dec_id_map[dec["id"]] = new_dec_id
        row = Decision(
            id=new_dec_id,
            market=market,
            run_id=run.id,
            environment="BACKTEST",
            instrument_id=instrument_id,
            close_at=close_at,
            dataset_id=request["dataset_id"],
            raw_signals=dec["raw_signals"],
            regime=dec["regime"],
            selected_strategy=dec["selected_strategy"],
            stage=dec["stage"],
            reason_code=dec["reason_code"],
            plan_id=dec["plan_id"],
            evidence=dec["evidence"],
            version=1,
        )
        db.add(row)
    for plan in result.plans:
        new_plan_id = new_id("plan")
        new_decision_id = dec_id_map.get(plan["decision_id"], plan["decision_id"])
        for row in db.new:
            if isinstance(row, Decision) and row.id == new_decision_id:
                row.plan_id = new_plan_id
        db.add(
            TradePlan(
                id=new_plan_id,
                market=market,
                run_id=run.id,
                decision_id=new_decision_id,
                instrument_id=instrument_id,
                strategy=plan["strategy"],
                direction="LONG",
                quantity=Decimal(plan["quantity"]),
                entry_price=Decimal(plan["entry_price"]),
                stop_price=Decimal(plan["stop_price"]),
                target_price=Decimal(plan["target_price"]) if plan.get("target_price") is not None else None,
                status=plan["status"],
                detail={k: v for k, v in plan.items() if k not in ("id", "decision_id", "status")},
            )
        )
    db.flush()

    # 账本
    for entry in result.ledger:
        db.add(
            LedgerEntry(
                market=market,
                run_id=run.id,
                seq=entry["seq"],
                entry_type=entry["entry_type"],
                instrument_id=entry["instrument_id"],
                currency=entry["currency"],
                quantity=Decimal(entry["quantity"]),
                amount=Decimal(entry["amount"]),
                balance_after=Decimal(entry["balance_after"]),
                detail=entry["detail"],
            )
        )
    # 时间线
    for ev in result.timeline:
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

    for trade in result.trades:
        if trade.get("decision_id") in dec_id_map:
            trade["decision_id"] = dec_id_map[trade["decision_id"]]
    bars_in_window = sum(
        1
        for b in bars
        if (run.start_at is None or b.close_at >= run.start_at) and (run.end_at is None or b.close_at < run.end_at)
    )
    report = build_report(run, result, request, bars_in_window=bars_in_window)
    run.result = report
    run.status = "SUCCEEDED"
    run.progress = Decimal(1)
    run.finished_at = utcnow()
    run.version += 1
    emit_event(db, event_type="run.progress", market=market, resource_id=run.id, payload={"status": "SUCCEEDED", "progress": 1.0}, version=run.version)
    db.commit()
    return run


def _strategy_mode(strategies: list[str], request: dict[str, Any]) -> str:
    if "B_FILTERED" in strategies:
        return "B_FILTERED"
    if "A" in strategies and "B" in strategies:
        return "AB"
    if "B" in strategies:
        return "B"
    return "A"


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


def build_report(run: Run, result: Any, request: dict[str, Any], *, bars_in_window: int | None = None) -> dict[str, Any]:
    trades = result.trades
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
    # 最大回撤（基于净值曲线）
    peak = None
    max_dd = 0.0
    for point in result.equity_curve:
        eq = float(point["equity"])
        peak = eq if peak is None else max(peak, eq)
        if peak and peak > 0:
            max_dd = max(max_dd, 1 - eq / peak)
    # 原因统计
    reason_counts: dict[str, int] = {}
    for d in result.decisions:
        reason_counts[d["reason_code"]] = reason_counts.get(d["reason_code"], 0) + 1
    return {
        "run_id": run.id,
        "market": run.market,
        "initial_cash": str(initial),
        "final_cash": str(result.final_cash),
        "final_equity": str(result.final_equity),
        "closed_trades": closed,
        "open_position": result.open_position is not None,
        "open_position_detail": result.open_position,
        "win_rate": win_rate,
        "win_rate_note": None if win_rate is not None else "无闭合交易，不可计算",
        "payoff_ratio": payoff,
        "payoff_ratio_note": None if payoff is not None else "缺少盈利或亏损样本，不可计算",
        "total_net": str(total_net),
        "return_pct": float(total_net / initial) if initial > 0 else None,
        "max_drawdown": max_dd,
        "trades": trades,
        "equity_curve": result.equity_curve,
        "reason_counts": reason_counts,
        "blocked_exits": result.blocked_exits,
        "strategy": request.get("strategies", []),
        "fill_model": request.get("fill_model"),
        "cost_assumptions": request.get("cost_assumptions") or DEFAULT_COSTS.get(run.market),
        "cost_model_id": request.get("cost_model_id"),
        "cost_scenario": request.get("cost_scenario"),
        "window_name": request.get("window_name"),
        "window": {"start_at": request.get("start_at"), "end_exclusive": request.get("end_exclusive")},
        "sample_bars": bars_in_window if bars_in_window is not None else request.get("bar_count"),
        "b_branch": request.get("b_branch"),
        "b_mode": request.get("b_mode"),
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
