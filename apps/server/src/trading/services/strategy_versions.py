"""策略配置与版本管理（F16）：草稿可改、冻结不可覆盖、组合只引用 A/B 版本。"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..errors import AppError
from ..models import StrategyVersion, new_id, utcnow

PARAM_SCHEMA: dict[str, dict[str, Any]] = {
    "A": {
        "compression_lookback": {"type": "int", "min": 20, "max": 500, "default": 120, "label": "压缩回看根数", "unit": "根"},
        "compression_rank": {"type": "int", "min": 1, "max": 120, "default": 24, "label": "压缩分位排名", "unit": "名"},
        "breakout_lookback": {"type": "int", "min": 5, "max": 200, "default": 55, "label": "突破通道根数", "unit": "根"},
        "atr_period": {"type": "int", "min": 2, "max": 100, "default": 14, "label": "ATR 周期", "unit": "根"},
        "atr_multiple": {"type": "number", "min": 0.5, "max": 10, "default": 2, "label": "ATR 倍数", "unit": "倍"},
        "exit_lookback": {"type": "int", "min": 5, "max": 100, "default": 20, "label": "退出通道根数", "unit": "根"},
        "compressed": {"type": "bool", "default": True, "label": "启用压缩过滤", "unit": ""},
    },
    "B": {
        "branch": {"type": "enum", "values": ["B0", "B1", "B2", "B3"], "default": "B0", "label": "入场分支", "unit": ""},
        "mode": {"type": "enum", "values": ["fixed", "trail"], "default": "fixed", "label": "退出方式", "unit": ""},
        "sma_fast": {"type": "int", "min": 5, "max": 200, "default": 50, "label": "快均线", "unit": "根"},
        "sma_slow": {"type": "int", "min": 20, "max": 500, "default": 200, "label": "慢均线", "unit": "根"},
        "slope_lookback": {"type": "int", "min": 1, "max": 50, "default": 10, "label": "斜率回看", "unit": "根"},
        "sma20": {"type": "int", "min": 5, "max": 100, "default": 20, "label": "回调均线", "unit": "根"},
        "efficiency_enter": {"type": "number", "min": 0, "max": 1, "default": 0.35, "label": "环境进入阈值", "unit": ""},
        "efficiency_hold": {"type": "number", "min": 0, "max": 1, "default": 0.20, "label": "环境保持阈值", "unit": ""},
    },
    "PORTFOLIO": {
        "a_priority": {"type": "bool", "default": True, "label": "同向 A 优先", "unit": ""},
        "long_only": {"type": "bool", "default": True, "label": "仅做多", "unit": ""},
        "efficiency_filter": {"type": "bool", "default": True, "label": "B 使用效率过滤", "unit": ""},
    },
}

DEFAULT_NAMES = {"A": "a_default", "B": "b0_fixed", "PORTFOLIO": "ab_default"}


def catalog() -> dict[str, Any]:
    return {
        "strategies": [
            {"id": "A", "label": "系统 A · 波动率压缩后突破", "params": PARAM_SCHEMA["A"]},
            {"id": "B", "label": "系统 B · 趋势回调后恢复", "params": PARAM_SCHEMA["B"]},
            {"id": "PORTFOLIO", "label": "A+B 组合", "params": PARAM_SCHEMA["PORTFOLIO"]},
        ]
    }


def validate_params(strategy: str, params: dict[str, Any]) -> dict[str, Any]:
    schema = PARAM_SCHEMA.get(strategy)
    if schema is None:
        raise AppError(422, "UNKNOWN_STRATEGY", f"未知策略 {strategy}")
    normalized: dict[str, Any] = {}
    for key, rule in schema.items():
        value = params.get(key, rule.get("default"))
        kind = rule["type"]
        if kind == "int":
            if isinstance(value, bool) or not isinstance(value, int):
                raise AppError(422, "INVALID_PARAM", f"{key} 必须为整数", {"param": key})
            if value < rule["min"] or value > rule["max"]:
                raise AppError(422, "INVALID_PARAM", f"{key} 超出范围 [{rule['min']}, {rule['max']}]", {"param": key})
        elif kind == "number":
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise AppError(422, "INVALID_PARAM", f"{key} 必须为数字", {"param": key})
            if value < rule["min"] or value > rule["max"]:
                raise AppError(422, "INVALID_PARAM", f"{key} 超出范围 [{rule['min']}, {rule['max']}]", {"param": key})
        elif kind == "bool":
            if not isinstance(value, bool):
                raise AppError(422, "INVALID_PARAM", f"{key} 必须为布尔值", {"param": key})
        elif kind == "enum":
            if value not in rule["values"]:
                raise AppError(422, "INVALID_PARAM", f"{key} 只能是 {rule['values']}", {"param": key})
        normalized[key] = value
    # 交叉约束
    if strategy == "A":
        if normalized["compression_rank"] > normalized["compression_lookback"]:
            raise AppError(422, "INVALID_PARAM", "压缩排名不能大于回看根数")
    if strategy == "B":
        if normalized["sma_fast"] >= normalized["sma_slow"]:
            raise AppError(422, "INVALID_PARAM", "快均线必须小于慢均线")
        if normalized["efficiency_hold"] > normalized["efficiency_enter"]:
            raise AppError(422, "INVALID_PARAM", "保持阈值不能高于进入阈值")
    return normalized


def params_checksum(strategy: str, params: dict[str, Any]) -> str:
    canonical = json.dumps({"strategy": strategy, "params": params}, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def _out(v: StrategyVersion) -> dict[str, Any]:
    return {
        "id": v.id,
        "market": v.market,
        "strategy": v.strategy,
        "name": v.name,
        "version": v.version,
        "status": v.status,
        "params": v.params,
        "checksum": v.checksum,
        "description": v.description,
        "frozen_at": v.frozen_at.isoformat() if v.frozen_at else None,
        "created_at": v.created_at.isoformat() if v.created_at else None,
        "updated_at": v.updated_at.isoformat() if v.updated_at else None,
    }


def list_versions(db: Session, market: str, strategy: str | None = None) -> list[dict[str, Any]]:
    stmt = select(StrategyVersion).where(StrategyVersion.market == market)
    if strategy:
        stmt = stmt.where(StrategyVersion.strategy == strategy)
    rows = list(db.execute(stmt.order_by(StrategyVersion.created_at.desc())).scalars())
    return [_out(r) for r in rows]


def create_version(db: Session, market: str, payload: dict[str, Any], user_id: str | None) -> dict[str, Any]:
    strategy = (payload.get("strategy") or "").upper()
    if strategy not in PARAM_SCHEMA:
        raise AppError(422, "UNKNOWN_STRATEGY", "未知策略")
    params = validate_params(strategy, payload.get("params") or {})
    # 组合只引用 A/B 版本
    refs: dict[str, str] = {}
    if strategy == "PORTFOLIO":
        refs = payload.get("references") or {}
        for key in ("A", "B"):
            ref_id = refs.get(key)
            if ref_id:
                ref = db.get(StrategyVersion, ref_id)
                if ref is None or ref.market != market or ref.strategy != key:
                    raise AppError(422, "INVALID_REFERENCE", f"组合必须引用本市场的 {key} 版本", {"reference": ref_id})
                if ref.status != "FROZEN":
                    raise AppError(422, "REFERENCE_NOT_FROZEN", f"{key} 版本尚未冻结", {"reference": ref_id})
            else:
                # 若未指定，自动选择最新冻结版本
                latest = db.execute(
                    select(StrategyVersion)
                    .where(StrategyVersion.market == market, StrategyVersion.strategy == key, StrategyVersion.status == "FROZEN")
                    .order_by(StrategyVersion.created_at.desc())
                ).scalars().first()
                if latest is None:
                    raise AppError(422, "MISSING_REFERENCE", f"缺少已冻结的 {key} 版本")
                refs[key] = latest.id
        params["references"] = refs
    name = payload.get("name") or DEFAULT_NAMES[strategy]
    existing = list(
        db.execute(select(StrategyVersion).where(StrategyVersion.market == market, StrategyVersion.strategy == strategy)).scalars()
    )
    next_version = max([v.version for v in existing], default=0) + 1
    # 唯一名称：若重名则追加版本号
    names = {v.name for v in existing}
    final_name = name if name not in names else f"{name}_v{next_version}"
    version = StrategyVersion(
        id=new_id("sv"),
        market=market,
        strategy=strategy,
        name=final_name,
        version=next_version,
        status="DRAFT",
        params=params,
        checksum=params_checksum(strategy, params),
        description=payload.get("description", ""),
        created_by=user_id,
    )
    db.add(version)
    db.flush()
    return _out(version)


def update_draft(db: Session, market: str, version_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    version = db.get(StrategyVersion, version_id)
    if version is None or version.market != market:
        raise AppError(404, "NOT_FOUND", "策略版本不存在")
    if version.status == "FROZEN":
        raise AppError(409, "VERSION_FROZEN", "冻结版本不可修改，请复制新版本", {"version_id": version_id})
    params = dict(version.params)
    params.update(payload.get("params") or {})
    if version.strategy == "PORTFOLIO" and "references" in payload:
        refs = payload["references"] or {}
        for key in ("A", "B"):
            ref_id = refs.get(key, params.get("references", {}).get(key))
            ref = db.get(StrategyVersion, ref_id) if ref_id else None
            if ref is None or ref.market != market or ref.strategy != key or ref.status != "FROZEN":
                raise AppError(422, "INVALID_REFERENCE", f"组合必须引用本市场已冻结的 {key} 版本")
            params.setdefault("references", {})[key] = ref_id
    version.params = validate_params(version.strategy, params)
    if version.strategy == "PORTFOLIO":
        version.params["references"] = params.get("references", {})
    version.checksum = params_checksum(version.strategy, version.params)
    if payload.get("name"):
        version.name = payload["name"]
    if "description" in payload:
        version.description = payload["description"]
    db.flush()
    return _out(version)


def freeze_version(db: Session, market: str, version_id: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    version = db.get(StrategyVersion, version_id)
    if version is None or version.market != market:
        raise AppError(404, "NOT_FOUND", "策略版本不存在")
    if version.status == "FROZEN":
        raise AppError(409, "VERSION_FROZEN", "版本已冻结，变更需复制新版本")
    expected = (payload or {}).get("checksum")
    if expected and expected != version.checksum:
        raise AppError(409, "VERSION_CONFLICT", "校验值不一致，版本已被修改")
    version.status = "FROZEN"
    version.frozen_at = utcnow()
    db.flush()
    return _out(version)


def ensure_default_versions(db: Session, market: str) -> list[StrategyVersion]:
    """为回测准备默认冻结版本（A、B、组合）。"""
    out: list[StrategyVersion] = []
    for strategy in ("A", "B"):
        existing = db.execute(
            select(StrategyVersion)
            .where(StrategyVersion.market == market, StrategyVersion.strategy == strategy, StrategyVersion.status == "FROZEN")
            .order_by(StrategyVersion.created_at.desc())
        ).scalars().first()
        if existing is None:
            params = validate_params(strategy, {})
            v = StrategyVersion(
                id=new_id("sv"),
                market=market,
                strategy=strategy,
                name=DEFAULT_NAMES[strategy],
                version=1,
                status="FROZEN",
                params=params,
                checksum=params_checksum(strategy, params),
                description="系统默认冻结版本",
                frozen_at=utcnow(),
            )
            db.add(v)
            db.flush()
            existing = v
        out.append(existing)
    a, b = out
    port = db.execute(
        select(StrategyVersion)
        .where(StrategyVersion.market == market, StrategyVersion.strategy == "PORTFOLIO", StrategyVersion.status == "FROZEN")
        .order_by(StrategyVersion.created_at.desc())
    ).scalars().first()
    if port is None:
        params = validate_params("PORTFOLIO", {})
        params["references"] = {"A": a.id, "B": b.id}
        port = StrategyVersion(
            id=new_id("sv"),
            market=market,
            strategy="PORTFOLIO",
            name=DEFAULT_NAMES["PORTFOLIO"],
            version=1,
            status="FROZEN",
            params=params,
            checksum=params_checksum("PORTFOLIO", params),
            description="系统默认 A+B 组合版本",
            frozen_at=utcnow(),
        )
        db.add(port)
        db.flush()
    out.append(port)
    return out
