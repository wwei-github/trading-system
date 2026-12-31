"""对照实验与比较报告（F20/F21/F35）。"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..errors import AppError
from ..events import emit_event
from ..models import BacktestGroup, Run, new_id
from . import backtest as backtest_service


def create_group(db: Session, *, market: str, payload: dict[str, Any], user_id: str | None) -> BacktestGroup:
    """同事务创建对照组及独立实验，锁定共同条件。"""
    base = dict(payload)
    dataset_id = base.get("dataset_id")
    if not dataset_id:
        raise AppError(422, "VALIDATION_ERROR", "缺少 dataset_id")
    from ..models import DatasetManifest

    ds = db.get(DatasetManifest, dataset_id)
    if ds is None or ds.market != market:
        raise AppError(422, "MARKET_MISMATCH", "数据集不属于当前市场")
    variants = base.get("variants") or [
        {"name": "A", "strategies": ["A"]},
        {"name": "B", "strategies": ["B"]},
        {"name": "B_FILTERED", "strategies": ["B"], "efficiency_filter": True},
        {"name": "A+B", "strategies": ["A", "B"]},
    ]
    shared_keys = ["dataset_id", "instrument_id", "timeframes", "start_at", "end_exclusive", "initial_cash", "cost_model_id", "risk_profile_id", "fill_model", "seed", "universe_id"]
    shared = {k: base.get(k) for k in shared_keys if base.get(k) is not None}
    # 验证所有变体参数有效（任一失败则不创建）
    normalized_variants: list[dict[str, Any]] = []
    for variant in variants:
        run_payload = {**shared, **{k: v for k, v in variant.items() if k not in ("name", "efficiency_filter")}}
        run_payload["strategies"] = variant.get("strategies", ["A"])
        if not run_payload.get("timeframes"):
            run_payload["timeframes"] = {"slow": ds.timeframe, "fast": "60m" if market == "cn" else "1h"}
        normalized = backtest_service.validate_request(db, market, run_payload)
        normalized_variants.append({"name": variant.get("name", "+".join(run_payload["strategies"])), "payload": normalized})
    group = BacktestGroup(
        id=new_id("grp"),
        market=market,
        name=base.get("name") or f"对照实验 {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M')}",
        status="CREATED",
        request={"variants": variants},
        shared=shared,
        run_ids=[],
        owner_id=user_id,
    )
    db.add(group)
    db.flush()
    run_ids: list[str] = []
    for item in normalized_variants:
        run = backtest_service.create_run(db, market=market, payload=item["payload"], user_id=user_id)
        run.group_id = group.id
        run.manifest = {**run.manifest, "group_variant": item["name"], "group_id": group.id}
        run_ids.append(run.id)
        emit_event(db, event_type="run.progress", market=market, resource_id=run.id, payload={"status": "QUEUED", "group_id": group.id}, version=run.version)
    group.run_ids = run_ids
    group.status = "RUNNING"
    db.flush()
    return group


def group_out(db: Session, group: BacktestGroup) -> dict[str, Any]:
    runs = [db.get(Run, rid) for rid in group.run_ids]
    runs = [r for r in runs if r is not None]
    items = []
    for r in runs:
        items.append(
            {
                "run_id": r.id,
                "variant": (r.manifest or {}).get("group_variant"),
                "status": r.status,
                "progress": float(r.progress or 0),
                "strategies": (r.request or {}).get("strategies"),
                "error": r.error,
                "result": r.result if r.status == "SUCCEEDED" else None,
            }
        )
    all_done = all(r.status in ("SUCCEEDED", "FAILED", "CANCELLED") for r in runs) and bool(runs)
    failed = [r.id for r in runs if r.status in ("FAILED", "CANCELLED")]
    status = "COMPLETED" if all_done and not failed else ("PARTIAL" if all_done and failed else "RUNNING")
    return {
        "id": group.id,
        "market": group.market,
        "name": group.name,
        "status": status,
        "shared": group.shared,
        "run_ids": group.run_ids,
        "runs": items,
        "comparison_ready": status == "COMPLETED",
        "missing": failed,
    }


def comparison(db: Session, group: BacktestGroup) -> dict[str, Any]:
    out = group_out(db, group)
    if out["status"] != "COMPLETED":
        return {
            **out,
            "ranking": None,
            "notice": "存在未完成或失败的子实验，禁止生成完整排名" if out["status"] == "PARTIAL" else "子实验尚未全部完成",
            "rows": [],
        }
    rows = []
    for item in out["runs"]:
        r = item["result"] or {}
        rows.append(
            {
                "variant": item["variant"],
                "run_id": item["run_id"],
                "strategies": item["strategies"],
                "closed_trades": r.get("closed_trades"),
                "win_rate": r.get("win_rate"),
                "payoff_ratio": r.get("payoff_ratio"),
                "total_net": r.get("total_net"),
                "return_pct": r.get("return_pct"),
            }
        )
    return {**out, "rows": rows, "ranking": None, "notice": "仅展示同市场、同评价区间的可比结果，不预设优胜策略"}
