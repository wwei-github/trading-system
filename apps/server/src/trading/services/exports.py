"""报告导出（F22）：UTF-8 CSV，公式注入防护，归属与有效期校验。"""
from __future__ import annotations

import csv
import io
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..errors import AppError
from ..models import Decision, ExportJob, Run, new_id, utcnow
from ..security import has_permission

DANGEROUS_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def sanitize_cell(value: Any) -> str:
    text = "" if value is None else str(value)
    if text.startswith(DANGEROUS_PREFIXES):
        return "'" + text
    return text


def create_export(db: Session, *, market: str, payload: dict[str, Any], user_id: str | None) -> ExportJob:
    kind = (payload.get("kind") or "REPORT").upper()
    if kind not in ("REPORT", "TRADES", "DECISIONS"):
        raise AppError(422, "INVALID_EXPORT_KIND", "未知导出类型")
    run_id = payload.get("run_id")
    if run_id:
        run = db.get(Run, run_id)
        if run is None or run.market != market:
            raise AppError(404, "NOT_FOUND", "回测不存在")
        if run.status != "SUCCEEDED":
            raise AppError(409, "REPORT_NOT_READY", "回测尚未完成，不能导出")
    job = ExportJob(
        id=new_id("exp"),
        market=market,
        kind=kind,
        run_id=run_id,
        status="QUEUED",
        filters=payload.get("filters") or {},
        owner_id=user_id,
        expires_at=utcnow() + timedelta(hours=24),
    )
    db.add(job)
    db.flush()
    return job


def process_export(db: Session, job: ExportJob) -> ExportJob:
    if job.status == "READY":
        return job
    settings = get_settings()
    out_dir = settings.data_dir / "exports" / job.market
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{job.id}.csv"
    rows: list[list[Any]] = []
    headers: list[str] = []
    if job.kind == "TRADES":
        run = db.get(Run, job.run_id) if job.run_id else None
        if run is None or run.result is None:
            raise AppError(404, "NOT_FOUND", "回测不存在或未完成")
        headers = ["strategy", "entry_at", "exit_at", "entry_price", "exit_price", "quantity", "fee", "net", "net_r", "reason", "stop"]
        for t in run.result.get("trades", []):
            rows.append([sanitize_cell(t.get(h)) for h in headers])
    elif job.kind == "DECISIONS":
        stmt = select(Decision).where(Decision.market == job.market)
        if job.run_id:
            stmt = stmt.where(Decision.run_id == job.run_id)
        if job.filters.get("reason_code"):
            stmt = stmt.where(Decision.reason_code == job.filters["reason_code"])
        stmt = stmt.order_by(Decision.close_at)
        headers = ["id", "run_id", "instrument_id", "close_at", "selected_strategy", "stage", "reason_code", "regime"]
        for d in db.execute(stmt).scalars():
            rows.append([sanitize_cell(getattr(d, h)) for h in headers])
    else:
        run = db.get(Run, job.run_id) if job.run_id else None
        if run is None or run.result is None:
            raise AppError(404, "NOT_FOUND", "回测不存在或未完成")
        result = run.result
        headers = ["run_id", "market", "initial_cash", "final_cash", "closed_trades", "win_rate", "payoff_ratio", "total_net", "return_pct", "fill_model"]
        rows.append([sanitize_cell(result.get(h)) for h in headers])
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(headers)
    writer.writerows(rows)
    path.write_text("\ufeff" + buf.getvalue(), encoding="utf-8")
    job.path = str(path)
    job.row_count = len(rows)
    job.status = "READY"
    job.meta = {"headers": headers}
    db.flush()
    return job


def get_export_file(db: Session, *, market: str, export_id: str, user_id: str | None, role: str) -> ExportJob:
    job = db.get(ExportJob, export_id)
    if job is None or job.market != market:
        raise AppError(404, "NOT_FOUND", "导出文件不存在")
    if job.owner_id and job.owner_id != user_id and role != "admin":
        raise AppError(404, "NOT_FOUND", "导出文件不存在")
    if not has_permission(role, "export"):
        raise AppError(403, "FORBIDDEN", "没有下载导出的权限")
    if job.expires_at and job.expires_at < utcnow():
        raise AppError(410, "EXPORT_EXPIRED", "导出文件已过期")
    if job.status != "READY" or not job.path or not Path(job.path).exists():
        raise AppError(404, "EXPORT_NOT_READY", "导出文件尚未生成")
    return job
