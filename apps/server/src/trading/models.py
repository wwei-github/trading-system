"""ORM 模型。所有业务表携带 market，跨市场引用由外键/事务校验阻止。"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


class Base(DeclarativeBase):
    pass


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class User(Base, TimestampMixin):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("usr"))
    username: Mapped[str] = mapped_column(String(80), unique=True, nullable=False)
    display_name: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(20), nullable=False, default="observer")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    markets: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    account_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)


class UserSession(Base, TimestampMixin):
    __tablename__ = "user_sessions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: uuid.uuid4().hex)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    csrf_token: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class Account(Base, TimestampMixin):
    __tablename__ = "accounts"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("acc"))
    market: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    kind: Mapped[str] = mapped_column(String(20), nullable=False, default="PAPER")  # PAPER / BACKTEST
    environment: Mapped[str] = mapped_column(String(20), nullable=False, default="PAPER")
    currency: Mapped[str] = mapped_column(String(10), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="ACTIVE")
    initial_cash: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False, default=Decimal(0))
    limits: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    limits_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    paused: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    pause_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)


class UserPreference(Base, TimestampMixin):
    __tablename__ = "user_preferences"
    __table_args__ = (UniqueConstraint("user_id", "market", name="uq_pref_user_market"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    market: Mapped[str] = mapped_column(String(10), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class DomainEvent(Base):
    """事务事件表：业务变更与待发送事件同事务提交。"""

    __tablename__ = "domain_events"
    __table_args__ = (
        Index("ix_events_scope", "market", "environment", "account_id", "id"),
        Index("ix_events_user", "user_id", "id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_type: Mapped[str] = mapped_column(String(60), nullable=False)
    market: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    environment: Mapped[str] = mapped_column(String(20), nullable=False, default="BACKTEST")
    account_id: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    user_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    resource_id: Mapped[str] = mapped_column(String(80), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class AuditLog(Base):
    __tablename__ = "audit_log"
    __table_args__ = (Index("ix_audit_time", "created_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    actor_id: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    actor_name: Mapped[str] = mapped_column(String(80), nullable=False, default="system")
    action: Mapped[str] = mapped_column(String(80), nullable=False)
    market: Mapped[str | None] = mapped_column(String(10), nullable=True)
    resource_type: Mapped[str] = mapped_column(String(60), nullable=False)
    resource_id: Mapped[str] = mapped_column(String(80), nullable=False)
    request_id: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    reason: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    before: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    after: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    result: Mapped[str] = mapped_column(String(30), nullable=False, default="ok")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class IdempotencyRecord(Base, TimestampMixin):
    __tablename__ = "idempotency_records"
    __table_args__ = (
        UniqueConstraint("scope", "key", name="uq_idem_scope_key"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scope: Mapped[str] = mapped_column(String(200), nullable=False)
    key: Mapped[str] = mapped_column(String(120), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status_code: Mapped[int] = mapped_column(Integer, nullable=False)
    response_body: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)


# ============================================================
# M1：标的、行情、导入、快照、回测与决策
# ============================================================


class Instrument(Base, TimestampMixin):
    __tablename__ = "instruments"
    __table_args__ = (
        UniqueConstraint("market", "venue", "symbol", name="uq_instrument_market_venue_symbol"),
        Index("ix_instrument_market_symbol", "market", "symbol"),
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("ins"))
    market: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    venue: Mapped[str] = mapped_column(String(40), nullable=False)
    symbol: Mapped[str] = mapped_column(String(40), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    product: Mapped[str] = mapped_column(String(30), nullable=False, default="EQUITY")  # EQUITY / SPOT
    quote_currency: Mapped[str] = mapped_column(String(10), nullable=False, default="")
    base_currency: Mapped[str] = mapped_column(String(10), nullable=False, default="")
    price_tick: Mapped[Decimal] = mapped_column(Numeric(18, 8), nullable=False, default=Decimal("0.01"))
    quantity_step: Mapped[Decimal] = mapped_column(Numeric(18, 8), nullable=False, default=Decimal("1"))
    min_notional: Mapped[Decimal] = mapped_column(Numeric(18, 8), nullable=False, default=Decimal("0"))
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="ACTIVE")  # ACTIVE / SUSPENDED / DELISTED
    listed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    delisted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    aliases: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    rules: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)


class Universe(Base, TimestampMixin):
    __tablename__ = "universes"
    __table_args__ = (UniqueConstraint("market", "name", name="uq_universe_market_name"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("uni"))
    market: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(String(255), nullable=False, default="")


class UniverseMember(Base, TimestampMixin):
    __tablename__ = "universe_members"
    __table_args__ = (Index("ix_universe_member_time", "universe_id", "valid_from", "valid_to"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    universe_id: Mapped[str] = mapped_column(ForeignKey("universes.id", ondelete="CASCADE"), nullable=False, index=True)
    instrument_id: Mapped[str] = mapped_column(ForeignKey("instruments.id", ondelete="CASCADE"), nullable=False)
    valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    valid_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ImportJob(Base, TimestampMixin):
    __tablename__ = "import_jobs"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("imp"))
    market: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(20), nullable=False, default="BARS")
    filename: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False, default="", index=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="UPLOADED")  # UPLOADED / VALIDATED / VALIDATION_FAILED / PUBLISHED / REJECTED
    source: Mapped[str] = mapped_column(String(120), nullable=False, default="sample")
    timeframe: Mapped[str] = mapped_column(String(10), nullable=False, default="1d")
    timezone_name: Mapped[str] = mapped_column(String(40), nullable=False, default="UTC")
    total_rows: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    valid_rows: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    errors: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    preview: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    instruments: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    created_by: Mapped[str | None] = mapped_column(String(40), nullable=True)
    published_dataset_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    raw_path: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    meta: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)


class DatasetManifest(Base, TimestampMixin):
    __tablename__ = "dataset_manifests"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("ds"))
    market: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    import_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    timeframe: Mapped[str] = mapped_column(String(10), nullable=False, default="1d")
    timezone_name: Mapped[str] = mapped_column(String(40), nullable=False, default="UTC")
    source: Mapped[str] = mapped_column(String(120), nullable=False, default="sample")
    row_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    start_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    end_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    instruments: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    timeframes: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    path: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    parent_dataset_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="PUBLISHED")
    meta: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)


class Bar(Base, TimestampMixin):
    __tablename__ = "bars"
    __table_args__ = (
        UniqueConstraint("dataset_id", "instrument_id", "timeframe", "close_at", "revision", name="uq_bar_key"),
        Index("ix_bars_query", "dataset_id", "instrument_id", "timeframe", "close_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    market: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    dataset_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    instrument_id: Mapped[str] = mapped_column(String(40), nullable=False)
    timeframe: Mapped[str] = mapped_column(String(10), nullable=False)
    open_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    close_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    available_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    is_final: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    open: Mapped[Decimal] = mapped_column(Numeric(20, 8), nullable=False)
    high: Mapped[Decimal] = mapped_column(Numeric(20, 8), nullable=False)
    low: Mapped[Decimal] = mapped_column(Numeric(20, 8), nullable=False)
    close: Mapped[Decimal] = mapped_column(Numeric(20, 8), nullable=False)
    volume: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False, default=Decimal(0))
    price_scale: Mapped[int] = mapped_column(Integer, nullable=False, default=2)


class StrategyVersion(Base, TimestampMixin):
    __tablename__ = "strategy_versions"
    __table_args__ = (UniqueConstraint("market", "name", "version", name="uq_strategy_version"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("sv"))
    market: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    strategy: Mapped[str] = mapped_column(String(20), nullable=False)  # A / B / PORTFOLIO
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="DRAFT")  # DRAFT / FROZEN
    params: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    description: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    created_by: Mapped[str | None] = mapped_column(String(40), nullable=True)
    frozen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Run(Base, TimestampMixin):
    __tablename__ = "runs"
    __table_args__ = (Index("ix_runs_market_created", "market", "created_at"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("run"))
    market: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="QUEUED")
    # QUEUED / RUNNING / SUCCEEDED / CANCEL_REQUESTED / CANCELLED / FAILED
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    progress: Mapped[float] = mapped_column(Numeric(6, 4), nullable=False, default=Decimal(0))
    request: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    manifest: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    parent_run_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    group_id: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    dataset_id: Mapped[str] = mapped_column(String(40), nullable=False)
    universe_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    strategy_versions: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    portfolio_version: Mapped[str | None] = mapped_column(String(40), nullable=True)
    start_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    end_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    initial_cash: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False, default=Decimal(0))
    cost_model_id: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    risk_profile_id: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    fill_model: Mapped[str] = mapped_column(String(30), nullable=False, default="NEXT_OPEN")
    seed: Mapped[int] = mapped_column(Integer, nullable=False, default=42)
    owner_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    owner_scope: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    worker_generation: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Decision(Base, TimestampMixin):
    __tablename__ = "decisions"
    __table_args__ = (
        Index("ix_decision_run", "run_id", "close_at"),
        Index("ix_decision_market", "market", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("dec"))
    market: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    run_id: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    environment: Mapped[str] = mapped_column(String(20), nullable=False, default="BACKTEST")
    account_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    instrument_id: Mapped[str] = mapped_column(String(40), nullable=False)
    close_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    dataset_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    raw_signals: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    regime: Mapped[str] = mapped_column(String(20), nullable=False, default="WAIT")
    selected_strategy: Mapped[str | None] = mapped_column(String(10), nullable=True)
    stage: Mapped[str] = mapped_column(String(24), nullable=False, default="STRATEGY")
    reason_code: Mapped[str] = mapped_column(String(40), nullable=False, default="NO_SIGNAL")
    plan_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    order_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    evidence: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class TradePlan(Base, TimestampMixin):
    __tablename__ = "plans"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("plan"))
    market: Mapped[str] = mapped_column(String(10), nullable=False)
    run_id: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    decision_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    instrument_id: Mapped[str] = mapped_column(String(40), nullable=False)
    strategy: Mapped[str] = mapped_column(String(10), nullable=False)
    direction: Mapped[str] = mapped_column(String(10), nullable=False, default="LONG")
    quantity: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False, default=Decimal(0))
    entry_price: Mapped[Decimal | None] = mapped_column(Numeric(20, 8), nullable=True)
    stop_price: Mapped[Decimal | None] = mapped_column(Numeric(20, 8), nullable=True)
    target_price: Mapped[Decimal | None] = mapped_column(Numeric(20, 8), nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="RESERVED")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)


class BacktestEvent(Base, TimestampMixin):
    """回放时间线事件：逐笔保存决策、计划、成交、退出。"""

    __tablename__ = "backtest_events"
    __table_args__ = (Index("ix_backtest_events_run", "run_id", "seq"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    seq: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    kind: Mapped[str] = mapped_column(String(30), nullable=False)  # decision / plan / fill / exit / mark
    instrument_id: Mapped[str] = mapped_column(String(40), nullable=False, default="")
    occurred_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)


class Job(Base, TimestampMixin):
    __tablename__ = "jobs"
    __table_args__ = (Index("ix_jobs_status", "status", "lease_until"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("job"))
    kind: Mapped[str] = mapped_column(String(30), nullable=False, default="BACKTEST")
    market: Mapped[str] = mapped_column(String(10), nullable=False, default="")
    resource_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="QUEUED")
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    generation: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    owner: Mapped[str | None] = mapped_column(String(80), nullable=True)


# ============================================================
# M2：策略版本、对照实验、账本与导出
# ============================================================


class BacktestGroup(Base, TimestampMixin):
    __tablename__ = "backtest_groups"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("grp"))
    market: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False, default="")
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="CREATED")
    request: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    shared: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    run_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    owner_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    # F35：窗口与成本情景、清单摘要
    windows: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    cost_scenarios: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    manifest: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)


class LedgerEntry(Base, TimestampMixin):
    __tablename__ = "ledger_entries"
    __table_args__ = (Index("ix_ledger_run", "run_id", "seq"), Index("ix_ledger_account", "account_id", "created_at"))

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    market: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    run_id: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    account_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    seq: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    entry_type: Mapped[str] = mapped_column(String(30), nullable=False)  # CASH / POSITION / FEE / DIVIDEND / ADJUST
    instrument_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    currency: Mapped[str] = mapped_column(String(10), nullable=False, default="")
    quantity: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False, default=Decimal(0))
    amount: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False, default=Decimal(0))
    balance_after: Mapped[Decimal | None] = mapped_column(Numeric(24, 8), nullable=True)
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)


class ExportJob(Base, TimestampMixin):
    __tablename__ = "export_jobs"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("exp"))
    market: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(20), nullable=False, default="REPORT")  # REPORT / TRADES / DECISIONS
    run_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="QUEUED")
    filters: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    row_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    path: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    owner_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    meta: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)


# ============================================================
# M3：在线行情、部署、模拟执行、持仓保护、对账、告警与审计
# ============================================================


class FeedConnection(Base, TimestampMixin):
    __tablename__ = "feed_connections"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("feed"))
    market: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    kind: Mapped[str] = mapped_column(String(20), nullable=False, default="sample")  # sample / authorized
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="CONNECTED")  # CONNECTED / DISCONNECTED / MAINTENANCE / REPAIRING
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_final_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_quote: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    missing_ranges: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    repair_tasks: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    paused_new_positions: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    pause_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    cursor: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    config: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)


class Deployment(Base, TimestampMixin):
    __tablename__ = "deployments"
    __table_args__ = (Index("ix_deploy_account", "account_id", "status"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("dep"))
    market: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    account_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    instruments: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    strategy_versions: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    portfolio_version: Mapped[str | None] = mapped_column(String(40), nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="PAUSED")  # PAUSED / WARMING / RUNNING / BLOCKED / STOPPED
    effective_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    rollback_of: Mapped[str | None] = mapped_column(String(40), nullable=True)
    checks: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    checkpoint: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    created_by: Mapped[str | None] = mapped_column(String(40), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # M5：环境隔离、连接引用、限额版本与审批信息
    environment: Mapped[str] = mapped_column(String(20), nullable=False, default="PAPER")
    connection_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    limits_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    approval: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)


class Order(Base, TimestampMixin):
    __tablename__ = "orders"
    __table_args__ = (
        UniqueConstraint("market", "client_order_id", name="uq_order_client_id"),
        Index("ix_order_account", "account_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("ord"))
    market: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    account_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    deployment_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    plan_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    decision_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    instrument_id: Mapped[str] = mapped_column(String(40), nullable=False)
    strategy: Mapped[str] = mapped_column(String(10), nullable=False, default="")
    side: Mapped[str] = mapped_column(String(10), nullable=False)  # BUY / SELL
    order_type: Mapped[str] = mapped_column(String(20), nullable=False, default="MARKET")
    quantity: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    filled_quantity: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False, default=Decimal(0))
    price: Mapped[Decimal | None] = mapped_column(Numeric(20, 8), nullable=True)
    stop_price: Mapped[Decimal | None] = mapped_column(Numeric(20, 8), nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="SUBMITTING")
    # SUBMITTING / WORKING / PARTIAL / FILLED / CANCELLED / REJECTED / UNKNOWN / EXPIRED
    client_order_id: Mapped[str] = mapped_column(String(80), nullable=False)
    venue_order_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    reason: Mapped[str | None] = mapped_column(String(120), nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    # M5：环境与连接隔离（模拟订单不得跨环境转发）
    environment: Mapped[str] = mapped_column(String(20), nullable=False, default="PAPER")
    connection_id: Mapped[str | None] = mapped_column(String(40), nullable=True)


class Fill(Base, TimestampMixin):
    __tablename__ = "fills"
    __table_args__ = (UniqueConstraint("market", "venue_fill_id", name="uq_fill_venue_id"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("fill"))
    market: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    account_id: Mapped[str] = mapped_column(String(40), nullable=False)
    order_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    instrument_id: Mapped[str] = mapped_column(String(40), nullable=False)
    venue_fill_id: Mapped[str] = mapped_column(String(80), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    price: Mapped[Decimal] = mapped_column(Numeric(20, 8), nullable=False)
    fee: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False, default=Decimal(0))
    fee_currency: Mapped[str] = mapped_column(String(10), nullable=False, default="")
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    environment: Mapped[str] = mapped_column(String(20), nullable=False, default="PAPER")


class Position(Base, TimestampMixin):
    __tablename__ = "positions"
    __table_args__ = (
        UniqueConstraint("environment", "account_id", "instrument_id", name="uq_position_slot"),
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("pos"))
    market: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    environment: Mapped[str] = mapped_column(String(20), nullable=False, default="PAPER")
    account_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    instrument_id: Mapped[str] = mapped_column(String(40), nullable=False)
    strategy: Mapped[str] = mapped_column(String(10), nullable=False, default="")
    deployment_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    quantity: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False, default=Decimal(0))
    available_quantity: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False, default=Decimal(0))
    frozen_quantity: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False, default=Decimal(0))
    avg_cost: Mapped[Decimal] = mapped_column(Numeric(20, 8), nullable=False, default=Decimal(0))
    stop_price: Mapped[Decimal | None] = mapped_column(Numeric(20, 8), nullable=True)
    target_price: Mapped[Decimal | None] = mapped_column(Numeric(20, 8), nullable=True)
    protection_status: Mapped[str] = mapped_column(String(20), nullable=False, default="PENDING")  # PENDING / ACTIVE / LOCAL_ONLY / UNAVAILABLE
    protection_source: Mapped[str] = mapped_column(String(40), nullable=False, default="LOCAL")
    protection_quantity: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False, default=Decimal(0))
    last_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="OPEN")  # OPEN / EXIT_PENDING / FLAT
    exit_blocked: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    exit_block_reason: Mapped[str | None] = mapped_column(String(40), nullable=True)
    exit_blocked_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    next_exit_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class Reconciliation(Base, TimestampMixin):
    __tablename__ = "reconciliations"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("rec"))
    market: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    account_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="MATCHED")  # MATCHED / DIFF / RESOLVED
    trigger: Mapped[str] = mapped_column(String(40), nullable=False, default="manual")
    differences: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    snapshot_before: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    snapshot_after: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    resolved: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    resolution_note: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_by: Mapped[str | None] = mapped_column(String(40), nullable=True)
    # M5：只读核账的场所快照（余额、挂单、成交流）
    venue_snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)


class Alert(Base, TimestampMixin):
    __tablename__ = "alerts"
    __table_args__ = (Index("ix_alert_active", "market", "status", "alert_key"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("alt"))
    market: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    account_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    alert_key: Mapped[str] = mapped_column(String(160), nullable=False)
    alert_type: Mapped[str] = mapped_column(String(60), nullable=False)
    severity: Mapped[str] = mapped_column(String(20), nullable=False, default="WARNING")  # INFO / WARNING / CRITICAL
    resource_type: Mapped[str] = mapped_column(String(40), nullable=False, default="")
    resource_id: Mapped[str] = mapped_column(String(60), nullable=False, default="")
    message: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="ACTIVE")  # ACTIVE / ACKED / RESOLVED
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    acked_by: Mapped[str | None] = mapped_column(String(40), nullable=True)
    acked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    timeline: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)


class AccountLimitVersion(Base):
    __tablename__ = "account_limit_versions"
    __table_args__ = (UniqueConstraint("account_id", "version", name="uq_limit_version"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    limits: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    created_by: Mapped[str | None] = mapped_column(String(40), nullable=True)
    reason: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class ServiceHeartbeat(Base):
    __tablename__ = "service_heartbeats"

    service: Mapped[str] = mapped_column(String(40), primary_key=True)
    last_heartbeat_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    backlog: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)


# ============================================================
# M4：自选、最近浏览、样本外与成本敏感性（F33–F35）
# ============================================================


class Watchlist(Base, TimestampMixin):
    __tablename__ = "watchlists"
    __table_args__ = (
        UniqueConstraint("user_id", "market", "name", name="uq_watchlist_user_market_name"),
        Index("ix_watchlist_scope", "user_id", "market"),
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("wl"))
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    market: Mapped[str] = mapped_column(String(10), nullable=False)
    name: Mapped[str] = mapped_column(String(80), nullable=False, default="默认自选")
    items: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class RecentView(Base, TimestampMixin):
    __tablename__ = "recent_views"
    __table_args__ = (
        UniqueConstraint("user_id", "market", "instrument_id", name="uq_recent_user_market_instrument"),
        Index("ix_recent_scope", "user_id", "market", "viewed_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    market: Mapped[str] = mapped_column(String(10), nullable=False)
    instrument_id: Mapped[str] = mapped_column(String(40), nullable=False)
    viewed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


# ============================================================
# M5：真实通道准入、只读核账与受控实盘执行（F36–F37）
# ============================================================


class LiveConnection(Base, TimestampMixin):
    """真实通道连接记录。只保存凭据引用与指纹，不保存密钥；默认关闭。"""

    __tablename__ = "live_connections"
    __table_args__ = (
        UniqueConstraint("market", "account_id", name="uq_live_connection_account"),
        Index("ix_live_connection_status", "market", "status"),
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("conn"))
    market: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    environment: Mapped[str] = mapped_column(String(20), nullable=False, default="LIVE")
    venue: Mapped[str] = mapped_column(String(40), nullable=False, default="")
    product: Mapped[str] = mapped_column(String(30), nullable=False, default="")
    account_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="CLOSED")
    # CLOSED / READ_ONLY_VERIFIED / TRADE_VERIFIED / REJECTED / SUSPENDED
    approved: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    approved_market: Mapped[str | None] = mapped_column(String(10), nullable=True)
    approved_product: Mapped[str | None] = mapped_column(String(30), nullable=True)
    approved_account: Mapped[str | None] = mapped_column(String(80), nullable=True)
    approved_by: Mapped[str | None] = mapped_column(String(40), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    authorized_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    authorized_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    data_authorized: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    data_authorized_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    compliance: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    # 凭据元数据：只保存引用、范围与指纹，绝不保存密钥
    credential_ref: Mapped[str | None] = mapped_column(String(160), nullable=True)
    credential_scope: Mapped[str | None] = mapped_column(String(20), nullable=True)  # read_only / trade
    credential_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    credential_account_ref: Mapped[str | None] = mapped_column(String(80), nullable=True)
    withdrawal_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    capabilities: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    verification: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    acceptance: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    rejection_reasons: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    last_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_verified_by: Mapped[str | None] = mapped_column(String(40), nullable=True)
    # 受控执行器状态：失联阻断与单写者租约
    connected: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    writer_deployment_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    writer_lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    writer_generation: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
