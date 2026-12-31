"""系统 A · 波动率压缩后突破（02 号文档参考实现）。"""
from __future__ import annotations

from fractions import Fraction
from typing import Any

from .indicators import bollinger_width_key, risk_distance

Bar = tuple[int, int, int, int]


def width_key(b: list[Bar], j: int) -> Fraction:
    closes = [r[3] for r in b]
    return bollinger_width_key(closes, j)


def risk_distance_from_ctx(b: list[Bar], ctx: dict[str, Any]) -> int:
    """按上下文缓存 ATR，避免持仓期间重复计算。"""
    from .indicators import atr

    t = len(b) - 1
    value = atr(b, t)
    if value is None:
        return 0
    ctx["atr"] = value
    ctx["next"] = len(b)
    x = 2 * value
    q, r = divmod(x.numerator, x.denominator)
    return q + (1 if r else 0)


def signal(b: list[Bar], ctx: dict[str, Any], *, compressed: bool = True) -> dict[str, Any] | None:
    t = len(b) - 1
    if t < 139:
        return None
    hist = b[t - 55 : t]
    up = max(r[1] for r in hist)
    down = min(r[2] for r in hist)
    c = b[t][3]
    d = 1 if c > up else -1 if c < down else 0
    if not d:
        return None
    w = [width_key(b, j) for j in range(t - 120, t)]
    cutoff = sorted(w)[23]
    if compressed and w[-1] > cutoff:
        return None
    dist = risk_distance_from_ctx(b, ctx)
    if dist > 0:
        return {
            "d": d,
            "distance": dist,
            "boundary": up if d == 1 else down,
            "compressed": compressed,
            "width2": w[-1],
            "threshold2": cutoff,
        }
    return None


def enter(q: dict[str, Any], o: int, e: int) -> dict[str, Any] | None:
    return {"stop": e - q["d"] * q["distance"], "tp": None}


def manage(b: list[Bar], p: dict[str, Any]) -> None:
    last20 = b[-21:-1]
    c = b[-1][3]
    if p["d"] == 1:
        crossed = c < min(r[2] for r in last20)
    else:
        crossed = c > max(r[1] for r in last20)
    if crossed:
        p["exit"] = "CHANNEL"
