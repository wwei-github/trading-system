"""策略回放引擎：A/B 共享的成交与回放循环（按 02/03 号文档）。"""
from __future__ import annotations

from typing import Any

from . import a as strategy_a
from . import b as strategy_b

Bar = tuple[int, int, int, int]


def hit(p: dict[str, Any], bar: Bar, slip: int = 0) -> tuple[str, int] | None:
    """返回 (原因, 成交价)，无成交返回 None。"""
    o, h, l, c = bar
    d, s, g = p["d"], p["stop"], p.get("tp")
    if d * (o - s) <= 0:
        return "STOP_OPEN", o - d * slip
    if g is not None and d * (o - g) >= 0:
        return "TARGET", g
    if p.get("exit"):
        return p["exit"], o - d * slip
    if (l <= s if d == 1 else h >= s):
        return "STOP", s - d * slip
    if g is not None and (h >= g if d == 1 else l <= g):
        return "TARGET", g
    return None


def replay(
    bars: list[Bar],
    *,
    strategy: str | None = None,
    slip: int = 0,
    fee: float = 0.0,
    allow_short: bool = True,
    **options: Any,
) -> dict[str, Any]:
    if not isinstance(slip, int) or slip < 0 or not 0 <= fee < 1:
        raise ValueError("invalid cost")
    if strategy is None:
        strategy = "B" if ("branch" in options or "mode" in options) else "A"
    module = strategy_a if strategy == "A" else strategy_b
    ctx: dict[str, Any] = {}
    history: list[Bar] = []
    trades: list[dict[str, Any]] = []
    rejected: list[tuple[int, dict[str, Any]]] = []
    p: dict[str, Any] | None = None
    pending: dict[str, Any] | None = None
    for i, bar in enumerate(bars):
        o, h, l, c = bar
        if not (all(type(v) is int for v in bar) and slip < l <= min(o, c) <= max(o, c) <= h):
            raise ValueError(f"invalid OHLC or slip at {i}")
        history.append(bar)
        occupied = p is not None or pending is not None
        if pending is not None:
            q, pending = pending, None
            e = o + q["d"] * slip
            plan = module.enter(q, o, e)
            if plan is None or plan["stop"] <= slip:
                rejected.append((i, q))
            else:
                p = dict(q, **plan, entry=i, E=e, S0=plan["stop"])
        if p is not None:
            fill = hit(p, bar, slip)
            if fill is None:
                module.manage(history, p)
            else:
                why, x = fill
                e = p["E"]
                net = p["d"] * (x - e) - fee * (x + e)
                trades.append(dict(p, out=i, X=x, reason=why, net=net, net_R=net / abs(e - p["S0"])))
                p = None
        if not occupied:
            q = module.signal(history, ctx, **options)
            if q is not None and (allow_short or q["d"] == 1):
                pending = dict(q, signal_at=i)
    return dict(closed=trades, position=p, pending=pending, rejected=rejected, context=ctx)
