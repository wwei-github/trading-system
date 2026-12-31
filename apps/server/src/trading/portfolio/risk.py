"""风险预算与批次分配（06 号文档 6.1 / F17）。金额用 Decimal，数量按步长向下取整。"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_DOWN, ROUND_UP, Decimal, localcontext


@dataclass
class RiskLimits:
    max_account_risk: Decimal
    max_single_risk: Decimal
    max_group_risk: Decimal | None = None
    max_concentration: Decimal | None = None
    lot_size: Decimal = Decimal("1")
    price_tick: Decimal = Decimal("0.01")
    fee_rate: Decimal = Decimal("0")
    min_fee: Decimal = Decimal("0")
    slippage_per_unit: Decimal = Decimal("0")


@dataclass
class RiskPreviewRequest:
    budget: Decimal
    entry_price: Decimal
    stop_price: Decimal
    lot_size: Decimal = Decimal("1")
    fee_rate: Decimal = Decimal("0")
    min_fee: Decimal = Decimal("0")
    slippage_per_unit: Decimal = Decimal("0")
    account_risk_used: Decimal = Decimal("0")
    account_risk_limit: Decimal | None = None
    group_risk_used: Decimal = Decimal("0")
    group_risk_limit: Decimal | None = None
    max_concentration: Decimal | None = None
    available_cash: Decimal | None = None
    contract_multiplier: Decimal = Decimal("1")


@dataclass
class RiskPreviewResult:
    quantity: Decimal
    unit_risk: Decimal
    total_risk: Decimal
    estimated_fee: Decimal
    reason: str | None
    formula: dict[str, str]


def _ceil_to_tick(value: Decimal, tick: Decimal) -> Decimal:
    with localcontext() as ctx:
        ctx.prec = 34
        return (value / tick).to_integral_value(rounding=ROUND_UP) * tick


def preview_risk(req: RiskPreviewRequest) -> RiskPreviewResult:
    """按 06 号文档公式计算计划数量。"""
    with localcontext() as ctx:
        ctx.prec = 34
        unit_price_risk = abs(req.entry_price - req.stop_price) * req.contract_multiplier
        unit_risk = unit_price_risk + req.slippage_per_unit + req.entry_price * req.fee_rate * req.contract_multiplier
        if unit_risk <= 0:
            return RiskPreviewResult(Decimal(0), unit_risk, Decimal(0), Decimal(0), "INVALID_STOP", {})
        remaining = req.account_risk_limit - req.account_risk_used if req.account_risk_limit is not None else req.budget
        available = min(req.budget, remaining)
        if req.group_risk_limit is not None:
            available = min(available, req.group_risk_limit - req.group_risk_used)
        if available <= 0:
            return RiskPreviewResult(Decimal(0), unit_risk, Decimal(0), Decimal(0), "BUDGET_EXCEEDED", {})
        qty = available / unit_risk
        if req.max_concentration is not None and req.available_cash is not None and req.entry_price > 0:
            cap = (req.available_cash * req.max_concentration) / (req.entry_price * req.contract_multiplier)
            qty = min(qty, cap)
        if req.available_cash is not None and req.entry_price > 0:
            qty = min(qty, req.available_cash / (req.entry_price * req.contract_multiplier))
        qty = (qty / req.lot_size).to_integral_value(rounding=ROUND_DOWN) * req.lot_size
        if qty <= 0:
            return RiskPreviewResult(Decimal(0), unit_risk, Decimal(0), Decimal(0), "QUANTITY_TOO_SMALL", {})
        # 取整后按完整费用函数复算（最低佣金等非线性成本），费用过高则继续缩量
        while qty > 0:
            fee = max(req.min_fee, req.entry_price * qty * req.contract_multiplier * req.fee_rate)
            if req.available_cash is None or req.entry_price * qty * req.contract_multiplier + fee <= req.available_cash:
                break
            qty -= req.lot_size
        if qty <= 0:
            return RiskPreviewResult(Decimal(0), unit_risk, Decimal(0), Decimal(0), "QUANTITY_TOO_SMALL", {})
        total_risk = unit_risk * qty
        if req.group_risk_limit is not None and req.group_risk_used + total_risk > req.group_risk_limit:
            return RiskPreviewResult(Decimal(0), unit_risk, Decimal(0), Decimal(0), "BATCH_LIMIT", {})
        return RiskPreviewResult(
            quantity=qty,
            unit_risk=unit_risk,
            total_risk=total_risk,
            estimated_fee=fee,
            reason=None,
            formula={
                "unit_risk": str(unit_risk),
                "available_budget": str(available),
                "lot_size": str(req.lot_size),
            },
        )


def batch_check(plans: list[RiskPreviewResult], group_limit: Decimal | None) -> str | None:
    """整批合计超额则整批拒绝 BATCH_LIMIT，不逐个递补。"""
    if group_limit is None:
        return None
    total = sum((p.total_risk for p in plans), Decimal(0))
    if total > group_limit:
        return "BATCH_LIMIT"
    return None


def allocate_batch(requests: list[RiskPreviewRequest], group_limit: Decimal | None) -> tuple[list[RiskPreviewResult], str | None]:
    results = [preview_risk(r) for r in requests]
    if any(r.reason for r in results):
        first_reason = next(r.reason for r in results if r.reason)
        return results, first_reason
    reason = batch_check(results, group_limit)
    if reason:
        return [RiskPreviewResult(Decimal(0), r.unit_risk, Decimal(0), Decimal(0), reason, r.formula) for r in results], reason
    return results, None


def round_price(value: Decimal, tick: Decimal, direction: str = "nearest") -> Decimal:
    with localcontext() as ctx:
        ctx.prec = 34
        if direction == "up":
            return (value / tick).to_integral_value(rounding=ROUND_UP) * tick
        if direction == "down":
            return (value / tick).to_integral_value(rounding=ROUND_DOWN) * tick
        return (value / tick).to_integral_value() * tick
