"""事件写入与读取：业务变更与事件同事务。"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import AuditLog, DomainEvent, new_id


def emit_event(
    db: Session,
    *,
    event_type: str,
    market: str,
    resource_id: str,
    payload: dict[str, Any] | None = None,
    environment: str = "BACKTEST",
    account_id: str | None = None,
    user_id: str | None = None,
    version: int = 1,
) -> DomainEvent:
    event = DomainEvent(
        event_type=event_type,
        market=market,
        environment=environment,
        account_id=account_id,
        user_id=user_id,
        resource_id=resource_id,
        version=version,
        payload=payload or {},
        occurred_at=datetime.now(timezone.utc),
    )
    db.add(event)
    db.flush()
    return event


def audit(
    db: Session,
    *,
    actor_id: str | None,
    actor_name: str,
    action: str,
    resource_type: str,
    resource_id: str,
    market: str | None = None,
    request_id: str = "",
    reason: str = "",
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
    result: str = "ok",
) -> AuditLog:
    log = AuditLog(
        actor_id=actor_id,
        actor_name=actor_name,
        action=action,
        market=market,
        resource_type=resource_type,
        resource_id=resource_id,
        request_id=request_id,
        reason=reason,
        before=before,
        after=after,
        result=result,
    )
    db.add(log)
    return log


def event_to_dict(event: DomainEvent) -> dict[str, Any]:
    occurred = event.occurred_at
    if occurred.tzinfo is None:
        occurred = occurred.replace(tzinfo=timezone.utc)
    return {
        "id": str(event.id),
        "type": event.event_type,
        "market": event.market,
        "environment": event.environment,
        "account_id": event.account_id,
        "resource_id": event.resource_id,
        "version": event.version,
        "occurred_at": occurred.isoformat().replace("+00:00", "Z"),
        "payload": event.payload,
    }


def events_after(
    db: Session,
    *,
    after_id: int,
    market: str,
    environment: str | None = None,
    account_id: str | None = None,
    user_id: str | None = None,
    limit: int = 200,
) -> list[DomainEvent]:
    stmt = select(DomainEvent).where(DomainEvent.id > after_id, DomainEvent.market == market)
    if environment:
        stmt = stmt.where(DomainEvent.environment == environment)
    if account_id:
        stmt = stmt.where((DomainEvent.account_id == account_id) | (DomainEvent.account_id.is_(None)))
    if user_id:
        stmt = stmt.where((DomainEvent.user_id == user_id) | (DomainEvent.user_id.is_(None)))
    stmt = stmt.order_by(DomainEvent.id).limit(limit)
    return list(db.execute(stmt).scalars())


def latest_event_id(db: Session, *, market: str, environment: str | None = None, account_id: str | None = None) -> int:
    stmt = select(DomainEvent.id).where(DomainEvent.market == market)
    if environment:
        stmt = stmt.where(DomainEvent.environment == environment)
    if account_id:
        stmt = stmt.where((DomainEvent.account_id == account_id) | (DomainEvent.account_id.is_(None)))
    stmt = stmt.order_by(DomainEvent.id.desc()).limit(1)
    value = db.execute(stmt).scalar_one_or_none()
    return int(value or 0)
