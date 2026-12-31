"""回测、任务、决策接口（F09–F13）。"""
from __future__ import annotations

from datetime import datetime, timezone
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
from ...models import BacktestEvent, Decision, Run, TradePlan
from ...services import backtest as backtest_service
from ...strategies import a as strategy_a

router = APIRouter(prefix="/api/v1/markets/{market}", tags=["backtests"])


class BacktestRequest(BaseModel):
    dataset_id: str
    instrument_id: str | None = None
    universe_id: str | None = None
    strategies: list[str] = Field(default_factory=lambda: ["A"])
    timeframes: dict[str, str] = Field(default_factory=lambda: {"slow": "1d", "fast": "60m"})
    start_at: str | None = None
    end_exclusive: str | None = None
    initial_cash: dict[str, str] | str = Field(default_factory=lambda: {"currency": "CNY", "amount": "100000.00"})
    cost_model_id: str | None = None
    risk_profile_id: str | None = None
    fill_model: str = "NEXT_OPEN"
    seed: int = 42
    strategy_versions: dict[str, str] | None = None
    portfolio_version: str | None = None
    b_branch: str = "B0"
    b_mode: str = "fixed"
    cost_assumptions: dict[str, Any] | None = None
    cost_scenario: str | None = None
    window_name: str | None = None


class RunOut(BaseModel):
    run_id: str
    market: str
    status: str
    version: int
    request_id: str
    progress: float = 0.0
    dataset_id: str | None = None
    instrument_id: str | None = None
    strategies: list[str] = Field(default_factory=list)
    fill_model: str | None = None
    error: str | None = None
    created_at: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    parent_run_id: str | None = None
    group_id: str | None = None
    result: dict[str, Any] | None = None


def run_out(run: Run, request_id: str = "") -> RunOut:
    return RunOut(
        run_id=run.id,
        market=run.market,
        status=run.status,
        version=run.version,
        request_id=request_id,
        progress=float(run.progress or 0),
        dataset_id=run.dataset_id,
        instrument_id=(run.request or {}).get("instrument_id"),
        strategies=(run.request or {}).get("strategies", []),
        fill_model=run.fill_model,
        error=run.error,
        created_at=run.created_at.isoformat() if run.created_at else None,
        started_at=run.started_at.isoformat() if run.started_at else None,
        finished_at=run.finished_at.isoformat() if run.finished_at else None,
        parent_run_id=run.parent_run_id,
        group_id=run.group_id,
        result=run.result,
    )


def _get_run(db: Session, market: str, run_id: str) -> Run:
    run = db.get(Run, run_id)
    if run is None or run.market != market:
        raise AppError(404, "NOT_FOUND", "回测不存在", {"run_id": run_id})
    return run


@router.get("/model-catalog")
def get_model_catalog(
    market: str,
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
) -> dict[str, Any]:
    return backtest_service.model_catalog(market)


