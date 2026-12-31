"""自选、最近浏览与市场级偏好（F33）。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ...deps import AuthContext, MarketContext, get_db, get_market_context, require_csrf, require_permission
from ...events import audit
from ...services import watchlists as svc

router = APIRouter(prefix="/api/v1/markets/{market}", tags=["watchlists"])


class WatchlistCreate(BaseModel):
    name: str | None = None
    items: list[Any] = Field(default_factory=list)


class WatchlistUpdate(BaseModel):
    name: str | None = None
    items: list[Any] | None = None
    version: int | None = None


class RecentViewRequest(BaseModel):
    instrument_id: str


class PreferencePayload(BaseModel):
    payload: dict[str, Any] = Field(default_factory=dict)


@router.get("/watchlists")
def list_watchlists(
    market: str,
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return {"items": svc.list_watchlists(db, user_id=auth.user.id, market=market), "next_cursor": None}


@router.post("/watchlists")
def create_watchlist(
    market: str,
    payload: WatchlistCreate,
    request: Request,
    auth: AuthContext = Depends(require_csrf),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    wl = svc.create_watchlist(db, user_id=auth.user.id, market=market, payload=payload.model_dump())
    audit(db, actor_id=auth.user.id, actor_name=auth.user.username, action="watchlist.created", resource_type="watchlist", resource_id=wl["id"], market=market, request_id=getattr(request.state, "request_id", ""), after={"name": wl["name"], "count": wl["count"]})
    return wl


@router.get("/watchlists/{watchlist_id}")
def get_watchlist(
    market: str,
    watchlist_id: str,
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    wl = svc.get_watchlist(db, user_id=auth.user.id, market=market, watchlist_id=watchlist_id)
    from ...services.watchlists import _watchlist_out

    return _watchlist_out(db, market, wl)


@router.put("/watchlists/{watchlist_id}")
def update_watchlist(
    market: str,
    watchlist_id: str,
    payload: WatchlistUpdate,
    request: Request,
    auth: AuthContext = Depends(require_csrf),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    wl = svc.update_watchlist(db, user_id=auth.user.id, market=market, watchlist_id=watchlist_id, payload=payload.model_dump(exclude_none=True))
    audit(db, actor_id=auth.user.id, actor_name=auth.user.username, action="watchlist.updated", resource_type="watchlist", resource_id=wl["id"], market=market, request_id=getattr(request.state, "request_id", ""), after={"name": wl["name"], "count": wl["count"], "version": wl["version"]})
    return wl


@router.delete("/watchlists/{watchlist_id}")
def delete_watchlist(
    market: str,
    watchlist_id: str,
    request: Request,
    auth: AuthContext = Depends(require_csrf),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    res = svc.delete_watchlist(db, user_id=auth.user.id, market=market, watchlist_id=watchlist_id)
    audit(db, actor_id=auth.user.id, actor_name=auth.user.username, action="watchlist.deleted", resource_type="watchlist", resource_id=watchlist_id, market=market, request_id=getattr(request.state, "request_id", ""))
    return res


@router.get("/recent-views")
def list_recent_views(
    market: str,
    limit: int = 20,
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    limit = max(1, min(limit, 50))
    return {"items": svc.list_recent_views(db, user_id=auth.user.id, market=market, limit=limit), "next_cursor": None}


@router.post("/recent-views")
def record_recent_view(
    market: str,
    payload: RecentViewRequest,
    auth: AuthContext = Depends(require_csrf),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return svc.record_recent_view(db, user_id=auth.user.id, market=market, instrument_ref=payload.instrument_id)


@router.delete("/recent-views")
def clear_recent_views(
    market: str,
    auth: AuthContext = Depends(require_csrf),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return svc.clear_recent_views(db, user_id=auth.user.id, market=market)


@router.get("/preferences")
def get_preferences(
    market: str,
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return svc.get_preferences(db, user_id=auth.user.id, market=market)


@router.put("/preferences")
def put_preferences(
    market: str,
    body: PreferencePayload,
    auth: AuthContext = Depends(require_csrf),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return svc.put_preferences(db, user_id=auth.user.id, market=market, payload=body.payload)
