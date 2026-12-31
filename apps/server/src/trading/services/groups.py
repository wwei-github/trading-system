"""对照实验与比较报告（F20/F21/F35）：窗口切段、成本情景、清单与不可比标注。"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..errors import AppError
from ..events import emit_event
from ..models import BacktestGroup, DatasetManifest, Run, StrategyVersion, new_id
from . import backtest as backtest_service

DEFAULT_VARIANTS = [
    {"name": "A", "strategies": ["A"]},
    {"name": "B", "strategies": ["B"]},
    {"name": "B_FILTERED", "strategies": ["B"], "efficiency_filter": True},
    {"name": "A+B", "strategies": ["A", "B"]},
]


def _parse(value: Any):
    if not value:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    text = str(value)
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _fingerprint(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


def _normalize_windows(windows: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    spans: list[tuple[datetime, datetime]] = []
    for i, w in enumerate(windows or []):
        name = str(w.get("name") or f"w{i}")
        start = _parse(w.get("start_at"))
        end = _parse(w.get("end_exclusive") or w.get("end_at"))
        if start is None or end is None or end <= start:
            raise AppError(422, "INVALID_WINDOW", "时间窗口不合法", {"window": name})
        role = w.get("role") or "research"
        if role not in ("research", "validation", "oos"):
            raise AppError(422, "INVALID_WINDOW_ROLE", "窗口角色只能是 research / validation / oos", {"window": name, "role": role})
        out.append(
            {
                "name": name,
                "role": role,
                "start_at": start.isoformat(),
                "end_exclusive": end.isoformat(),
                "trades_scope": "独立评价，不计入其他窗口",
            }
        )
        spans.append((start, end))
    spans_sorted = sorted(spans)
    for (s1, e1), (s2, e2) in zip(spans_sorted, spans_sorted[1:]):
        if s2 < e1:
            raise AppError(422, "WINDOW_OVERLAP", "研究期、验证期与样本外窗口不能重叠")
    return out


def _normalize_cost_scenarios(scenarios: list[dict[str, Any]] | None, market: str) -> list[dict[str, Any]]:
    defaults = backtest_service.DEFAULT_COSTS[market]
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for i, cs in enumerate(scenarios or []):
        name = str(cs.get("name") or f"cost_{i}")
        if name in seen:
            raise AppError(422, "DUPLICATE_COST_SCENARIO", "成本情景名称不能重复", {"name": name})
        seen.add(name)
        assumptions: dict[str, str] = {}
        for key in ("fee_rate", "min_fee", "slippage"):
            value = cs.get(key)
            if value is None:
                value = defaults[key]
            try:
                dec = backtest_service.Decimal(str(value))
            except Exception:
                raise AppError(422, "INVALID_COST_ASSUMPTIONS", f"成本情景 {name} 的 {key} 非法")
            if dec < 0:
                raise AppError(422, "INVALID_COST_ASSUMPTIONS", f"成本情景 {name} 的 {key} 不能为负数")
            if key == "fee_rate" and dec >= 1:
                raise AppError(422, "INVALID_COST_ASSUMPTIONS", f"成本情景 {name} 的费率必须小于 1")
            assumptions[key] = str(dec)
        out.append({"name": name, "label": str(cs.get("label") or name), "assumptions": assumptions})
    return out


def create_group(db: Session, *, market: str, payload: dict[str, Any], user_id: str | None) -> BacktestGroup:
    """同事务创建对照组及独立实验，锁定共同条件、窗口与成本情景。"""
    base = dict(payload)
    dataset_id = base.get("dataset_id")
    if not dataset_id:
        raise AppError(422, "VALIDATION_ERROR", "缺少 dataset_id")
    ds = db.get(DatasetManifest, dataset_id)
    if ds is None or ds.market != market:
        raise AppError(422, "MARKET_MISMATCH", "数据集不属于当前市场")
    windows = _normalize_windows(base.get("windows"))
    cost_scenarios = _normalize_cost_scenarios(base.get("cost_scenarios"), market)
    # 窗口与成本情景组合展开；无窗口无成本时保持默认四组
    base_variants = base.get("variants")
    if base_variants is None and not windows and not cost_scenarios:
        base_variants = DEFAULT_VARIANTS
    if base_variants is None:
        base_variants = [{"name": "A", "strategies": ["A"]}, {"name": "B", "strategies": ["B"]}, {"name": "A+B", "strategies": ["A", "B"]}]
    expanded: list[dict[str, Any]] = []
    for variant in base_variants:
        for w in (windows or [None]):
            for cs in (cost_scenarios or [None]):
                item = dict(variant)
                name = variant.get("name") or "+".join(variant.get("strategies", ["A"]))
                if w:
                    item["start_at"] = w["start_at"]
                    item["end_exclusive"] = w["end_exclusive"]
                    item["window_name"] = w["name"]
                    name = f"{w['name']}·{name}"
                if cs:
                    item["cost_assumptions"] = dict(cs["assumptions"])
                    item["cost_scenario"] = cs["name"]
                    name = f"{name}·{cs['name']}"
                item["name"] = name
                expanded.append(item)
    shared_keys = [
        "dataset_id", "instrument_id", "timeframes", "start_at", "end_exclusive", "initial_cash",
        "cost_model_id", "risk_profile_id", "fill_model", "seed", "universe_id", "strategy_versions", "portfolio_version",
    ]
    shared = {k: base.get(k) for k in shared_keys if base.get(k) is not None}
    # 验证所有变体参数有效（任一失败则不创建）
    normalized_variants: list[dict[str, Any]] = []
    for variant in expanded:
        run_payload = {**shared, **{k: v for k, v in variant.items() if k not in ("name", "efficiency_filter")}}
        run_payload["strategies"] = variant.get("strategies", ["A"])
        if not run_payload.get("timeframes"):
            run_payload["timeframes"] = {"slow": ds.timeframe, "fast": "60m" if market == "cn" else "1h"}
        normalized = backtest_service.validate_request(db, market, run_payload)
        normalized_variants.append(
            {
                "name": variant.get("name", "+".join(run_payload["strategies"])),
                "window": variant.get("window_name"),
                "cost_scenario": variant.get("cost_scenario"),
                "payload": normalized,
            }
        )
    # 记录冻结版本与成本假设，保证可复现
    version_checksums: dict[str, str] = {}
    for item in normalized_variants:
        for key, ref in (item["payload"].get("strategy_versions") or {}).items():
            sv = db.get(StrategyVersion, ref)
            if sv is not None:
                version_checksums[key] = sv.checksum
    request_fingerprint = _fingerprint(
        {
            "market": market,
            "shared": shared,
            "windows": windows,
            "cost_scenarios": cost_scenarios,
            "variants": [
                {
                    "name": v["name"],
                    "strategies": v["payload"]["strategies"],
                    "start_at": v["payload"]["start_at"],
                    "end_exclusive": v["payload"]["end_exclusive"],
                    "cost_assumptions": v["payload"].get("cost_assumptions"),
                    "strategy_versions": v["payload"].get("strategy_versions"),
                    "seed": v["payload"].get("seed"),
                }
                for v in normalized_variants
            ],
            "dataset_checksum": ds.checksum,
            "version_checksums": version_checksums,
        }
    )
    group = BacktestGroup(
        id=new_id("grp"),
        market=market,
        name=base.get("name") or f"对照实验 {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M')}",
        status="CREATED",
        request={"variants": expanded, "windows": windows, "cost_scenarios": cost_scenarios},
        shared=shared,
        run_ids=[],
        owner_id=user_id,
        windows=windows,
        cost_scenarios=cost_scenarios,
        manifest={
            "dataset_id": ds.id,
            "dataset_checksum": ds.checksum,
            "market": market,
            "seed": shared.get("seed", 42),
            "code_version": "0.1.0",
            "version_checksums": version_checksums,
            "request_fingerprint": request_fingerprint,
            "frozen_versions": True,
        },
    )
    db.add(group)
    db.flush()
    run_ids: list[str] = []
    manifest_runs: list[dict[str, Any]] = []
    for item in normalized_variants:
        run = backtest_service.create_run(db, market=market, payload=item["payload"], user_id=user_id)
        run.group_id = group.id
        run.manifest = {
            **run.manifest,
            "group_variant": item["name"],
            "group_id": group.id,
            "window_name": item["window"],
            "cost_scenario": item["cost_scenario"],
            "cost_assumptions": item["payload"].get("cost_assumptions"),
        }
        run_ids.append(run.id)
        manifest_runs.append(
            {
                "run_id": run.id,
                "variant": item["name"],
                "window": item["window"],
                "cost_scenario": item["cost_scenario"],
                "cost_assumptions": item["payload"].get("cost_assumptions"),
                "start_at": item["payload"]["start_at"],
                "end_exclusive": item["payload"]["end_exclusive"],
                "strategy_versions": item["payload"].get("strategy_versions"),
                "seed": item["payload"].get("seed"),
            }
        )
        emit_event(db, event_type="run.progress", market=market, resource_id=run.id, payload={"status": "QUEUED", "group_id": group.id}, version=run.version)
    group.run_ids = run_ids
    group.manifest = {**group.manifest, "runs": manifest_runs}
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
                "window": (r.manifest or {}).get("window_name"),
                "cost_scenario": (r.manifest or {}).get("cost_scenario"),
                "cost_assumptions": (r.manifest or {}).get("cost_assumptions"),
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
        "windows": group.windows or [],
        "cost_scenarios": group.cost_scenarios or [],
        "manifest": group.manifest or {},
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
            "comparison_groups": [],
            "unprofitable": [],
            "non_comparable": [],
            "reproducible": out["manifest"].get("request_fingerprint"),
        }
    rows: list[dict[str, Any]] = []
    for item in out["runs"]:
        r = item["result"] or {}
        total_net = r.get("total_net")
        closed = r.get("closed_trades")
        net_dec = None
        try:
            net_dec = backtest_service.Decimal(str(total_net)) if total_net is not None else None
        except Exception:
            net_dec = None
        profitable = None if net_dec is None or closed == 0 else net_dec > 0
        rows.append(
            {
                "variant": item["variant"],
                "run_id": item["run_id"],
                "strategies": item["strategies"],
                "window": item["window"],
                "cost_scenario": item["cost_scenario"],
                "cost_assumptions": item["cost_assumptions"] or r.get("cost_assumptions"),
                "sample_bars": r.get("sample_bars"),
                "closed_trades": closed,
                "win_rate": r.get("win_rate"),
                "payoff_ratio": r.get("payoff_ratio"),
                "total_net": total_net,
                "return_pct": r.get("return_pct"),
                "max_drawdown": r.get("max_drawdown"),
                "profitable": profitable,
                "window_range": r.get("window"),
            }
        )
    # 可比组：仅同窗口且同成本情景的子实验可直接比较
    groups: dict[str, list[str]] = {}
    for row in rows:
        key = f"{row['window'] or 'full'}|{row['cost_scenario'] or 'default'}"
        groups.setdefault(key, []).append(row["variant"])
    for row in rows:
        key = f"{row['window'] or 'full'}|{row['cost_scenario'] or 'default'}"
        row["comparable_with"] = [v for v in groups[key] if v != row["variant"]]
    non_comparable: list[dict[str, Any]] = []
    if len(groups) > 1:
        for key, variants in groups.items():
            others = [v for k, vs in groups.items() if k != key for v in vs]
            for v in variants:
                non_comparable.append({"variant": v, "group": key, "not_comparable_with": others, "reason": "不同时间窗口或成本情景不可直接比较"})
    # 样本外不计入研究期：按窗口列出交易与样本
    window_summary = []
    for w in out["windows"]:
        w_rows = [r for r in rows if r["window"] == w["name"]]
        window_summary.append(
            {
                **w,
                "variants": len(w_rows),
                "sample_bars": max((r["sample_bars"] or 0 for r in w_rows), default=0),
                "closed_trades": sum((r["closed_trades"] or 0 for r in w_rows)),
                "counted_in_other_windows": False,
            }
        )
    unprofitable = [
        {
            "variant": r["variant"],
            "run_id": r["run_id"],
            "window": r["window"],
            "cost_scenario": r["cost_scenario"],
            "total_net": r["total_net"],
            "closed_trades": r["closed_trades"],
            "reason": "无闭合交易" if r["closed_trades"] == 0 else ("净收益为零" if r["total_net"] in ("0", "0.0", 0) else "净收益为负"),
        }
        for r in rows
        if r["profitable"] is not True
    ]
    return {
        **out,
        "rows": rows,
        "ranking": None,
        "comparison_groups": [{"key": k, "variants": v} for k, v in groups.items()],
        "window_summary": window_summary,
        "non_comparable": non_comparable,
        "unprofitable": unprofitable,
        "reproducible": out["manifest"].get("request_fingerprint"),
        "notice": "仅展示同市场、同窗口且同成本情景的可比结果，不预设优胜策略；样本外窗口独立评价，不计入研究期。",
    }
