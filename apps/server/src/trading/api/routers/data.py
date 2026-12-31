"""标的、标的池、导入、快照、行情与指标接口（F05–F08）。"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ...deps import (
    AuthContext,
    MarketContext,
    check_idempotency,
    get_db,
    get_market_context,
    replay_response,
    require_csrf,
    require_permission,
    save_idempotency,
)
from ...errors import AppError
from ...events import audit, emit_event
from ...models import DatasetManifest, ImportJob, Universe
from ...sample_data import TEMPLATE_COLUMNS, sample_csv_text
from ...services import imports as import_service
from ...services import instruments as instrument_service
from ...services.market_data import bar_out, dataset_or_404, indicators_for, instrument_or_404, load_bars

router = APIRouter(prefix="/api/v1/markets/{market}", tags=["data"])


def _inst_out(inst) -> dict[str, Any]:
    return {
        "id": inst.id,
        "market": inst.market,
        "venue": inst.venue,
        "symbol": inst.symbol,
        "name": inst.name,
        "product": inst.product,
        "quote_currency": inst.quote_currency,
        "base_currency": inst.base_currency,
        "price_tick": str(inst.price_tick),
        "quantity_step": str(inst.quantity_step),
        "min_notional": str(inst.min_notional),
        "status": inst.status,
        "aliases": inst.aliases,
        "rules": inst.rules,
        "listed_at": inst.listed_at.isoformat() if inst.listed_at else None,
        "delisted_at": inst.delisted_at.isoformat() if inst.delisted_at else None,
    }


@router.get("/instruments")
def list_instruments(
    market: str,
    query: str | None = None,
    status: str | None = None,
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    instrument_service.seed_instruments(db, market)
    db.commit()
    rows = instrument_service.search_instruments(db, market, query, status)
    return {"items": [_inst_out(i) for i in rows], "next_cursor": None, "as_of": datetime.now(timezone.utc).isoformat()}


@router.get("/universes")
def list_universes(
    market: str,
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    instrument_service.ensure_default_universes(db, market)
    db.commit()
    rows = list(db.execute(select(Universe).where(Universe.market == market)).scalars())
    return {
        "items": [
            {"id": u.id, "market": u.market, "name": u.name, "description": u.description}
            for u in rows
        ],
        "next_cursor": None,
    }


@router.get("/universes/{universe_id}/members")
def list_universe_members(
    market: str,
    universe_id: str,
    as_of: datetime | None = Query(default=None),
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    uni = db.get(Universe, universe_id)
    if uni is None or uni.market != market:
        raise AppError(404, "NOT_FOUND", "标的池不存在")
    members = instrument_service.universe_members(db, uni, as_of)
    return {
        "items": [
            {**_inst_out(inst), "valid_from": m.valid_from.isoformat(), "valid_to": m.valid_to.isoformat() if m.valid_to else None}
            for inst, m in members
        ],
        "as_of": as_of.isoformat() if as_of else None,
        "next_cursor": None,
    }


@router.get("/imports/template")
def import_template(
    market: str,
    timeframe: str = "1d",
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
) -> PlainTextResponse:
    return PlainTextResponse(sample_csv_text(market, timeframe=timeframe, count=260), media_type="text/csv; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="sample-{market}-{timeframe}.csv"'})


@router.post("/imports")
async def create_import(
    market: str,
    request: Request,
    file: UploadFile = File(...),
    timeframe: str = Form("1d"),
    timezone_name: str = Form("UTC"),
    source: str = Form("upload"),
    auth: AuthContext = Depends(require_csrf),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from ...security import has_permission

    if not has_permission(auth.user.role, "import_data"):
        raise AppError(403, "FORBIDDEN", "没有导入数据的权限")
    if timeframe not in ("1d", "4h", "1h", "60m", "15m"):
        raise AppError(422, "INVALID_TIMEFRAME", "不支持的周期", {"timeframe": timeframe})
    content = await file.read()
    job = import_service.create_import(
        db,
        market=market,
        filename=file.filename or "upload.csv",
        content=content,
        timeframe=timeframe,
        timezone_name=timezone_name,
        source=source,
        user_id=auth.user.id,
    )
    audit(db, actor_id=auth.user.id, actor_name=auth.user.username, action="import.created", resource_type="import", resource_id=job.id, market=market, request_id=getattr(request.state, "request_id", ""), after={"filename": job.filename, "status": job.status})
    emit_event(db, event_type="import.changed", market=market, resource_id=job.id, payload={"status": job.status}, user_id=auth.user.id)
    return _import_out(job)


def _import_out(job: ImportJob) -> dict[str, Any]:
    return {
        "id": job.id,
        "market": job.market,
        "filename": job.filename,
        "status": job.status,
        "source": job.source,
        "timeframe": job.timeframe,
        "timezone": job.timezone_name,
        "total_rows": job.total_rows,
        "valid_rows": job.valid_rows,
        "error_count": job.error_count,
        "instruments": job.instruments,
        "preview": job.preview[:5],
        "published_dataset_id": job.published_dataset_id,
        "created_at": job.created_at.isoformat(),
    }


@router.get("/imports/{import_id}")
def get_import(
    market: str,
    import_id: str,
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    job = db.get(ImportJob, import_id)
    if job is None or job.market != market:
        raise AppError(404, "NOT_FOUND", "导入任务不存在")
    return _import_out(job)


@router.get("/imports/{import_id}/errors")
def get_import_errors(
    market: str,
    import_id: str,
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    job = db.get(ImportJob, import_id)
    if job is None or job.market != market:
        raise AppError(404, "NOT_FOUND", "导入任务不存在")
    return {"import_id": job.id, "errors": job.errors, "error_count": job.error_count}


@router.post("/imports/{import_id}/publish")
def publish_import(
    market: str,
    import_id: str,
    request: Request,
    auth: AuthContext = Depends(require_csrf),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from ...security import has_permission

    if not has_permission(auth.user.role, "import_data"):
        raise AppError(403, "FORBIDDEN", "没有发布快照的权限")
    job = db.get(ImportJob, import_id)
    if job is None or job.market != market:
        raise AppError(404, "NOT_FOUND", "导入任务不存在")
    if job.status == "VALIDATION_FAILED":
        raise AppError(422, "VALIDATION_FAILED", "导入未通过校验，不能发布", {"error_count": job.error_count})
    manifest = import_service.publish_import(db, job)
    audit(db, actor_id=auth.user.id, actor_name=auth.user.username, action="dataset.published", resource_type="dataset", resource_id=manifest.id, market=market, request_id=getattr(request.state, "request_id", ""), after={"import_id": job.id, "row_count": manifest.row_count})
    emit_event(db, event_type="dataset.published", market=market, resource_id=manifest.id, payload={"import_id": job.id}, user_id=auth.user.id)
    return _dataset_out(manifest)


def _dataset_out(ds: DatasetManifest) -> dict[str, Any]:
    return {
        "id": ds.id,
        "market": ds.market,
        "name": ds.name,
        "timeframe": ds.timeframe,
        "timeframes": ds.timeframes,
        "timezone": ds.timezone_name,
        "source": ds.source,
        "row_count": ds.row_count,
        "checksum": ds.checksum,
        "start_at": ds.start_at.isoformat() if ds.start_at else None,
        "end_at": ds.end_at.isoformat() if ds.end_at else None,
        "instruments": ds.instruments,
        "revision": ds.revision,
        "parent_dataset_id": ds.parent_dataset_id,
        "status": ds.status,
        "import_id": ds.import_id,
        "created_at": ds.created_at.isoformat(),
    }


@router.get("/datasets")
def list_datasets(
    market: str,
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    rows = list(db.execute(select(DatasetManifest).where(DatasetManifest.market == market).order_by(DatasetManifest.created_at.desc())).scalars())
    return {"items": [_dataset_out(d) for d in rows], "next_cursor": None}


@router.get("/datasets/{dataset_id}")
def get_dataset(
    market: str,
    dataset_id: str,
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    ds = dataset_or_404(db, market, dataset_id)
    return _dataset_out(ds)


@router.get("/bars")
def get_bars(
    market: str,
    dataset_id: str = Query(...),
    instrument_id: str = Query(...),
    timeframe: str = Query("1d"),
    start_at: datetime | None = Query(default=None),
    end_at: datetime | None = Query(default=None),
    limit: int = Query(2000, le=20000),
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    dataset_or_404(db, market, dataset_id)
    inst = instrument_or_404(db, market, instrument_id)
    rows = load_bars(db, dataset_id=dataset_id, instrument_id=inst.id, timeframe=timeframe, start_at=start_at, end_at=end_at)
    items = [bar_out(b) for b in rows[:limit]]
    return {"items": items, "next_cursor": str(rows[limit].close_at.isoformat()) if len(rows) > limit else None, "timezone": "UTC", "as_of": datetime.now(timezone.utc).isoformat()}


@router.get("/indicators")
def get_indicators(
    market: str,
    dataset_id: str = Query(...),
    instrument_id: str = Query(...),
    timeframe: str = Query("1d"),
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    dataset_or_404(db, market, dataset_id)
    inst = instrument_or_404(db, market, instrument_id)
    rows = load_bars(db, dataset_id=dataset_id, instrument_id=inst.id, timeframe=timeframe)
    items = indicators_for(rows, slow_timeframe=timeframe, fast_timeframe=timeframe)
    return {"items": items, "timeframe": timeframe, "instrument_id": inst.id, "as_of": datetime.now(timezone.utc).isoformat()}


@router.get("/instruments/{instrument_id}/rules")
def get_instrument_rules(
    market: str,
    instrument_id: str,
    auth: AuthContext = Depends(require_permission("view")),
    ctx: MarketContext = Depends(get_market_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    inst = instrument_or_404(db, market, instrument_id)
    return {"instrument_id": inst.id, "market": inst.market, "rules": inst.rules, "price_tick": str(inst.price_tick), "quantity_step": str(inst.quantity_step), "min_notional": str(inst.min_notional)}
