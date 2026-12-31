"""市场级基础接口：账户、偏好、快照、事件（F03/F04）。"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ...config import get_settings
from ...deps import (
    AuthContext,
    MarketContext,
    get_db,
    get_market_context,
    require_auth,
    require_csrf,
    require_permission,
)
from ...errors import AppError
from ...events import audit, emit_event, event_to_dict, events_after, latest_event_id
from ...models import Account, UserPreference

router = APIRouter(prefix="/api/v1/markets/{market}", tags=["market"])


class AccountOut(BaseModel):
    id: str
    market: str
    name: str
    kind: str
    environment: str
    currency: str
    status: str
    paused: bool
    pause_reason: str | None
    initial_cash: str
    version: int
    limits_version: int


def account_out(a: Account) -> AccountOut:
    return AccountOut(
        id=a.id,
        market=a.market,
        name=a.name,
        kind=a.kind,
        environment=a.environment,
        currency=a.currency,
        status=a.status,
        paused=a.paused,
        pause_reason=a.pause_reason,
        initial_cash=str(a.initial_cash),
        version=a.version,
        limits_version=a.limits_version,
    )


def authorized_accounts(db: Session, auth: AuthContext, market: str) -> list[Account]:
    stmt = select(Account).where(Account.market == market).order_by(Account.created_at)
    accounts = list(db.execute(stmt).scalars())
    allowed = set(auth.user.account_ids or [])
    return [a for a in accounts if a.id in allowed or auth.user.role == "admin"]


@router.get("/accounts", response_model=list[AccountOut])
def list_accounts(
    market: str,
    auth: AuthContext = Depends(require_auth),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> list[AccountOut]:
    return [account_out(a) for a in authorized_accounts(db, auth, market)]


class PreferencePayload(BaseModel):
    payload: dict[str, Any] = Field(default_factory=dict)


@router.get("/preferences")
def get_preferences(
    market: str,
    auth: AuthContext = Depends(require_auth),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    pref = db.execute(
        select(UserPreference).where(UserPreference.user_id == auth.user.id, UserPreference.market == market)
    ).scalar_one_or_none()
    if pref is None:
        return {"market": market, "payload": {}, "version": 0}
    return {"market": market, "payload": pref.payload, "version": pref.version}


@router.put("/preferences")
def put_preferences(
    market: str,
    body: PreferencePayload,
    auth: AuthContext = Depends(require_csrf),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    pref = db.execute(
        select(UserPreference).where(UserPreference.user_id == auth.user.id, UserPreference.market == market)
    ).scalar_one_or_none()
    if pref is None:
        pref = UserPreference(user_id=auth.user.id, market=market, payload=body.payload, version=1)
        db.add(pref)
    else:
        pref.payload = body.payload
        pref.version += 1
    db.flush()
    return {"market": market, "payload": pref.payload, "version": pref.version}


@router.get("/snapshot")
def snapshot(
    market: str,
    auth: AuthContext = Depends(require_auth),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """返回获授权资源的快照与事件游标。"""
    accounts = [account_out(a).model_dump() for a in authorized_accounts(db, auth, market)]
    cursor = latest_event_id(db, market=market, environment=ctx.environment, account_id=ctx.account_id)
    return {
        "market": market,
        "environment": ctx.environment,
        "as_of": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "cursor": str(cursor),
        "accounts": accounts,
        "resources": {},
    }


@router.get("/events")
async def events_stream(
    market: str,
    request: Request,
    after: str | None = Query(default=None, description="上次收到的事件 ID"),
    once: bool = Query(default=False, description="仅返回当前可用事件，用于测试"),
    auth: AuthContext = Depends(require_auth),
    ctx: MarketContext = Depends(get_market_context),
) -> Any:
    """SSE 事件流：按授权范围过滤，支持游标续传与心跳。"""
    settings = get_settings()
    try:
        after_id = int(after) if after else latest_event_id(get_db().__next__(), market=market, environment=ctx.environment, account_id=ctx.account_id)
    except Exception:
        after_id = 0

    def _collect(since: int) -> list[dict[str, Any]]:
        from ...db import get_sessionmaker

        db = get_sessionmaker()()
        try:
            rows = events_after(
                db,
                after_id=since,
                market=market,
                environment=ctx.environment,
                account_id=ctx.account_id,
                user_id=auth.user.id,
            )
            return [event_to_dict(e) for e in rows]
        finally:
            db.close()

    if once:
        rows = _collect(after_id)
        return {"items": rows, "cursor": str(rows[-1]["id"]) if rows else str(after_id)}

    async def generator():
        last = after_id
        yield ": connected\n\n"
        idle = 0
        while True:
            if await request.is_disconnected():
                break
            rows = _collect(last)
            for row in rows:
                last = int(row["id"])
                yield f"id: {last}\nevent: {row['type']}\ndata: {json.dumps(row, ensure_ascii=False)}\n\n"
            if not rows:
                idle += 1
                if idle % 20 == 0:
                    yield ": heartbeat\n\n"
                await asyncio.sleep(0.5)
            else:
                idle = 0

    return StreamingResponse(
        generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
