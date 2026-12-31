"""标的与标的池服务（F05）。"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ..models import Instrument, Universe, UniverseMember, new_id
from ..sample_data import INSTRUMENT_SEEDS


def ensure_instrument(db: Session, market: str, seed: dict) -> Instrument:
    existing = db.execute(
        select(Instrument).where(
            Instrument.market == market,
            Instrument.venue == seed["venue"],
            Instrument.symbol == seed["symbol"],
        )
    ).scalar_one_or_none()
    if existing is not None:
        return existing
    inst = Instrument(
        id=new_id("ins"),
        market=market,
        venue=seed["venue"],
        symbol=seed["symbol"],
        name=seed.get("name", seed["symbol"]),
        product=seed.get("product", "EQUITY"),
        quote_currency=seed.get("quote_currency", "CNY"),
        base_currency=seed.get("base_currency", seed["symbol"]),
        price_tick=Decimal(seed.get("price_tick", "0.01")),
        quantity_step=Decimal(seed.get("quantity_step", "1")),
        min_notional=Decimal(seed.get("min_notional", "0")),
        aliases=seed.get("aliases", []),
        rules=seed.get("rules", {}),
    )
    db.add(inst)
    db.flush()
    return inst


def seed_instruments(db: Session, market: str) -> list[Instrument]:
    return [ensure_instrument(db, market, seed) for seed in INSTRUMENT_SEEDS[market]]


def ensure_default_universes(db: Session, market: str) -> list[Universe]:
    seeds = seed_instruments(db, market)
    existing = list(db.execute(select(Universe).where(Universe.market == market)).scalars())
    if existing:
        return existing
    uni = Universe(id=new_id("uni"), market=market, name="默认标的池", description="样例标的池，包含样例行情覆盖的全部标的")
    db.add(uni)
    db.flush()
    valid_from = datetime(2000, 1, 1, tzinfo=timezone.utc)
    for inst in seeds:
        db.add(UniverseMember(universe_id=uni.id, instrument_id=inst.id, valid_from=valid_from, valid_to=None))
    db.flush()
    return [uni]


def find_instrument(db: Session, market: str, ref: str) -> Instrument | None:
    """按永久 ID、代码、名称或别名查找标的，限定当前市场。"""
    if not ref:
        return None
    direct = db.get(Instrument, ref)
    if direct is not None and direct.market == market:
        return direct
    stmt = select(Instrument).where(Instrument.market == market)
    candidates = list(db.execute(stmt).scalars())
    needle = ref.strip().lower()
    for inst in candidates:
        names = [inst.symbol.lower(), inst.name.lower(), inst.id.lower()] + [a.lower() for a in (inst.aliases or [])]
        if needle in names or needle == f"{inst.venue.lower()}:{inst.symbol.lower()}":
            return inst
    return None


def search_instruments(db: Session, market: str, query: str | None = None, status: str | None = None) -> list[Instrument]:
    stmt = select(Instrument).where(Instrument.market == market).order_by(Instrument.symbol)
    rows = list(db.execute(stmt).scalars())
    if status:
        rows = [r for r in rows if r.status == status]
    if query:
        q = query.strip().lower()
        rows = [
            r
            for r in rows
            if q in r.symbol.lower()
            or q in r.name.lower()
            or any(q in a.lower() for a in (r.aliases or []))
            or q in r.venue.lower()
        ]
    return rows


def universe_members(db: Session, universe: Universe, as_of: datetime | None = None) -> list[tuple[Instrument, UniverseMember]]:
    stmt = select(UniverseMember).where(UniverseMember.universe_id == universe.id)
    members = list(db.execute(stmt).scalars())
    if as_of is not None:
        if as_of.tzinfo is None:
            as_of = as_of.replace(tzinfo=timezone.utc)
        members = [
            m
            for m in members
            if m.valid_from <= as_of and (m.valid_to is None or m.valid_to > as_of)
        ]
    out = []
    for m in members:
        inst = db.get(Instrument, m.instrument_id)
        if inst is not None and inst.market == universe.market:
            out.append((inst, m))
    return out
