"""Продажи: резервирование товара под сделку и отгрузка.

Резерв — это обещание клиенту, подкреплённое складом: экземпляры физически
помечаются и перестают попадать в свободный остаток. Отгрузка превращает
резерв в расход и фиксирует себестоимость в позициях сделки, чтобы маржа
не пересчиталась задним числом при следующем приходе.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Deal, Reservation, SerialUnit, Warehouse
from app.services import stock
from app.services.stock import StockError

ZERO = Decimal("0.00")


@dataclass
class Shortage:
    product_name: str
    needed: int
    available: int

    @property
    def missing(self) -> int:
        return self.needed - self.available


def deal_warehouse_id(session: Session, deal: Deal) -> int:
    if deal.warehouse_id:
        return deal.warehouse_id
    warehouse = session.scalar(
        select(Warehouse).where(Warehouse.is_active.is_(True)).order_by(Warehouse.id)
    )
    if warehouse is None:
        raise StockError("Не заведён ни один склад.")
    return warehouse.id


def check_availability(session: Session, deal: Deal) -> list[Shortage]:
    """Чего не хватает, чтобы зарезервировать сделку целиком."""
    warehouse_id = deal_warehouse_id(session, deal)
    already = {
        r.product_id: r.qty
        for r in session.scalars(
            select(Reservation).where(
                Reservation.deal_id == deal.id, Reservation.is_active.is_(True)
            )
        )
    }
    shortages: list[Shortage] = []
    for item in deal.items:
        free = stock.available(session, item.product, warehouse_id) + already.get(
            item.product_id, 0
        )
        if free < item.qty:
            shortages.append(
                Shortage(item.product.display, item.qty, max(0, free))
            )
    return shortages


def reserve(session: Session, deal: Deal) -> None:
    """Зарезервировать все позиции сделки. Идемпотентно: пересобирает резерв."""
    if not deal.is_open:
        raise StockError("Сделка закрыта — резервировать нечего.")
    if not deal.items:
        raise StockError("В сделке нет позиций.")

    warehouse_id = deal_warehouse_id(session, deal)
    release(session, deal)

    shortages = check_availability(session, deal)
    if shortages:
        details = "; ".join(
            f"{s.product_name}: нужно {s.needed}, свободно {s.available}"
            for s in shortages
        )
        raise StockError(f"Не хватает остатка — {details}")

    for item in deal.items:
        product = item.product
        if product.track_serial:
            units = stock.free_units(session, product.id, warehouse_id)[: item.qty]
            costs = ZERO
            for unit in units:
                unit.status = "reserved"
                session.add(
                    Reservation(
                        deal_id=deal.id,
                        product_id=product.id,
                        warehouse_id=warehouse_id,
                        serial_unit_id=unit.id,
                        qty=1,
                    )
                )
                costs += unit.cost
            item.cost = (costs / len(units)).quantize(Decimal("0.01")) if units else ZERO
        else:
            session.add(
                Reservation(
                    deal_id=deal.id,
                    product_id=product.id,
                    warehouse_id=warehouse_id,
                    qty=item.qty,
                )
            )
            item.cost = stock.unit_cost(session, product, warehouse_id)

    deal.warehouse_id = warehouse_id
    session.flush()


def release(session: Session, deal: Deal) -> int:
    """Снять резерв. Возвращает количество снятых броней."""
    reservations = list(
        session.scalars(
            select(Reservation).where(
                Reservation.deal_id == deal.id, Reservation.is_active.is_(True)
            )
        )
    )
    for res in reservations:
        if res.serial_unit_id:
            unit = session.get(SerialUnit, res.serial_unit_id)
            if unit is not None and unit.status == "reserved":
                unit.status = "in_stock"
        res.is_active = False
    session.flush()
    return len(reservations)


def ship(session: Session, deal: Deal, date: dt.date | None = None) -> Decimal:
    """Отгрузить сделку. Возвращает себестоимость отгрузки."""
    if deal.stage == "shipped":
        raise StockError(f"Сделка {deal.number} уже отгружена.")
    if not deal.is_open:
        raise StockError("Сделка закрыта.")
    if not deal.items:
        raise StockError("В сделке нет позиций.")

    date = date or dt.date.today()
    warehouse_id = deal_warehouse_id(session, deal)

    active = list(
        session.scalars(
            select(Reservation).where(
                Reservation.deal_id == deal.id, Reservation.is_active.is_(True)
            )
        )
    )
    if not active:
        reserve(session, deal)
        active = list(
            session.scalars(
                select(Reservation).where(
                    Reservation.deal_id == deal.id, Reservation.is_active.is_(True)
                )
            )
        )

    units_by_product: dict[int, list[SerialUnit]] = {}
    for res in active:
        if res.serial_unit_id:
            unit = session.get(SerialUnit, res.serial_unit_id)
            if unit is not None:
                units_by_product.setdefault(res.product_id, []).append(unit)

    total_cost = ZERO
    for item in deal.items:
        product = item.product
        units = units_by_product.get(product.id) if product.track_serial else None
        spent = stock.issue(
            session,
            product,
            warehouse_id,
            item.qty,
            units=units[: item.qty] if units else None,
            new_status="sold",
            date=date,
            ref_type="deal",
            ref_id=deal.id,
            comment=f"Отгрузка по сделке {deal.number}",
        )
        item.cost = (spent / item.qty).quantize(Decimal("0.01")) if item.qty else ZERO
        total_cost += spent

    for res in active:
        res.is_active = False

    deal.stage = "shipped"
    deal.shipped_at = date
    session.flush()
    return total_cost.quantize(Decimal("0.01"))


def sold_units(session: Session, deal: Deal) -> list[SerialUnit]:
    """Экземпляры, ушедшие по этой сделке — для гарантийного талона."""
    from app.models import StockMove

    stmt = (
        select(SerialUnit)
        .join(StockMove, StockMove.serial_unit_id == SerialUnit.id)
        .where(
            StockMove.ref_type == "deal",
            StockMove.ref_id == deal.id,
            StockMove.move_type == "out",
        )
        .order_by(SerialUnit.product_id, SerialUnit.serial_number)
    )
    return list(session.scalars(stmt).unique())
