"""策略配置与版本接口（F16）。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ...deps import AuthContext, MarketContext, get_db, get_market_context, require_csrf, require_permission
from ...errors import AppError
from ...events import audit
from ...services import strategy_versions as svc

router = APIRouter(prefix="/api/v1/markets/{market}", tags=["strategies"])


class VersionCreate(BaseModel):
    strategy: str
    name: str | None = None
    description: str = ""
    params: dict[str, Any] = Field(default_factory=dict)
    references: dict[str, str] | None = None


class VersionPatch(BaseModel):
    name: str | None = None
    description: str | None = None
    params: dict[str, Any] | None = None
    references: dict[str, str] | None = None


class FreezeRequest(BaseModel):
    checksum: str | None = None


@router.get("/strategies")
def list_strategies(
    market: str,
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
) -> dict[str, Any]:
    return svc.catalog()


@router.get("/strategy-versions")
def list_versions(
    market: str,
    strategy: str | None = None,
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return {"items": svc.list_versions(db, market, strategy), "next_cursor": None}


@router.post("/strategy-versions")
def create_version(
    market: str,
    payload: VersionCreate,
    request: Request,
    auth: AuthContext = Depends(require_permission("manage_strategy")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    data = payload.model_dump()
    if data.get("references") is None:
        data.pop("references", None)
    out = svc.create_version(db, market, data, auth.user.id)
    audit(db, actor_id=auth.user.id, actor_name=auth.user.username, action="strategy_version.created", resource_type="strategy_version", resource_id=out["id"], market=market, request_id=getattr(request.state, "request_id", ""), after={"strategy": out["strategy"], "name": out["name"]})
    return out


@router.patch("/strategy-versions/{version_id}")
def patch_version(
    market: str,
    version_id: str,
    payload: VersionPatch,
    request: Request,
    auth: AuthContext = Depends(require_permission("manage_strategy")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    data = {k: v for k, v in payload.model_dump().items() if v is not None}
    out = svc.update_draft(db, market, version_id, data)
    audit(db, actor_id=auth.user.id, actor_name=auth.user.username, action="strategy_version.updated", resource_type="strategy_version", resource_id=version_id, market=market, request_id=getattr(request.state, "request_id", ""))
    return out


@router.post("/strategy-versions/{version_id}/freeze")
def freeze_version(
    market: str,
    version_id: str,
    request: Request,
    payload: FreezeRequest | None = None,
    auth: AuthContext = Depends(require_permission("manage_strategy")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    out = svc.freeze_version(db, market, version_id, payload.model_dump() if payload else None)
    audit(db, actor_id=auth.user.id, actor_name=auth.user.username, action="strategy_version.frozen", resource_type="strategy_version", resource_id=version_id, market=market, request_id=getattr(request.state, "request_id", ""))
    return out
