"""市场适配：A 股与虚拟币现货的规则、成本与账本约束（F18/F19）。"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import ROUND_DOWN, Decimal
from typing import Any
from zoneinfo import ZoneInfo

SHANGHAI = ZoneInfo("Asia/Shanghai")
UTC = timezone.utc

# A 股 60 分钟收盘点（北京时间）
CN_INTRADAY_CLOSE_TIMES = [time(10, 30), time(11, 30), time(14, 0), time(15, 0)]
# 2024–2026 年主要节假日（简化样例，真实接入时替换为交易所日历）
CN_HOLIDAYS: set[date] = {
    date(2024, 1, 1), date(2024, 2, 9), date(2024, 2, 10), date(2024, 2, 11), date(2024, 2, 12),
    date(2024, 2, 13), date(2024, 2, 14), date(2024, 2, 15), date(2024, 2, 16), date(2024, 4, 4),
    date(2024, 4, 5), date(2024, 5, 1), date(2024, 5, 2), date(2024, 5, 3), date(2024, 6, 10),
    date(2024, 9, 16), date(2024, 9, 17), date(2024, 10, 1), date(2024, 10, 2), date(2024, 10, 3),
    date(2024, 10, 4), date(2024, 10, 7), date(2025, 1, 1), date(2025, 1, 28), date(2025, 1, 29),
    date(2025, 1, 30), date(2025, 1, 31), date(2025, 2, 3), date(2025, 2, 4), date(2025, 4, 4),
    date(2025, 5, 1), date(2025, 5, 2), date(2025, 5, 5), date(2025, 6, 2), date(2025, 10, 1),
    date(2025, 10, 2), date(2025, 10, 3), date(2025, 10, 6), date(2025, 10, 7), date(2025, 10, 8),
    date(2026, 1, 1), date(2026, 1, 2),
}


@dataclass
class InstrumentRules:
    market: str
    price_tick: Decimal
    quantity_step: Decimal
    min_notional: Decimal
    fee_rate: Decimal
    min_fee: Decimal
    fee_asset: str  # QUOTE / BASE
    t_plus_one: bool
    limit_up_pct: Decimal | None
    limit_down_pct: Decimal | None
    short_allowed: bool = False

    def price_limit_up(self, prev_close: Decimal) -> Decimal | None:
        if self.limit_up_pct is None:
            return None
        raw = prev_close * (Decimal(1) + self.limit_up_pct)
        return (raw / self.price_tick).to_integral_value(rounding="ROUND_HALF_UP") * self.price_tick

    def price_limit_down(self, prev_close: Decimal) -> Decimal | None:
        if self.limit_down_pct is None:
            return None
        raw = prev_close * (Decimal(1) - self.limit_down_pct)
        return (raw / self.price_tick).to_integral_value(rounding="ROUND_HALF_UP") * self.price_tick


def rules_for(instrument_rules: dict[str, Any], market: str, price_tick: Decimal = Decimal("0.01"), quantity_step: Decimal = Decimal("1"), min_notional: Decimal = Decimal("0")) -> InstrumentRules:
    if market == "cn":
        return InstrumentRules(
            market=market,
            price_tick=price_tick,
            quantity_step=quantity_step or Decimal("100"),
            min_notional=min_notional,
            fee_rate=Decimal(str(instrument_rules.get("fee_rate", "0.0003"))),
            min_fee=Decimal(str(instrument_rules.get("min_fee", "5"))),
            fee_asset="QUOTE",
            t_plus_one=True,
            limit_up_pct=Decimal(str(instrument_rules.get("limit_up_pct", "0.10"))),
            limit_down_pct=Decimal(str(instrument_rules.get("limit_down_pct", "0.10"))),
        )
    return InstrumentRules(
        market=market,
        price_tick=price_tick,
        quantity_step=quantity_step or Decimal("0.0001"),
        min_notional=min_notional or Decimal("10"),
        fee_rate=Decimal(str(instrument_rules.get("taker_fee", "0.001"))),
        min_fee=Decimal(str(instrument_rules.get("min_fee", "0"))),
        fee_asset=str(instrument_rules.get("fee_asset", "BASE")),
        t_plus_one=False,
        limit_up_pct=None,
        limit_down_pct=None,
    )


def trading_day_cn(dt: datetime) -> date:
    return dt.astimezone(SHANGHAI).date()


def is_cn_trading_day(d: date) -> bool:
    return d.weekday() < 5 and d not in CN_HOLIDAYS


def next_cn_trading_day(d: date) -> date:
    nxt = d + timedelta(days=1)
    while not is_cn_trading_day(nxt):
        nxt += timedelta(days=1)
    return nxt


def is_cn_trading_time(dt: datetime) -> bool:
    local = dt.astimezone(SHANGHAI)
    if not is_cn_trading_day(local.date()):
        return False
    t = local.time()
    return (time(9, 30) <= t <= time(11, 30)) or (time(13, 0) <= t <= time(15, 0))


def cn_bar_close_points(day: date) -> list[datetime]:
    """A 股 60 分钟 K 线的收盘时点（北京时间转 UTC）。"""
    return [datetime.combine(day, t, tzinfo=SHANGHAI).astimezone(UTC) for t in CN_INTRADAY_CLOSE_TIMES]


def next_cn_execution_window(dt: datetime) -> datetime:
    """11:30 的信号最早在下午窗口执行，15:00 的信号等待下一交易日。"""
    local = dt.astimezone(SHANGHAI)
    t = local.time()
    if t <= time(11, 30):
        return datetime.combine(local.date(), time(13, 0), tzinfo=SHANGHAI).astimezone(UTC)
    nxt = next_cn_trading_day(local.date())
    return datetime.combine(nxt, time(9, 30), tzinfo=SHANGHAI).astimezone(UTC)


def crypto_bar_close_points(day: date) -> list[datetime]:
    """虚拟币 4H 收盘点：UTC 00/04/08/12/16/20。"""
    return [datetime.combine(day, time(h, 0), tzinfo=UTC) for h in (0, 4, 8, 12, 16, 20)]


def cryptotrading_day(dt: datetime) -> date:
    return dt.astimezone(UTC).date()


@dataclass
class Lot:
    quantity: Decimal
    acquired_at: datetime
    sellable_from: datetime  # T+1 解锁时间；现货为 acquired_at
    price: Decimal
    remaining: Decimal

    def sellable(self, at: datetime) -> Decimal:
        if at >= self.sellable_from:
            return self.remaining
        return Decimal(0)


def create_lot(market: str, quantity: Decimal, acquired_at: datetime, price: Decimal) -> Lot:
    if market == "cn":
        day = trading_day_cn(acquired_at)
        unlock_day = next_cn_trading_day(day)
        sellable_from = datetime.combine(unlock_day, time(9, 30), tzinfo=SHANGHAI).astimezone(UTC)
    else:
        sellable_from = acquired_at
    return Lot(quantity=quantity, acquired_at=acquired_at, sellable_from=sellable_from, price=price, remaining=quantity)


def sellable_quantity(lots: list[Lot], at: datetime) -> Decimal:
    return sum((lot.sellable(at) for lot in lots), Decimal(0))


def consume_lots(lots: list[Lot], quantity: Decimal, at: datetime) -> tuple[Decimal, Decimal]:
    """按先进先出卖出可卖批次，返回 (实际卖出量, 成本)。"""
    remaining = quantity
    cost = Decimal(0)
    sold = Decimal(0)
    for lot in lots:
        if remaining <= 0:
            break
        avail = lot.sellable(at)
        take = min(avail, remaining)
        if take > 0:
            lot.remaining -= take
            remaining -= take
            sold += take
            cost += take * lot.price
    return sold, cost


def can_sell(lots: list[Lot], quantity: Decimal, at: datetime) -> tuple[bool, str | None]:
    available = sellable_quantity(lots, at)
    if available >= quantity:
        return True, None
    if any(lot.remaining > 0 for lot in lots) and available < quantity:
        return False, "T_PLUS_ONE"
    return False, "NO_LIQUIDITY"


def apply_corporate_action(lots: list[Lot], factor: Decimal, cash_dividend: Decimal = Decimal(0)) -> tuple[list[Lot], Decimal]:
    """除权除息：数量按因子放大、成本价相应调整，股息计入现金。"""
    total_qty = sum((lot.remaining for lot in lots), Decimal(0))
    new_lots = [
        Lot(
            quantity=lot.remaining * factor,
            acquired_at=lot.acquired_at,
            sellable_from=lot.sellable_from,
            price=lot.price / factor if factor > 0 else lot.price,
            remaining=lot.remaining * factor,
        )
        for lot in lots
        if lot.remaining > 0
    ]
    return new_lots, total_qty * cash_dividend


def split_fee(amount: Decimal, rules: InstrumentRules) -> tuple[Decimal, str]:
    fee = max(rules.min_fee, amount * rules.fee_rate)
    return fee, rules.fee_asset


def check_limit_price(price: Decimal, prev_close: Decimal, direction: str, rules: InstrumentRules) -> bool:
    if rules.market != "cn":
        return True
    if direction == "BUY":
        up = rules.price_limit_up(prev_close)
        return up is None or price <= up
    down = rules.price_limit_down(prev_close)
    return down is None or price >= down