@router.post("/backtests/validate")
def validate_backtest(
    market: str,
    payload: BacktestRequest,
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    normalized = backtest_service.validate_request(db, market, payload.model_dump())
    return {"valid": True, "normalized": normalized, "warnings": normalized.get("warnings", [])}


@router.post("/backtests", status_code=202)
def create_backtest(
    market: str,
    payload: BacktestRequest,
    request: Request,
    auth: AuthContext = Depends(require_csrf),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> Any:
    from ...security import has_permission

    if not has_permission(auth.user.role, "run_backtest"):
        raise AppError(403, "FORBIDDEN", "没有运行回测的权限")
    body = payload.model_dump()
    existing, scope = check_idempotency(db, request=request, auth=auth, market=market, resource="backtests", operation="create", payload=body)
    if existing is not None:
        return replay_response(existing)
    run = backtest_service.create_run(db, market=market, payload=body, user_id=auth.user.id)
    audit(db, actor_id=auth.user.id, actor_name=auth.user.username, action="backtest.created", resource_type="run", resource_id=run.id, market=market, request_id=getattr(request.state, "request_id", ""), after={"dataset_id": run.dataset_id, "strategies": run.request.get("strategies")})
    out = run_out(run, getattr(request.state, "request_id", ""))
    save_idempotency(db, scope=scope, key=request.headers.get("Idempotency-Key"), payload=body, status_code=202, body=out.model_dump())
    db.commit()
    return out


@router.get("/backtests")
def list_backtests(
    market: str,
    status: str | None = None,
    group_id: str | None = None,
    limit: int = Query(50, le=200),
    cursor: str | None = None,
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    stmt = select(Run).where(Run.market == market)
    if status:
        stmt = stmt.where(Run.status == status)
    if group_id:
        stmt = stmt.where(Run.group_id == group_id)
    stmt = stmt.order_by(Run.created_at.desc(), Run.id.desc()).limit(limit)
    rows = list(db.execute(stmt).scalars())
    items = []
    for r in rows:
        d = run_out(r).model_dump(exclude={"result"})
        items.append(d)
    return {"items": items, "next_cursor": None, "as_of": datetime.now(timezone.utc).isoformat()}


@router.get("/backtests/{run_id}")
def get_backtest(
    market: str,
    run_id: str,
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> RunOut:
    run = _get_run(db, market, run_id)
    return run_out(run)


@router.post("/backtests/{run_id}/cancel")
def cancel_backtest(
    market: str,
    run_id: str,
    request: Request,
    auth: AuthContext = Depends(require_csrf),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> RunOut:
    from ...security import has_permission

    if not has_permission(auth.user.role, "run_backtest"):
        raise AppError(403, "FORBIDDEN", "没有取消回测的权限")
    run = _get_run(db, market, run_id)
    if run.status in ("SUCCEEDED", "FAILED", "CANCELLED"):
        return run_out(run)
    run.cancel_requested = True
    run.status = "CANCEL_REQUESTED"
    run.version += 1
    emit_event(db, event_type="run.progress", market=market, resource_id=run.id, payload={"status": run.status}, version=run.version)
    audit(db, actor_id=auth.user.id, actor_name=auth.user.username, action="backtest.cancel_requested", resource_type="run", resource_id=run.id, market=market, request_id=getattr(request.state, "request_id", ""))
    db.flush()
    return run_out(run)


@router.post("/backtests/{run_id}/rerun", status_code=202)
def rerun_backtest(
    market: str,
    run_id: str,
    request: Request,
    auth: AuthContext = Depends(require_csrf),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> RunOut:
    from ...security import has_permission

    if not has_permission(auth.user.role, "run_backtest"):
        raise AppError(403, "FORBIDDEN", "没有重跑回测的权限")
    old = _get_run(db, market, run_id)
    run = backtest_service.create_run(db, market=market, payload=old.request, user_id=auth.user.id)
    run.parent_run_id = old.id
    audit(db, actor_id=auth.user.id, actor_name=auth.user.username, action="backtest.rerun", resource_type="run", resource_id=run.id, market=market, request_id=getattr(request.state, "request_id", ""), before={"run_id": old.id})
    db.flush()
    return run_out(run)


@router.get("/backtests/{run_id}/timeline")
def backtest_timeline(
    market: str,
    run_id: str,
    limit: int = Query(500, le=2000),
    cursor: str | None = None,
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    run = _get_run(db, market, run_id)
    stmt = select(BacktestEvent).where(BacktestEvent.run_id == run.id)
    if cursor:
        try:
            stmt = stmt.where(BacktestEvent.seq > int(cursor))
        except ValueError:
            raise AppError(422, "INVALID_CURSOR", "游标不合法")
    rows = list(db.execute(stmt.order_by(BacktestEvent.seq).limit(limit)).scalars())
    return {
        "run_id": run.id,
        "items": [
            {
                "seq": e.seq,
                "kind": e.kind,
                "instrument_id": e.instrument_id,
                "occurred_at": e.occurred_at.isoformat() if e.occurred_at else None,
                "payload": e.payload,
            }
            for e in rows
        ],
        "next_cursor": str(rows[-1].seq) if len(rows) == limit else None,
        "fill_model": run.fill_model,
        "disclaimer": "次开盘近似模型，未计入盘口与流动性限制",
    }


@router.get("/backtests/{run_id}/report")
def backtest_report(
    market: str,
    run_id: str,
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    run = _get_run(db, market, run_id)
    if run.result is None:
        raise AppError(409, "REPORT_NOT_READY", "回测尚未完成", {"status": run.status})
    return run.result


@router.get("/backtests/{run_id}/trades")
def backtest_trades(
    market: str,
    run_id: str,
    cursor: str | None = None,
    limit: int = Query(100, le=500),
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    run = _get_run(db, market, run_id)
    trades = (run.result or {}).get("trades", [])
    start = int(cursor) if cursor and cursor.isdigit() else 0
    page = trades[start : start + limit]
    return {"items": page, "next_cursor": str(start + limit) if start + limit < len(trades) else None}


@router.get("/decisions")
def list_decisions(
    market: str,
    run_id: str | None = None,
    instrument_id: str | None = None,
    strategy: str | None = None,
    reason_code: str | None = None,
    direction: str | None = None,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    limit: int = Query(100, le=500),
    cursor: str | None = None,
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    stmt = select(Decision).where(Decision.market == market)
    if run_id:
        stmt = stmt.where(Decision.run_id == run_id)
    if instrument_id:
        stmt = stmt.where(Decision.instrument_id == instrument_id)
    if strategy:
        stmt = stmt.where(Decision.selected_strategy == strategy)
    if reason_code:
        stmt = stmt.where(Decision.reason_code == reason_code)
    if start_at:
        stmt = stmt.where(Decision.close_at >= start_at)
    if end_at:
        stmt = stmt.where(Decision.close_at <= end_at)
    if cursor and cursor.isdigit():
        stmt = stmt.where(Decision.id > cursor)
    stmt = stmt.order_by(Decision.close_at.desc(), Decision.id.desc()).limit(limit + 1)
    rows = list(db.execute(stmt).scalars())
    if direction:
        rows = [r for r in rows if any(s.get("direction") == direction for s in (r.raw_signals or []))]
    has_more = len(rows) > limit
    rows = rows[:limit]
    return {
        "items": [_decision_summary(d) for d in rows],
        "next_cursor": rows[-1].id if has_more and rows else None,
        "as_of": datetime.now(timezone.utc).isoformat(),
    }


def _decision_summary(d: Decision) -> dict[str, Any]:
    return {
        "id": d.id,
        "market": d.market,
        "run_id": d.run_id,
        "instrument_id": d.instrument_id,
        "close_at": d.close_at.isoformat(),
        "dataset_id": d.dataset_id,
        "raw_signals": d.raw_signals,
        "regime": d.regime,
        "selected_strategy": d.selected_strategy,
        "stage": d.stage,
        "reason_code": d.reason_code,
        "plan_id": d.plan_id,
        "order_ids": d.order_ids,
        "version": d.version,
    }


@router.get("/decisions/{decision_id}")
def get_decision(
    market: str,
    decision_id: str,
    run_id: str | None = None,
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    dec = db.get(Decision, decision_id)
    if dec is None or dec.market != market:
        raise AppError(404, "NOT_FOUND", "决策不存在")
    if run_id and dec.run_id != run_id:
        raise AppError(404, "NOT_FOUND", "决策不属于该回测")
    out = _decision_summary(dec)
    out["evidence"] = dec.evidence
    plan = db.get(TradePlan, dec.plan_id) if dec.plan_id else None
    out["plan"] = (
        {
            "id": plan.id,
            "strategy": plan.strategy,
            "direction": plan.direction,
            "quantity": str(plan.quantity),
            "entry_price": str(plan.entry_price) if plan.entry_price is not None else None,
            "stop_price": str(plan.stop_price) if plan.stop_price is not None else None,
            "target_price": str(plan.target_price) if plan.target_price is not None else None,
            "status": plan.status,
            "detail": plan.detail,
        }
        if plan is not None
        else None
    )
    out["orders"] = []
    return out


@router.get("/strategies/{strategy}")
def get_strategy_descriptor(
    market: str,
    strategy: str,
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
) -> dict[str, Any]:
    if strategy == "A":
        return {
            "strategy": "A",
            "name": "系统 A · 波动率压缩后突破",
            "version": "A1.0",
            "params": {
                "compression_lookback": 120,
                "compression_rank": 24,
                "breakout_lookback": 55,
                "atr_period": 14,
                "atr_multiple": 2,
                "exit_lookback": 20,
                "warmup": 140,
                "compressed": True,
            },
            "timeframes": {"slow": "1d" if market == "cn" else "4h"},
            "description": "带宽位于最近 120 个带宽最低 20% 时，收盘严格突破此前 55 根最高价做多；2 ATR 固定止损，收盘跌破此前 20 根最低价次根退出。",
        }
    if strategy == "B":
        return {
            "strategy": "B",
            "name": "系统 B · 趋势回调后恢复",
            "version": "B1.0",
            "params": {
                "sma_fast": 50,
                "sma_slow": 200,
                "slope_lookback": 10,
                "sma20": 20,
                "branches": ["B0", "B1", "B2", "B3"],
                "modes": ["fixed", "trail"],
                "default_branch": "B0",
                "default_mode": "fixed",
                "efficiency_enter": 0.35,
                "efficiency_hold": 0.20,
                "warmup": 200,
            },
            "timeframes": {"slow": "1d" if market == "cn" else "4h", "fast": "60m" if market == "cn" else "1h"},
            "description": "慢周期 SMA50/200 与斜率定向；快周期 B0 均线回调后 1–5 根内收回确认，防守点外一跳止损，前高/前低限价止盈。",
        }
    raise AppError(404, "NOT_FOUND", "策略不存在", {"strategy": strategy})


@router.get("/backtests/{run_id}/ledger")
def backtest_ledger(
    market: str,
    run_id: str,
    limit: int = Query(500, le=2000),
    cursor: str | None = None,
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from ...models import LedgerEntry

    run = _get_run(db, market, run_id)
    stmt = select(LedgerEntry).where(LedgerEntry.market == market, LedgerEntry.run_id == run.id)
    if cursor and cursor.isdigit():
        stmt = stmt.where(LedgerEntry.seq > int(cursor))
    rows = list(db.execute(stmt.order_by(LedgerEntry.seq).limit(limit)).scalars())
    return {
        "run_id": run.id,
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
            }
            for e in rows
        ],
        "next_cursor": str(rows[-1].seq) if len(rows) == limit else None,
    }
