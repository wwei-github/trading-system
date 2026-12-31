"""组合裁决：B 环境许可、冲突矩阵与归属规则（06 号文档第 5 节）。"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from ..strategies.indicators import trend_direction


@dataclass
class RawSignal:
    strategy: str  # "A" | "B"
    direction: int  # +1 long, -1 short, 0 none
    confirmed: bool
    detail: dict[str, Any] = field(default_factory=dict)


@dataclass
class EnvironmentState:
    """B 的慢线环境状态，滞回阈值 0.35 / 0.20。"""

    state: str = "WAIT"  # WAIT | B_LONG | B_SHORT
    score: float | None = None
    efficiency: float | None = None
    direction: int = 0

    @property
    def allows_long(self) -> bool:
        return self.state == "B_LONG"

    @property
    def allows_short(self) -> bool:
        return self.state == "B_SHORT"


def efficiency(bars: list[tuple[int, int, int, int]], t: int) -> float | None:
    """最近 10 根慢线净位移 / 同期绝对变动之和，需要 t-10 起共 11 个收盘。"""
    if t < 10:
        return None
    closes = [bars[i][3] for i in range(t - 10, t + 1)]
    v = sum(abs(closes[i] - closes[i - 1]) for i in range(1, len(closes)))
    if v == 0:
        return None
    return (closes[-1] - closes[0]) / v


def update_environment(prev: EnvironmentState, bars: list[tuple[int, int, int, int]]) -> EnvironmentState:
    """在慢线定稿时更新 B 的环境许可。"""
    d = trend_direction(bars)
    t = len(bars) - 1
    e = efficiency(bars, t)
    score = d * e if (d and e is not None) else None
    if d == 0 or score is None:
        return EnvironmentState(state="WAIT", score=score, efficiency=e, direction=d)
    if score >= 0.35:
        state = "B_LONG" if d == 1 else "B_SHORT"
        return EnvironmentState(state=state, score=score, efficiency=e, direction=d)
    same_side = (prev.state == "B_LONG" and d == 1) or (prev.state == "B_SHORT" and d == -1)
    if same_side and score > 0.20:
        return EnvironmentState(state=prev.state, score=score, efficiency=e, direction=d)
    return EnvironmentState(state="WAIT", score=score, efficiency=e, direction=d)


@dataclass
class ArbitrationResult:
    selected: str | None
    stage: str
    reason_code: str
    regime: str
    raw_signals: list[dict[str, Any]]
    plan_strategy: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "selected_strategy": self.selected,
            "stage": self.stage,
            "reason_code": self.reason_code,
            "regime": self.regime,
            "raw_signals": self.raw_signals,
        }


def arbitrate(
    *,
    a: RawSignal | None,
    b: RawSignal | None,
    env: EnvironmentState,
    occupied: bool = False,
    short_allowed: bool = False,
) -> ArbitrationResult:
    """同一账户、标的、时刻只裁决一次。先看反向，再看许可，最后选 A 优先。"""
    raw = []
    if a is not None and a.confirmed and a.direction:
        raw.append({"strategy": "A", "direction": "LONG" if a.direction > 0 else "SHORT", "confirmed": True})
    if b is not None and b.confirmed and b.direction:
        raw.append({"strategy": "B", "direction": "LONG" if b.direction > 0 else "SHORT", "confirmed": True})
    regime = env.state
    a_on = a is not None and a.confirmed and a.direction != 0
    b_on = b is not None and b.confirmed and b.direction != 0
    a_dir = a.direction if a_on else 0
    b_dir = b.direction if b_on else 0

    if not a_on and not b_on:
        return ArbitrationResult(None, "STRATEGY", "NO_SIGNAL", regime, raw)
    if a_on and b_on and a_dir != b_dir:
        return ArbitrationResult(None, "ARBITRATION", "OPPOSITE", regime, raw)
    if occupied:
        return ArbitrationResult(None, "PORTFOLIO", "OCCUPIED", regime, raw)
    if a_on and b_on and a_dir == b_dir:
        return ArbitrationResult("A", "ARBITRATION", "A_PRIORITY", regime, raw, plan_strategy="A")
    if a_on:
        return ArbitrationResult("A", "STRATEGY", "A_BREAKOUT", regime, raw, plan_strategy="A")
    # only B
    if b_dir < 0 and not short_allowed:
        return ArbitrationResult(None, "PORTFOLIO", "LONG_ONLY", regime, raw)
    if (b_dir > 0 and not env.allows_long) or (b_dir < 0 and not env.allows_short):
        return ArbitrationResult(None, "STRATEGY", "B_NOT_ALLOWED", regime, raw)
    return ArbitrationResult("B", "STRATEGY", "B_RESUME", regime, raw, plan_strategy="B")


def decision_key(environment: str, account_id: str, instrument_id: str, close_at: datetime) -> str:
    return f"{environment}:{account_id}:{instrument_id}:{close_at.isoformat()}"
