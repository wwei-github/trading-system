"""对照实验与导出接口（F20–F22、F35）。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ...deps import AuthContext, MarketContext, get_db, get_market_context, require_csrf, require_permission
from ...errors import AppError
from ...events import audit, emit_event
from ...models import BacktestGroup, ExportJob
from ...services import exports as export_service
from ...services import groups as group_service

router = APIRouter(prefix="/api/v1/markets/{market}", tags=["groups"])


class GroupRequest(BaseModel):
    name: str | None = None
    dataset_id: str
    instrument_id: str | None = None
    universe_id: str | None = None
    timeframes: dict[str, str] | None = None
    start_at: str | None = None
    end_exclusive: str | None = None
    initial_cash: dict[str, str] | str | None = None
    fill_model: str = "NEXT_OPEN"
    seed: int = 42
    variants: list[dict[str, Any]] | None = None
    windows: list[dict[str, Any]] | None = None  # F35 样本外与成本敏感性
    cost_scenarios: list[dict[str, Any]] | None = None  # F35 成本情景


@router.post("/backtest-groups")
def create_group(
    market: str,
    payload: GroupRequest,
    request: Request,
    auth: AuthContext = Depends(require_permission("run_backtest")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    data = payload.model_dump()
    group = group_service.create_group(db, market=market, payload=data, user_id=auth.user.id)
    audit(db, actor_id=auth.user.id, actor_name=auth.user.username, action="backtest_group.created", resource_type="backtest_group", resource_id=group.id, market=market, request_id=getattr(request.state, "request_id", ""), after={"run_ids": group.run_ids, "fingerprint": (group.manifest or {}).get("request_fingerprint")})
    db.flush()
    return group_service.group_out(db, group)


def _parse(value: Any):
    if not value:
        return None
    from datetime import datetime, timezone

    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    text = str(value)
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


@router.get("/backtest-groups")
def list_groups(
    market: str,
    limit: int = 50,
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    rows = list(
        db.execute(
            select(BacktestGroup).where(BacktestGroup.market == market).order_by(BacktestGroup.created_at.desc()).limit(min(max(limit, 1), 200))
        ).scalars()
    )
    return {"items": [group_service.group_out(db, g) for g in rows], "next_cursor": None}


@router.get("/backtest-groups/{group_id}")
def get_group(
    market: str,
    group_id: str,
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    group = db.get(BacktestGroup, group_id)
    if group is None or group.market != market:
        raise AppError(404, "NOT_FOUND", "对照实验不存在")
    return group_service.group_out(db, group)


@router.get("/backtest-groups/{group_id}/comparison")
def group_comparison(
    market: str,
    group_id: str,
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    group = db.get(BacktestGroup, group_id)
    if group is None or group.market != market:
        raise AppError(404, "NOT_FOUND", "对照实验不存在")
    return group_service.comparison(db, group)


class ExportRequest(BaseModel):
    kind: str = "REPORT"
    run_id: str | None = None
    filters: dict[str, Any] = Field(default_factory=dict)


@router.post("/exports")
def create_export(
    market: str,
    payload: ExportRequest,
    request: Request,
    auth: AuthContext = Depends(require_permission("export")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    job = export_service.create_export(db, market=market, payload=payload.model_dump(), user_id=auth.user.id)
    export_service.process_export(db, job)
    audit(db, actor_id=auth.user.id, actor_name=auth.user.username, action="export.created", resource_type="export", resource_id=job.id, market=market, request_id=getattr(request.state, "request_id", ""), after={"kind": job.kind, "rows": job.row_count})
    emit_event(db, event_type="export.changed", market=market, resource_id=job.id, payload={"status": job.status}, user_id=auth.user.id)
    db.flush()
    return _export_out(job)


def _export_out(job: ExportJob) -> dict[str, Any]:
    return {
        "id": job.id,
        "market": job.market,
        "kind": job.kind,
        "run_id": job.run_id,
        "status": job.status,
        "row_count": job.row_count,
        "expires_at": job.expires_at.isoformat() if job.expires_at else None,
        "created_at": job.created_at.isoformat(),
        "owner_id": job.owner_id,
    }


@router.get("/exports")
def list_exports(
    market: str,
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    rows = list(db.execute(select(ExportJob).where(ExportJob.market == market).order_by(ExportJob.created_at.desc())).scalars())
    # 列表只显示当前权限允许的文件
    if auth.user.role != "admin":
        rows = [r for r in rows if r.owner_id == auth.user.id]
    return {"items": [_export_out(r) for r in rows], "next_cursor": None}


@router.get("/exports/{export_id}/file")
def download_export(
    market: str,
    export_id: str,
    request: Request,
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
):
    job = export_service.get_export_file(db, market=market, export_id=export_id, user_id=auth.user.id, role=auth.user.role)
    audit(db, actor_id=auth.user.id, actor_name=auth.user.username, action="export.downloaded", resource_type="export", resource_id=job.id, market=market, request_id=getattr(request.state, "request_id", ""))
    db.commit()
    return FileResponse(job.path, media_type="text/csv; charset=utf-8", filename=f"{job.id}.csv")
