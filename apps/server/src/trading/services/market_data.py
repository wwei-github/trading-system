"""行情与指标查询（F08）：统一时间轴、可见时间与定稿状态。"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..errors import AppError
from ..models import Bar, DatasetManifest, Instrument
from ..strategies.indicators import atr, bollinger_width_key, sma, trend_direction


def _to_float(value: Decimal | None) -> float | None:
    return None if value is None else float(value)


def bar_out(b: Bar) -> dict[str, Any]:
    return {
        "instrument_id": b.instrument_id,
        "timeframe": b.timeframe,
        "open_at": b.open_at.isoformat(),
        "close_at": b.close_at.isoformat(),
        "available_at": b.available_at.isoformat() if b.available_at else None,
        "revision": b.revision,
        "is_final": b.is_final,
        "open": str(b.open),
        "high": str(b.high),
        "low": str(b.low),
        "close": str(b.close),
        "volume": str(b.volume),
    }


def load_bars(
    db: Session,
    *,
    dataset_id: str,
    instrument_id: str,
    timeframe: str,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
) -> list[Bar]:
    stmt = select(Bar).where(
        Bar.dataset_id == dataset_id,
        Bar.instrument_id == instrument_id,
        Bar.timeframe == timeframe,
    )
    if start_at:
        stmt = stmt.where(Bar.close_at >= start_at)
    if end_at:
        stmt = stmt.where(Bar.close_at <= end_at)
    stmt = stmt.order_by(Bar.close_at)
    return list(db.execute(stmt).scalars())


def bar_tuples(bars: list[Bar], scale: int = 100) -> list[tuple[int, int, int, int]]:
    """把 Decimal 价格转为整数最小报价单位，供策略内核使用。"""
    return [
        (
            int((b.open * scale).to_integral_value()),
            int((b.high * scale).to_integral_value()),
            int((b.low * scale).to_integral_value()),
            int((b.close * scale).to_integral_value()),
        )
        for b in bars
    ]


def indicators_for(
    bars: list[Bar],
    *,
    slow_timeframe: str,
    fast_timeframe: str,
    slow_bars: list[Bar] | None = None,
    fast_bars: list[Bar] | None = None,
) -> list[dict[str, Any]]:
    """返回与行情同时间轴的指标：SMA20/50/200、带宽、ATR、趋势方向。"""
    out: list[dict[str, Any]] = []
    closes = [int((b.close * 100).to_integral_value()) for b in bars]
    tuples = bar_tuples(bars)
    for idx, b in enumerate(bars):
        item: dict[str, Any] = {
            "close_at": b.close_at.isoformat(),
            "sma20": _to_float(sma(closes, 20, idx)),
            "sma50": _to_float(sma(closes, 50, idx)),
            "sma200": _to_float(sma(closes, 200, idx)),
            "atr14": _to_float(atr(tuples, idx, 14)),
        }
        if idx >= 19:
            key = bollinger_width_key(closes, idx)
            item["bandwidth"] = float(4 * (float(key) ** 0.5))
            item["bandwidth2"] = str(key)
        else:
            item["bandwidth"] = None
            item["bandwidth2"] = None
        out.append(item)
    return out


def dataset_or_404(db: Session, market: str, dataset_id: str) -> DatasetManifest:
    ds = db.get(DatasetManifest, dataset_id)
    if ds is None or ds.market != market:
        raise AppError(404, "NOT_FOUND", "数据集不存在", {"dataset_id": dataset_id})
    return ds


def instrument_or_404(db: Session, market: str, instrument_id: str) -> Instrument:
    inst = db.get(Instrument, instrument_id)
    if inst is None or inst.market != market:
        raise AppError(404, "NOT_FOUND", "标的不存在", {"instrument_id": instrument_id})
    return inst
