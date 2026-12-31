"""风险预算预览与决策风控证据（F17）。"""
from __future__ import annotations

from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from ...deps import AuthContext, MarketContext, get_market_context, require_permission
from ...portfolio.risk import RiskPreviewRequest, preview_risk

router = APIRouter(prefix="/api/v1/markets/{market}", tags=["risk"])


class RiskPreviewBody(BaseModel):
    budget: str = "1000"
    entry_price: str
    stop_price: str
    lot_size: str = "1"
    fee_rate: str = "0"
    min_fee: str = "0"
    slippage_per_unit: str = "0"
    account_risk_used: str = "0"
    account_risk_limit: str | None = None
    group_risk_used: str = "0"
    group_risk_limit: str | None = None
    max_concentration: str | None = None
    available_cash: str | None = None
    contract_multiplier: str = "1"


@router.post("/risk/preview")
def risk_preview(
    market: str,
    body: RiskPreviewBody,
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
) -> dict[str, Any]:
    req = RiskPreviewRequest(
        budget=Decimal(body.budget),
        entry_price=Decimal(body.entry_price),
        stop_price=Decimal(body.stop_price),
        lot_size=Decimal(body.lot_size),
        fee_rate=Decimal(body.fee_rate),
        min_fee=Decimal(body.min_fee),
        slippage_per_unit=Decimal(body.slippage_per_unit),
        account_risk_used=Decimal(body.account_risk_used),
        account_risk_limit=Decimal(body.account_risk_limit) if body.account_risk_limit is not None else None,
        group_risk_used=Decimal(body.group_risk_used),
        group_risk_limit=Decimal(body.group_risk_limit) if body.group_risk_limit is not None else None,
        max_concentration=Decimal(body.max_concentration) if body.max_concentration is not None else None,
        available_cash=Decimal(body.available_cash) if body.available_cash is not None else None,
        contract_multiplier=Decimal(body.contract_multiplier),
    )
    res = preview_risk(req)
    return {
        "quantity": str(res.quantity),
        "unit_risk": str(res.unit_risk),
        "total_risk": str(res.total_risk),
        "estimated_fee": str(res.estimated_fee),
        "reason": res.reason,
        "formula": res.formula,
        "notice": "预览无下单效力",
    }
