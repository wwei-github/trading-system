"""样例标的与行情生成：确定性、可重复，供导入、回放与联调使用。"""
from __future__ import annotations

import csv
import io
import math
import random
from datetime import datetime, timedelta, timezone
from decimal import Decimal

INSTRUMENT_SEEDS: dict[str, list[dict]] = {
    "cn": [
        {
            "venue": "SSE",
            "symbol": "600519",
            "name": "贵州茅台",
            "product": "EQUITY",
            "quote_currency": "CNY",
            "base_currency": "CNY",
            "price_tick": "0.01",
            "quantity_step": "100",
            "min_notional": "0",
            "aliases": ["600519.SH", "SH600519"],
            "rules": {"t_plus_one": True, "limit_up_pct": "0.10", "limit_down_pct": "0.10", "lot_size": "100"},
        },
        {
            "venue": "SZSE",
            "symbol": "000001",
            "name": "平安银行",
            "product": "EQUITY",
            "quote_currency": "CNY",
            "base_currency": "CNY",
            "price_tick": "0.01",
            "quantity_step": "100",
            "min_notional": "0",
            "aliases": ["000001.SZ", "SZ000001"],
            "rules": {"t_plus_one": True, "limit_up_pct": "0.10", "limit_down_pct": "0.10", "lot_size": "100"},
        },
        {
            "venue": "SZSE",
            "symbol": "300750",
            "name": "宁德时代",
            "product": "EQUITY",
            "quote_currency": "CNY",
            "base_currency": "CNY",
            "price_tick": "0.01",
            "quantity_step": "100",
            "min_notional": "0",
            "aliases": ["300750.SZ", "SZ300750"],
            "rules": {"t_plus_one": True, "limit_up_pct": "0.20", "limit_down_pct": "0.20", "lot_size": "100"},
        },
    ],
    "crypto": [
        {
            "venue": "SPOT",
            "symbol": "BTCUSDT",
            "name": "BTC/USDT",
            "product": "SPOT",
            "quote_currency": "USDT",
            "base_currency": "BTC",
            "price_tick": "0.01",
            "quantity_step": "0.0001",
            "min_notional": "10",
            "aliases": ["BTC/USDT", "BTC-USDT"],
            "rules": {"maker_fee": "0.001", "taker_fee": "0.001", "fee_asset": "base"},
        },
        {
            "venue": "SPOT",
            "symbol": "ETHUSDT",
            "name": "ETH/USDT",
            "product": "SPOT",
            "quote_currency": "USDT",
            "base_currency": "ETH",
            "price_tick": "0.01",
            "quantity_step": "0.0001",
            "min_notional": "10",
            "aliases": ["ETH/USDT", "ETH-USDT"],
            "rules": {"maker_fee": "0.001", "taker_fee": "0.001", "fee_asset": "base"},
        },
        {
            "venue": "SPOT",
            "symbol": "SOLUSDT",
            "name": "SOL/USDT",
            "product": "SPOT",
            "quote_currency": "USDT",
            "base_currency": "SOL",
            "price_tick": "0.01",
            "quantity_step": "0.001",
            "min_notional": "10",
            "aliases": ["SOL/USDT", "SOL-USDT"],
            "rules": {"maker_fee": "0.001", "taker_fee": "0.001", "fee_asset": "base"},
        },
    ],
}

TIMEFRAME_DELTA: dict[str, timedelta] = {
    "1d": timedelta(days=1),
    "4h": timedelta(hours=4),
    "1h": timedelta(hours=1),
    "60m": timedelta(hours=1),
    "15m": timedelta(minutes=15),
}


def timeframe_seconds(tf: str) -> int:
    return int(TIMEFRAME_DELTA[tf].total_seconds())


def generate_sample_bars(
    market: str,
    symbol: str,
    timeframe: str = "1d",
    count: int = 260,
    start: datetime | None = None,
    seed: int = 42,
) -> list[dict[str, str]]:
    """生成确定性 OHLCV 序列，包含压缩后突破段，便于演示系统 A 的信号与回放。"""
    if timeframe not in TIMEFRAME_DELTA:
        raise ValueError(f"unsupported timeframe {timeframe}")
    if start is None:
        start = datetime(2024, 1, 2, tzinfo=timezone.utc) if market == "cn" else datetime(2024, 1, 1, tzinfo=timezone.utc)
    delta = TIMEFRAME_DELTA[timeframe]
    rng = random.Random(f"{market}:{symbol}:{timeframe}:{seed}")
    base_price = 100.0 + (abs(hash(symbol)) % 50)
    if symbol.startswith("BTC"):
        base_price = 42000.0
    elif symbol.startswith("ETH"):
        base_price = 2300.0
    elif symbol.startswith("SOL"):
        base_price = 100.0
    elif symbol == "600519":
        base_price = 120.0
    elif symbol == "300750":
        base_price = 80.0
    price = base_price
    rows: list[dict[str, str]] = []
    phase_len = 40
    for i in range(count):
        phase = (i // phase_len) % 4
        if phase == 0:
            drift, vol = 0.0001, 0.0025  # 压缩整理
        elif phase == 1:
            drift, vol = 0.006, 0.007  # 突破趋势
        elif phase == 2:
            drift, vol = -0.001, 0.008  # 回调
        else:
            drift, vol = 0.002, 0.005
        ret = drift + rng.gauss(0, vol)
        open_p = price
        close_p = max(0.01, price * (1 + ret))
        spread = abs(rng.gauss(0, vol * 0.6))
        high_p = max(open_p, close_p) * (1 + spread)
        low_p = min(open_p, close_p) * (1 - spread)
        volume = round(rng.uniform(1e5, 1e7), 2)
        close_at = start + delta * (i + 1)
        open_at = close_at - delta
        scale = 4 if base_price > 1000 else 2
        rows.append(
            {
                "instrument": symbol,
                "open_at": open_at.isoformat().replace("+00:00", "Z"),
                "close_at": close_at.isoformat().replace("+00:00", "Z"),
                "open": f"{open_p:.{scale}f}",
                "high": f"{high_p:.{scale}f}",
                "low": f"{low_p:.{scale}f}",
                "close": f"{close_p:.{scale}f}",
                "volume": f"{volume:.2f}",
            }
        )
        price = close_p
    return rows


def sample_csv_text(market: str, symbol: str | None = None, timeframe: str = "1d", count: int = 260) -> str:
    symbol = symbol or INSTRUMENT_SEEDS[market][0]["symbol"]
    rows = generate_sample_bars(market, symbol, timeframe, count)
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=["instrument", "open_at", "close_at", "open", "high", "low", "close", "volume"])
    writer.writeheader()
    writer.writerows(rows)
    return buf.getvalue()


TEMPLATE_COLUMNS = ["instrument", "open_at", "close_at", "open", "high", "low", "close", "volume"]
