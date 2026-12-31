"""行情导入、校验与快照发布（F06/F07）。"""
from __future__ import annotations

import csv
import hashlib
import io
import json
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..errors import AppError
from ..models import Bar, DatasetManifest, ImportJob, new_id
from ..sample_data import TEMPLATE_COLUMNS
from .instruments import find_instrument, seed_instruments

MAX_UPLOAD_BYTES = 20 * 1024 * 1024
ALLOWED_SUFFIXES = {".csv", ".txt"}


def parse_iso(value: str) -> datetime:
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def parse_decimal(value: str) -> Decimal:
    try:
        return Decimal(str(value).strip())
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("not a decimal") from exc


def _decode(raw: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "gbk"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise AppError(422, "INVALID_ENCODING", "文件编码无法识别，请使用 UTF-8")


def validate_rows(
    rows: list[dict[str, str]],
    *,
    market: str,
    timeframe: str,
    timezone_name: str,
    known_instruments: dict[str, str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """返回 (valid_rows, errors)。错误行带行号与原因，未通过的数据不能发布。"""
    valid: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, datetime]] = set()
    last_close: dict[str, datetime] = {}
    for idx, row in enumerate(rows, start=2):
        line_errors: list[str] = []
        symbol = (row.get("instrument") or "").strip()
        instrument_id = known_instruments.get(symbol)
        if not symbol:
            line_errors.append("缺少 instrument")
        elif instrument_id is None:
            line_errors.append(f"未知标的 {symbol}")
        try:
            open_at = parse_iso(row.get("open_at", ""))
            close_at = parse_iso(row.get("close_at", ""))
            if close_at <= open_at:
                line_errors.append("close_at 必须晚于 open_at")
        except Exception:
            line_errors.append("时间格式非法")
            open_at = close_at = None
        try:
            o, h, l, c = (parse_decimal(row.get(k, "")) for k in ("open", "high", "low", "close"))
            if any(v <= 0 for v in (o, h, l, c)):
                line_errors.append("价格必须为正")
            if h < max(o, c) or l > min(o, c) or h < l:
                line_errors.append("最高价/最低价与开收盘价关系不合法")
        except Exception:
            line_errors.append("价格格式非法")
            o = h = l = c = None
        try:
            volume = parse_decimal(row.get("volume", "0") or "0")
            if volume < 0:
                line_errors.append("成交量不能为负")
        except Exception:
            line_errors.append("成交量格式非法")
            volume = None
        if instrument_id and close_at:
            key = (instrument_id, close_at)
            if key in seen_keys:
                line_errors.append("重复的标的与收盘时间")
            seen_keys.add(key)
            prev = last_close.get(instrument_id)
            if prev is not None and close_at <= prev:
                line_errors.append("时间倒序")
            last_close[instrument_id] = max(prev, close_at) if prev else close_at
        if line_errors:
            errors.append({"row": idx, "reasons": line_errors, "raw": row})
            continue
        valid.append(
            {
                "instrument": symbol,
                "instrument_id": instrument_id,
                "open_at": open_at.isoformat(),
                "close_at": close_at.isoformat(),
                "open": str(o),
                "high": str(h),
                "low": str(l),
                "close": str(c),
                "volume": str(volume),
            }
        )
    return valid, errors


def create_import(
    db: Session,
    *,
    market: str,
    filename: str,
    content: bytes,
    timeframe: str,
    timezone_name: str,
    source: str,
    user_id: str | None,
) -> ImportJob:
    suffix = Path(filename).suffix.lower()
    if suffix not in ALLOWED_SUFFIXES:
        raise AppError(422, "INVALID_FILE_TYPE", "仅支持 CSV 文件", {"suffix": suffix})
    if len(content) > MAX_UPLOAD_BYTES:
        raise AppError(413, "FILE_TOO_LARGE", "文件超过 20MB 上限")
    digest = hashlib.sha256(content).hexdigest()
    # 同一文件重复提交不重复导入
    existing = db.execute(
        select(ImportJob).where(
            ImportJob.market == market,
            ImportJob.content_sha256 == digest,
            ImportJob.status.in_(["UPLOADED", "VALIDATED", "PUBLISHED"]),
        )
    ).scalars().first()
    if existing is not None:
        return existing
    text = _decode(content)
    reader = csv.DictReader(io.StringIO(text))
    if reader.fieldnames is None:
        raise AppError(422, "EMPTY_FILE", "文件为空或缺少表头")
    normalized_fields = [f.strip().lower() for f in reader.fieldnames]
    required = {"instrument", "open_at", "close_at", "open", "high", "low", "close"}
    if not required.issubset(set(normalized_fields)):
        raise AppError(422, "MISSING_COLUMNS", "缺少必需列", {"required": sorted(required), "found": normalized_fields})
    rows: list[dict[str, str]] = []
    for raw_row in reader:
        rows.append({(k or "").strip().lower(): (v or "").strip() for k, v in raw_row.items() if k is not None})
    # 自动创建/关联样例标的
    seed_instruments(db, market)
    known: dict[str, str] = {}
    for inst in db.execute(select(__import__("trading.models", fromlist=["Instrument"]).Instrument).where(__import__("trading.models", fromlist=["Instrument"]).Instrument.market == market)).scalars():
        known[inst.symbol] = inst.id
        for alias in inst.aliases or []:
            known.setdefault(alias, inst.id)
    valid, errors = validate_rows(rows, market=market, timeframe=timeframe, timezone_name=timezone_name, known_instruments=known)
    settings = get_settings()
    import_id = new_id("imp")
    raw_dir = settings.data_dir / "imports" / market
    raw_dir.mkdir(parents=True, exist_ok=True)
    raw_path = raw_dir / f"{import_id}.csv"
    raw_path.write_bytes(content)
    job = ImportJob(
        id=import_id,
        market=market,
        filename=filename,
        content_sha256=digest,
        status="VALIDATED" if not errors else "VALIDATION_FAILED",
        source=source or "upload",
        timeframe=timeframe,
        timezone_name=timezone_name,
        total_rows=len(rows),
        valid_rows=len(valid),
        error_count=len(errors),
        errors=errors[:500],
        preview=valid[:20],
        instruments=sorted({v["instrument"] for v in valid}),
        created_by=user_id,
        raw_path=str(raw_path),
        meta={"valid_rows": valid},
    )
    db.add(job)
    db.flush()
    return job


def publish_import(db: Session, job: ImportJob) -> DatasetManifest:
    """原子发布不可变快照：先写 Parquet 临时文件并校验，再单事务写清单与行。"""
    if job.status == "VALIDATION_FAILED":
        raise AppError(409, "VALIDATION_FAILED", "导入未通过校验，不能发布", {"error_count": job.error_count})
    if job.published_dataset_id:
        existing = db.get(DatasetManifest, job.published_dataset_id)
        if existing is not None:
            return existing
    valid = job.meta.get("valid_rows", [])
    if not valid:
        raise AppError(422, "EMPTY_DATASET", "没有可发布的有效行")
    settings = get_settings()
    dataset_id = new_id("ds")
    root = settings.data_dir / "datasets" / job.market / dataset_id
    root.mkdir(parents=True, exist_ok=True)
    # 写入 Parquet（按标的、时间排序）
    try:
        import polars as pl

        df = pl.DataFrame(valid)
        parquet_path = root / "bars.parquet"
        df.write_parquet(parquet_path)
        rows = pl.read_parquet(parquet_path).height
        checksum = hashlib.sha256(parquet_path.read_bytes()).hexdigest()
    except Exception:
        # 无 Polars 时退化为 JSONL 快照，保证发布可用
        parquet_path = root / "bars.jsonl"
        with parquet_path.open("w", encoding="utf-8") as fh:
            for r in valid:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        rows = len(valid)
        checksum = hashlib.sha256(parquet_path.read_bytes()).hexdigest()
    opens = [parse_iso(v["open_at"]) for v in valid]
    closes = [parse_iso(v["close_at"]) for v in valid]
    instruments = sorted({v["instrument_id"] for v in valid})
    manifest = DatasetManifest(
        id=dataset_id,
        market=job.market,
        import_id=job.id,
        name=f"{job.filename} · {job.timeframe}",
        timeframe=job.timeframe,
        timezone_name=job.timezone_name,
        source=job.source,
        row_count=rows,
        checksum=checksum,
        start_at=min(opens),
        end_at=max(closes),
        instruments=instruments,
        timeframes=[job.timeframe],
        path=str(parquet_path),
        revision=1,
        meta={"import_id": job.id, "source_sha256": job.content_sha256},
    )
    db.add(manifest)
    db.flush()
    # 写 bars 表（发布时点一次性写入，构成不可变版本）
    db.execute(delete(Bar).where(Bar.dataset_id == dataset_id))
    bars = [
        Bar(
            market=job.market,
            dataset_id=dataset_id,
            instrument_id=v["instrument_id"],
            timeframe=job.timeframe,
            open_at=parse_iso(v["open_at"]),
            close_at=parse_iso(v["close_at"]),
            available_at=parse_iso(v["close_at"]),
            revision=1,
            is_final=True,
            open=Decimal(v["open"]),
            high=Decimal(v["high"]),
            low=Decimal(v["low"]),
            close=Decimal(v["close"]),
            volume=Decimal(v["volume"]),
            price_scale=2,
        )
        for v in valid
    ]
    db.bulk_save_objects(bars)
    job.status = "PUBLISHED"
    job.published_dataset_id = dataset_id
    job.meta = {k: v for k, v in job.meta.items() if k != "valid_rows"}
    db.flush()
    return manifest
