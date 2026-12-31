"""技术指标纯函数。价格均为整数最小报价单位，避免浮点误差。"""
from __future__ import annotations

from fractions import Fraction


def sma(values: list[int], n: int, t: int | None = None) -> Fraction | None:
    """返回截至索引 t（含）的 n 周期简单均线，历史不足返回 None。"""
    if t is None:
        t = len(values) - 1
    if t < n - 1:
        return None
    window = values[t - n + 1 : t + 1]
    return Fraction(sum(window), n)


def bollinger_width_key(closes: list[int], j: int) -> Fraction:
    """(BW/4)^2 的有理数形式，BW = 4σ/M。"""
    xs = closes[j - 19 : j + 1]
    s = sum(xs)
    q = sum(x * x for x in xs)
    return Fraction(20 * q - s * s, s * s)


def atr(bars: list[tuple[int, int, int, int]], t: int, period: int = 14) -> Fraction | None:
    """Wilder ATR，从固定历史起点递推；t 为索引（含）。"""
    if t < period - 1:
        return None
    v: Fraction = Fraction(0)
    for i in range(0, t + 1):
        _, h, l, _ = bars[i]
        if i == 0:
            tr = h - l
        else:
            prev_close = bars[i - 1][3]
            tr = max(h - l, abs(h - prev_close), abs(l - prev_close))
        if i < period:
            v += tr
            if i == period - 1:
                v /= period
        else:
            v = (v * (period - 1) + tr) / period
    return v


def risk_distance(bars: list[tuple[int, int, int, int]], t: int, period: int = 14) -> int:
    """ceil(2 × ATR[t])，向外取整。"""
    value = atr(bars, t, period)
    if value is None:
        return 0
    x = 2 * value
    q, r = divmod(x.numerator, x.denominator)
    return q + (1 if r else 0)


def trend_direction(bars: list[tuple[int, int, int, int]]) -> int:
    """系统 B 的方向判断：SMA50 与 SMA200、SMA50 与 10 根前的自身比较。"""
    if len(bars) < 200:
        return 0
    closes = [b[3] for b in bars]
    now = sum(closes[-50:])
    old = sum(closes[-60:-10])
    slow = sum(closes[-200:])
    if 4 * now > slow and now > old:
        return 1
    if 4 * now < slow and now < old:
        return -1
    return 0


def swing_turn(xs: dict[int, int], i: int, sign: int) -> bool:
    """严格摆动点：中心相对四邻严格更大（sign=1）或更小（sign=-1）。"""
    return all(sign * xs[i] > sign * xs[j] for j in (i - 2, i - 1, i + 1, i + 2))


def last_swing(xs: dict[int, int], t: int, sign: int) -> int | None:
    """在 [t-20, t-3] 内取最近的已确认摆动中心。"""
    return next((i for i in range(t - 3, t - 21, -1) if swing_turn(xs, i, sign)), None)
