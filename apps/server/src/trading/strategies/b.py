"""系统 B · 趋势回调后恢复（03 号文档参考实现）。"""
from __future__ import annotations

from typing import Any

from .indicators import swing_turn, trend_direction

Bar = tuple[int, int, int, int]


def turn(xs: dict[int, int], i: int, sign: int) -> bool:
    return swing_turn(xs, i, sign)


def last_turn(xs: dict[int, int], t: int, sign: int) -> int | None:
    return next((i for i in range(t - 3, t - 21, -1) if turn(xs, i, sign)), None)


def trend(b: list[Bar]) -> int:
    return trend_direction(b)


def view(b: list[Bar], d: int) -> tuple[dict[int, int], dict[int, int], dict[int, int]]:
    t = len(b) - 1
    h: dict[int, int] = {}
    l: dict[int, int] = {}
    c: dict[int, int] = {}
    for i in range(max(0, t - 45), t + 1):
        _, hi, lo, close = b[i]
        h[i], l[i] = (hi, lo) if d == 1 else (-lo, -hi)
        c[i] = d * close
    return h, l, c


def signal(
    b: list[Bar],
    ctx: dict[str, Any],
    *,
    branch: str = "B0",
    mode: str = "fixed",
) -> dict[str, Any] | None:
    if branch not in ("B0", "B1", "B2", "B3") or mode not in ("fixed", "trail"):
        raise ValueError("invalid branch or exit mode")
    t = len(b) - 1
    d = trend(b)
    w = ctx.pop("watch", None)
    if not d or (w and w["d"] != d):
        return None
    h, l, c = view(b, d)

    def hi(a: int, z: int) -> int:
        return max(h[i] for i in range(a, z + 1))

    def sum20(j: int) -> int:
        return sum(c[i] for i in range(j - 19, j + 1))

    def keep(state: dict[str, Any]) -> None:
        if t < state["until"]:
            ctx["watch"] = state

    if w is None:
        if t < 20:
            return None
        prev = hi(t - 20, t - 1)
        s = {"k": t, "d": d, "branch": branch, "mode": mode}
        if branch == "B0":
            if 20 * c[t - 1] > sum20(t - 1) and 20 * l[t] <= sum20(t) <= 20 * h[t]:
                keep(dict(s, stage="TOUCH", P=prev, F=l[t], until=t + 5))
        elif branch == "B1":
            if c[t] > prev:
                keep(dict(s, stage="RETEST", U=prev, P=h[t], until=t + 5))
        elif branch == "B2":
            a = last_turn(l, t, -1)
            if a is not None and l[t] < l[a] < c[t] and min(l[j] for j in range(a + 1, t)) >= l[a]:
                keep(dict(s, stage="RECLAIM", a=a, U=l[a], F=l[t], N=h[t], P=prev, until=t + 3))
        else:
            u, a = last_turn(h, t, 1), last_turn(l, t, -1)
            if u is not None and a is not None and u < a:
                P = hi(u - 20, u - 1)
                if (
                    h[u] < P
                    and c[t] > h[u]
                    and max(c[i] for i in range(u + 1, t)) <= h[u]
                    and min(l[i] for i in range(a + 1, t + 1)) > l[a]
                ):
                    keep(dict(s, stage="HIGHER_LOW", u=u, a=a, first=l[a], P=P, until=t + 10))
        return None

    if t > w["until"]:
        return None
    if w["stage"] == "RETEST":
        if l[t] > w["U"]:
            w["P"] = max(w["P"], h[t])
            keep(w)
            return None
        if c[t] > w["U"]:
            w.update(stage="RECLAIM", r=t, F=l[t], N=h[t], until=t + 3)
            keep(w)
        return None
    if w["stage"] == "HIGHER_LOW":
        if l[t] <= w["first"]:
            return None
        r = t - 2
        if r <= w["k"] or not turn(l, r, -1):
            keep(w)
            return None
        neck = hi(w["k"], r - 1)
        if max(c[r], c[r + 1]) > neck:
            return None
        w.update(stage="NECK", r=r, F=l[r], N=neck, until=r + 5)
    if w["stage"] == "TOUCH":
        w["F"] = min(w["F"], l[t])
        ok = 20 * c[t] > sum20(t) and c[t] > h[t - 1]
    else:
        if l[t] < w["F"] or (w["stage"] == "RECLAIM" and c[t] <= w["U"]):
            return None
        ok = c[t] > w["N"]
    if not ok:
        keep(w)
        return None
    if w["F"] - 1 < c[t] < w["P"]:
        return dict(w, initial=d * (w["F"] - 1), target=d * w["P"])
    return None


def enter(q: dict[str, Any], o: int, e: int) -> dict[str, Any] | None:
    d = q["d"]
    if all(q["F"] - 1 < d * x < q["P"] for x in (o, e)):
        return {
            "stop": q["initial"],
            "active": False,
            "tp": q["target"] if q["mode"] == "fixed" else None,
        }
    return None


def manage(b: list[Bar], p: dict[str, Any]) -> None:
    if p["mode"] == "fixed":
        return
    d = p["d"]
    t = len(b) - 1
    _, l, c = view(b, d)
    fresh = t - 2 >= p["entry"] and turn(l, t - 2, -1)
    if fresh:
        p["swing"] = t - 2
        p["proposed"] = l[t - 2] - 1
    just_on = not p["active"] and c[t] > p["P"]
    if just_on:
        p["active"] = True
    if p["active"] and (fresh or just_on) and "proposed" in p:
        z = p["proposed"]
        if d * p["stop"] < z < c[t]:
            p["stop"] = d * z
