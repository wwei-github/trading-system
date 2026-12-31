"""自选、最近浏览与市场级偏好（F33）。按用户与市场隔离，校验标的归属与状态。"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..errors import AppError
from ..models import Instrument, RecentView, UserPreference, Watchlist, utcnow
from .instruments import find_instrument, seed_instruments

PREF_SCHEMA_VERSION = 1

# 各表格可用列（列设置只能从这些列中选择；过期列降级为默认）
SIGNAL_COLUMNS = ["time", "raw_signals", "regime", "selected", "stage", "reason"]
BACKTEST_COLUMNS = ["run", "strategies", "status", "progress", "created_at", "actions"]
POSITION_COLUMNS = ["instrument", "owner", "quantity", "cost", "stop", "protection", "status", "actions"]
WATCHLIST_COLUMNS = ["symbol", "name", "status", "group", "actions"]

PREF_DEFAULTS: dict[str, Any] = {
    "schema_version": PREF_SCHEMA_VERSION,
    "columns": {
        "signals": list(SIGNAL_COLUMNS),
        "backtests": list(BACKTEST_COLUMNS),
        "positions": list(POSITION_COLUMNS),
        "watchlist": list(WATCHLIST_COLUMNS),
    },
    "filters": {},
    "watchlist_sort": "manual",
    "recent_limit": 10,
}

PREF_ALLOWED_COLUMNS: dict[str, list[str]] = {
    "signals": SIGNAL_COLUMNS,
    "backtests": BACKTEST_COLUMNS,
    "positions": POSITION_COLUMNS,
    "watchlist": WATCHLIST_COLUMNS,
}


def normalize_preferences(raw: dict[str, Any] | None) -> tuple[dict[str, Any], list[str]]:
    """规范化偏好：保留未知键（向后兼容），过期/非法字段降级为默认并记录 degraded。"""
    raw = dict(raw or {})
    degraded: list[str] = []
    out: dict[str, Any] = {**raw, "schema_version": PREF_SCHEMA_VERSION}
    version = raw.get("schema_version")
    if version is not None and version != PREF_SCHEMA_VERSION:
        degraded.append(f"schema_version:{version}")
    columns = raw.get("columns")
    normalized_columns: dict[str, list[str]] = {}
    for table, allowed in PREF_ALLOWED_COLUMNS.items():
        default = list(PREF_DEFAULTS["columns"][table])
        if isinstance(columns, dict) and table in columns:
            value = columns[table]
            if isinstance(value, list):
                valid = [c for c in value if isinstance(c, str) and c in allowed]
                dropped = [c for c in value if c not in allowed]
                if dropped:
                    degraded.append(f"columns.{table}:{'/'.join(str(d) for d in dropped)}")
                # 空或全部过期时降级为默认
                normalized_columns[table] = valid or default
                if not valid and value:
                    degraded.append(f"columns.{table}:default")
            else:
                degraded.append(f"columns.{table}:default")
                normalized_columns[table] = default
        elif table in PREF_DEFAULTS["columns"] and (version is None or version == PREF_SCHEMA_VERSION):
            normalized_columns[table] = default
        else:
            normalized_columns[table] = default
            degraded.append(f"columns.{table}:default")
    out["columns"] = normalized_columns
    filters = raw.get("filters")
    if filters is not None and not isinstance(filters, dict):
        degraded.append("filters:default")
        filters = {}
    out["filters"] = filters or {}
    sort = raw.get("watchlist_sort", "manual")
    if sort not in ("manual", "name", "recent"):
        degraded.append("watchlist_sort:default")
        sort = "manual"
    out["watchlist_sort"] = sort
    recent_limit = raw.get("recent_limit", 10)
    if not isinstance(recent_limit, int) or recent_limit < 1 or recent_limit > 50:
        degraded.append("recent_limit:default")
        recent_limit = 10
    out["recent_limit"] = recent_limit
    # 去重并保持顺序
    seen: set[str] = set()
    deduped: list[str] = []
    for d in degraded:
        if d not in seen:
            seen.add(d)
            deduped.append(d)
    return out, deduped


def get_preferences(db: Session, *, user_id: str, market: str) -> dict[str, Any]:
    pref = db.execute(
        select(UserPreference).where(UserPreference.user_id == user_id, UserPreference.market == market)
    ).scalar_one_or_none()
    if pref is None:
        payload, _ = normalize_preferences({})
        return {"market": market, "payload": payload, "version": 0, "degraded": []}
    payload, degraded = normalize_preferences(pref.payload)
    return {"market": market, "payload": payload, "version": pref.version, "degraded": degraded}


def put_preferences(db: Session, *, user_id: str, market: str, payload: dict[str, Any]) -> dict[str, Any]:
    normalized, degraded = normalize_preferences(payload)
    pref = db.execute(
        select(UserPreference).where(UserPreference.user_id == user_id, UserPreference.market == market)
    ).scalar_one_or_none()
    if pref is None:
        pref = UserPreference(user_id=user_id, market=market, payload=normalized, version=1)
        db.add(pref)
    else:
        pref.payload = normalized
        pref.version += 1
    db.flush()
    return {"market": market, "payload": normalized, "version": pref.version, "degraded": degraded}


# ------------------------------------------------------------
# 自选
# ------------------------------------------------------------


def _instrument_view(db: Session, market: str, instrument_id: str) -> dict[str, Any] | None:
    inst = db.get(Instrument, instrument_id)
    if inst is None or inst.market != market:
        return None
    tradable = inst.status == "ACTIVE"
    return {
        "instrument_id": inst.id,
        "symbol": inst.symbol,
        "name": inst.name,
        "venue": inst.venue,
        "status": inst.status,
        "tradable": tradable,
        "status_note": None if tradable else ("已下架，可追溯但不能成为新交易候选" if inst.status == "DELISTED" else "已停牌，不能成为新交易候选"),
    }


def _watchlist_out(db: Session, market: str, wl: Watchlist) -> dict[str, Any]:
    items = []
    for entry in wl.items or []:
        view = _instrument_view(db, market, entry.get("instrument_id", ""))
        if view is None:
            # 标的不存在或跨市场：保留记录但不展示为可交易
            items.append(
                {
                    "instrument_id": entry.get("instrument_id"),
                    "symbol": None,
                    "name": None,
                    "venue": None,
                    "status": "MISSING",
                    "tradable": False,
                    "status_note": "标的不存在或不属于当前市场",
                    "group": entry.get("group") or "默认",
                    "sort": entry.get("sort", 0),
                    "added_at": entry.get("added_at"),
                }
            )
            continue
        items.append({**view, "group": entry.get("group") or "默认", "sort": entry.get("sort", 0), "added_at": entry.get("added_at")})
    items.sort(key=lambda x: (x["group"], x["sort"]))
    groups: list[str] = []
    for it in items:
        if it["group"] not in groups:
            groups.append(it["group"])
    return {
        "id": wl.id,
        "market": wl.market,
        "name": wl.name,
        "version": wl.version,
        "items": items,
        "groups": groups,
        "count": len(items),
        "tradable_count": sum(1 for i in items if i["tradable"]),
    }


def _parse_items(db: Session, market: str, raw_items: list[Any]) -> list[dict[str, Any]]:
    seed_instruments(db, market)
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    now = utcnow().isoformat()
    for idx, item in enumerate(raw_items or []):
        if isinstance(item, str):
            ref, group, sort = item, "默认", idx
        elif isinstance(item, dict):
            ref = str(item.get("instrument_id") or item.get("symbol") or "")
            group = str(item.get("group") or "默认").strip() or "默认"
            try:
                sort = int(item.get("sort", idx))
            except Exception:
                sort = idx
        else:
            raise AppError(422, "INVALID_WATCHLIST_ITEM", "自选条目格式非法")
        inst = find_instrument(db, market, ref)
        if inst is None:
            raise AppError(422, "INSTRUMENT_NOT_FOUND", f"标的 {ref} 不存在或不属于当前市场", {"instrument": ref})
        if inst.id in seen:
            continue
        seen.add(inst.id)
        out.append({"instrument_id": inst.id, "group": group, "sort": sort, "added_at": now})
    return out


def list_watchlists(db: Session, *, user_id: str, market: str) -> list[dict[str, Any]]:
    rows = list(
        db.execute(
            select(Watchlist).where(Watchlist.user_id == user_id, Watchlist.market == market).order_by(Watchlist.created_at)
        ).scalars()
    )
    return [_watchlist_out(db, market, w) for w in rows]


def create_watchlist(db: Session, *, user_id: str, market: str, payload: dict[str, Any]) -> dict[str, Any]:
    name = (payload.get("name") or "默认自选").strip() or "默认自选"
    existing = db.execute(
        select(Watchlist).where(Watchlist.user_id == user_id, Watchlist.market == market, Watchlist.name == name)
    ).scalar_one_or_none()
    if existing is not None:
        raise AppError(409, "WATCHLIST_EXISTS", "同名自选分组已存在", {"name": name, "id": existing.id})
    items = _parse_items(db, market, payload.get("items") or [])
    wl = Watchlist(id=f"wl_{uuid.uuid4().hex[:12]}", user_id=user_id, market=market, name=name, items=items, version=1)
    db.add(wl)
    db.flush()
    return _watchlist_out(db, market, wl)


def get_watchlist(db: Session, *, user_id: str, market: str, watchlist_id: str) -> Watchlist:
    wl = db.get(Watchlist, watchlist_id)
    if wl is None or wl.market != market or wl.user_id != user_id:
        raise AppError(404, "NOT_FOUND", "自选不存在")
    return wl


def update_watchlist(db: Session, *, user_id: str, market: str, watchlist_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    wl = get_watchlist(db, user_id=user_id, market=market, watchlist_id=watchlist_id)
    supplied = payload.get("version")
    if supplied is not None and int(supplied) != wl.version:
        raise AppError(409, "VERSION_CONFLICT", "自选已被修改，请刷新后重试", {"current": wl.version, "supplied": supplied})
    if payload.get("name"):
        new_name = payload["name"].strip()
        if new_name and new_name != wl.name:
            clash = db.execute(
                select(Watchlist).where(
                    Watchlist.user_id == user_id, Watchlist.market == market, Watchlist.name == new_name, Watchlist.id != wl.id
                )
            ).scalar_one_or_none()
            if clash is not None:
                raise AppError(409, "WATCHLIST_EXISTS", "同名自选分组已存在", {"name": new_name})
            wl.name = new_name
    if "items" in payload:
        wl.items = _parse_items(db, market, payload.get("items") or [])
    wl.version += 1
    db.flush()
    return _watchlist_out(db, market, wl)


def delete_watchlist(db: Session, *, user_id: str, market: str, watchlist_id: str) -> dict[str, Any]:
    wl = get_watchlist(db, user_id=user_id, market=market, watchlist_id=watchlist_id)
    db.delete(wl)
    db.flush()
    return {"id": watchlist_id, "deleted": True}


# ------------------------------------------------------------
# 最近浏览
# ------------------------------------------------------------


def record_recent_view(db: Session, *, user_id: str, market: str, instrument_ref: str) -> dict[str, Any]:
    seed_instruments(db, market)
    inst = find_instrument(db, market, instrument_ref)
    if inst is None:
        raise AppError(422, "INSTRUMENT_NOT_FOUND", f"标的 {instrument_ref} 不存在或不属于当前市场")
    row = db.execute(
        select(RecentView).where(
            RecentView.user_id == user_id, RecentView.market == market, RecentView.instrument_id == inst.id
        )
    ).scalar_one_or_none()
    now = utcnow()
    if row is None:
        row = RecentView(user_id=user_id, market=market, instrument_id=inst.id, viewed_at=now)
        db.add(row)
    else:
        row.viewed_at = now
    db.flush()
    return {"instrument_id": inst.id, "viewed_at": row.viewed_at.isoformat()}


def list_recent_views(db: Session, *, user_id: str, market: str, limit: int = 20) -> list[dict[str, Any]]:
    rows = list(
        db.execute(
            select(RecentView)
            .where(RecentView.user_id == user_id, RecentView.market == market)
            .order_by(RecentView.viewed_at.desc())
            .limit(limit)
        ).scalars()
    )
    out = []
    for r in rows:
        view = _instrument_view(db, market, r.instrument_id)
        if view is None:
            continue
        out.append({**view, "viewed_at": r.viewed_at.isoformat()})
    return out


def clear_recent_views(db: Session, *, user_id: str, market: str) -> dict[str, Any]:
    rows = list(
        db.execute(select(RecentView).where(RecentView.user_id == user_id, RecentView.market == market)).scalars()
    )
    for r in rows:
        db.delete(r)
    db.flush()
    return {"market": market, "cleared": len(rows)}
