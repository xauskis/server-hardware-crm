"""Складская логика: остатки, движения, резервы.

Правила учёта:
  * Для товаров с track_serial остаток — это количество экземпляров SerialUnit
    в статусах in_stock / reserved. Статус экземпляра и есть его местоположение.
  * Для остальных остаток лежит в StockBalance со скользящей средней ценой.
  * Любое изменение остатка пишет строку в StockMove. Журнал не переписывается —
    отмена операции делается обратным движением, а не удалением строки.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import (
    Product,
    Reservation,
    SerialUnit,
    StockBalance,
    StockMove,
    Warehouse,
)

ZERO = Decimal("0.00")


class StockError(Exception):
    """Складская операция невозможна — не хватает остатка, занят серийник и т.п."""


@dataclass
class BalanceRow:
    product: Product
    warehouse: Warehouse | None
    on_hand: int
    reserved: int
    cost: Decimal

    @property
    def available(self) -> int:
        return self.on_hand - self.reserved

    @property
    def total_cost(self) -> Decimal:
        return (self.cost * self.on_hand).quantize(Decimal("0.01"))


# --------------------------------------------------------------------------
# Запросы остатков
# --------------------------------------------------------------------------


def on_hand(session: Session, product: Product, warehouse_id: int | None = None) -> int:
    if product.track_serial:
        stmt = select(func.count(SerialUnit.id)).where(
            SerialUnit.product_id == product.id,
            SerialUnit.status.in_(("in_stock", "reserved")),
        )
        if warehouse_id:
            stmt = stmt.where(SerialUnit.warehouse_id == warehouse_id)
        return session.scalar(stmt) or 0

    stmt = select(func.coalesce(func.sum(StockBalance.qty), 0)).where(
        StockBalance.product_id == product.id
    )
    if warehouse_id:
        stmt = stmt.where(StockBalance.warehouse_id == warehouse_id)
    return session.scalar(stmt) or 0


def reserved(session: Session, product: Product, warehouse_id: int | None = None) -> int:
    if product.track_serial:
        stmt = select(func.count(SerialUnit.id)).where(
            SerialUnit.product_id == product.id,
            SerialUnit.status == "reserved",
        )
        if warehouse_id:
            stmt = stmt.where(SerialUnit.warehouse_id == warehouse_id)
        return session.scalar(stmt) or 0

    stmt = select(func.coalesce(func.sum(Reservation.qty), 0)).where(
        Reservation.product_id == product.id,
        Reservation.is_active.is_(True),
    )
    if warehouse_id:
        stmt = stmt.where(Reservation.warehouse_id == warehouse_id)
    return session.scalar(stmt) or 0


def available(session: Session, product: Product, warehouse_id: int | None = None) -> int:
    return on_hand(session, product, warehouse_id) - reserved(session, product, warehouse_id)


def stock_sum(session: Session, *conditions) -> Decimal:
    """Сумма себестоимости экземпляров.

    Считаем через func.sum: SQLAlchemy разворачивает тип Money обратно в рубли.
    С func.avg этого не происходит — она вернула бы сырые копейки, поэтому
    среднее считаем делением, а не средствами БД.
    """
    stmt = select(func.sum(SerialUnit.cost)).where(*conditions)
    return session.scalar(stmt) or ZERO


def unit_cost(session: Session, product: Product, warehouse_id: int | None = None) -> Decimal:
    """Текущая себестоимость единицы: средняя по экземплярам или скользящая средняя."""
    if product.track_serial:
        conditions = [
            SerialUnit.product_id == product.id,
            SerialUnit.status.in_(("in_stock", "reserved")),
        ]
        if warehouse_id:
            conditions.append(SerialUnit.warehouse_id == warehouse_id)
        count = session.scalar(select(func.count(SerialUnit.id)).where(*conditions)) or 0
        if not count:
            return ZERO
        return (stock_sum(session, *conditions) / count).quantize(Decimal("0.01"))

    stmt = select(StockBalance).where(StockBalance.product_id == product.id)
    if warehouse_id:
        stmt = stmt.where(StockBalance.warehouse_id == warehouse_id)
    rows = list(session.scalars(stmt))
    total_qty = sum(r.qty for r in rows)
    if not total_qty:
        return ZERO
    total_sum = sum((r.avg_cost * r.qty for r in rows), ZERO)
    return (total_sum / total_qty).quantize(Decimal("0.01"))


def balances(
    session: Session,
    warehouse_id: int | None = None,
    only_nonzero: bool = True,
    search: str = "",
    category_id: int | None = None,
) -> list[BalanceRow]:
    """Сводка остатков по всей номенклатуре."""
    stmt = select(Product).where(Product.is_active.is_(True))
    if search:
        like = f"%{search.strip()}%"
        stmt = stmt.where(
            Product.name.ilike(like) | Product.sku.ilike(like) | Product.part_number.ilike(like)
        )
    if category_id:
        stmt = stmt.where(Product.category_id == category_id)

    rows: list[BalanceRow] = []
    warehouse = session.get(Warehouse, warehouse_id) if warehouse_id else None
    for product in session.scalars(stmt.order_by(Product.name)):
        qty = on_hand(session, product, warehouse_id)
        if only_nonzero and qty == 0:
            continue
        rows.append(
            BalanceRow(
                product=product,
                warehouse=warehouse,
                on_hand=qty,
                reserved=reserved(session, product, warehouse_id),
                cost=unit_cost(session, product, warehouse_id),
            )
        )
    return rows


def low_stock(session: Session) -> list[BalanceRow]:
    """Позиции, упавшие ниже минимального остатка."""
    result = []
    for product in session.scalars(
        select(Product).where(Product.is_active.is_(True), Product.min_stock > 0)
    ):
        qty = on_hand(session, product)
        if qty - reserved(session, product) < product.min_stock:
            result.append(
                BalanceRow(
                    product=product,
                    warehouse=None,
                    on_hand=qty,
                    reserved=reserved(session, product),
                    cost=unit_cost(session, product),
                )
            )
    return result


def free_units(
    session: Session, product_id: int, warehouse_id: int | None = None
) -> list[SerialUnit]:
    """Свободные экземпляры под резерв — FIFO по дате поступления."""
    stmt = select(SerialUnit).where(
        SerialUnit.product_id == product_id,
        SerialUnit.status == "in_stock",
    )
    if warehouse_id:
        stmt = stmt.where(SerialUnit.warehouse_id == warehouse_id)
    return list(session.scalars(stmt.order_by(SerialUnit.received_at, SerialUnit.id)))


# --------------------------------------------------------------------------
# Операции
# --------------------------------------------------------------------------


def log_move(
    session: Session,
    move_type: str,
    product: Product,
    qty: int,
    *,
    serial_unit: SerialUnit | None = None,
    warehouse_from_id: int | None = None,
    warehouse_to_id: int | None = None,
    cost: Decimal = ZERO,
    ref_type: str = "",
    ref_id: int | None = None,
    comment: str = "",
    date: dt.date | None = None,
) -> StockMove:
    move = StockMove(
        doc_date=date or dt.date.today(),
        move_type=move_type,
        product_id=product.id,
        serial_unit_id=serial_unit.id if serial_unit else None,
        qty=qty,
        cost=cost,
        warehouse_from_id=warehouse_from_id,
        warehouse_to_id=warehouse_to_id,
        ref_type=ref_type,
        ref_id=ref_id,
        comment=comment,
    )
    session.add(move)
    return move


def receive(
    session: Session,
    product: Product,
    warehouse_id: int,
    qty: int,
    cost: Decimal,
    *,
    serials: list[str] | None = None,
    condition: str = "new",
    warranty_until: dt.date | None = None,
    date: dt.date | None = None,
    ref_type: str = "",
    ref_id: int | None = None,
    comment: str = "",
) -> list[SerialUnit]:
    """Приход на склад. Для штучного товара нужны серийные номера."""
    date = date or dt.date.today()
    created: list[SerialUnit] = []

    if product.track_serial:
        serials = [s.strip() for s in (serials or []) if s.strip()]
        if len(serials) != qty:
            raise StockError(
                f"«{product.name}» учитывается по серийным номерам: "
                f"нужно {qty} S/N, указано {len(serials)}."
            )
        for serial in serials:
            clash = session.scalar(
                select(SerialUnit).where(
                    SerialUnit.product_id == product.id,
                    SerialUnit.serial_number == serial,
                )
            )
            if clash is not None:
                raise StockError(
                    f"S/N «{serial}» для «{product.name}» уже заведён "
                    f"(статус: {clash.status})."
                )
            unit = SerialUnit(
                product_id=product.id,
                serial_number=serial,
                condition=condition,
                status="in_stock",
                warehouse_id=warehouse_id,
                cost=cost,
                warranty_until=warranty_until,
                received_at=date,
            )
            session.add(unit)
            session.flush()
            created.append(unit)
            log_move(
                session,
                "in",
                product,
                1,
                serial_unit=unit,
                warehouse_to_id=warehouse_id,
                cost=cost,
                ref_type=ref_type,
                ref_id=ref_id,
                comment=comment,
                date=date,
            )
    else:
        balance = _get_or_create_balance(session, product.id, warehouse_id)
        # Скользящая средняя себестоимость
        old_value = balance.avg_cost * balance.qty
        new_value = cost * qty
        balance.qty += qty
        balance.avg_cost = (
            ((old_value + new_value) / balance.qty).quantize(Decimal("0.01"))
            if balance.qty
            else ZERO
        )
        log_move(
            session,
            "in",
            product,
            qty,
            warehouse_to_id=warehouse_id,
            cost=cost,
            ref_type=ref_type,
            ref_id=ref_id,
            comment=comment,
            date=date,
        )

    session.flush()
    return created


def issue(
    session: Session,
    product: Product,
    warehouse_id: int,
    qty: int,
    *,
    units: list[SerialUnit] | None = None,
    new_status: str = "sold",
    date: dt.date | None = None,
    ref_type: str = "",
    ref_id: int | None = None,
    comment: str = "",
) -> Decimal:
    """Списание со склада. Возвращает суммарную себестоимость списанного."""
    date = date or dt.date.today()
    total_cost = ZERO

    if product.track_serial:
        if units is None:
            units = free_units(session, product.id, warehouse_id)[:qty]
        if len(units) != qty:
            raise StockError(
                f"«{product.name}»: нужно списать {qty} шт., "
                f"свободных экземпляров — {len(units)}."
            )
        for unit in units:
            if unit.status not in ("in_stock", "reserved"):
                raise StockError(
                    f"S/N «{unit.serial_number}» нельзя списать: "
                    f"статус «{unit.status}»."
                )
            total_cost += unit.cost
            log_move(
                session,
                "out",
                product,
                1,
                serial_unit=unit,
                warehouse_from_id=unit.warehouse_id,
                cost=unit.cost,
                ref_type=ref_type,
                ref_id=ref_id,
                comment=comment,
                date=date,
            )
            unit.status = new_status
    else:
        balance = _get_or_create_balance(session, product.id, warehouse_id)
        if balance.qty < qty:
            raise StockError(
                f"«{product.name}»: на складе {balance.qty} {product.unit}, "
                f"требуется {qty}."
            )
        total_cost = balance.avg_cost * qty
        balance.qty -= qty
        log_move(
            session,
            "out",
            product,
            qty,
            warehouse_from_id=warehouse_id,
            cost=balance.avg_cost,
            ref_type=ref_type,
            ref_id=ref_id,
            comment=comment,
            date=date,
        )

    session.flush()
    return total_cost.quantize(Decimal("0.01"))


def transfer(
    session: Session,
    product: Product,
    from_warehouse_id: int,
    to_warehouse_id: int,
    qty: int,
    *,
    units: list[SerialUnit] | None = None,
    date: dt.date | None = None,
    comment: str = "",
) -> None:
    if from_warehouse_id == to_warehouse_id:
        raise StockError("Склад отправителя и получателя совпадают.")
    date = date or dt.date.today()

    if product.track_serial:
        if units is None:
            units = free_units(session, product.id, from_warehouse_id)[:qty]
        if len(units) != qty:
            raise StockError(
                f"«{product.name}»: доступно для перемещения {len(units)} из {qty}."
            )
        for unit in units:
            log_move(
                session,
                "transfer",
                product,
                1,
                serial_unit=unit,
                warehouse_from_id=from_warehouse_id,
                warehouse_to_id=to_warehouse_id,
                cost=unit.cost,
                comment=comment,
                date=date,
            )
            unit.warehouse_id = to_warehouse_id
    else:
        src = _get_or_create_balance(session, product.id, from_warehouse_id)
        if src.qty < qty:
            raise StockError(f"«{product.name}»: на складе-источнике только {src.qty}.")
        dst = _get_or_create_balance(session, product.id, to_warehouse_id)
        old_value = dst.avg_cost * dst.qty
        src.qty -= qty
        dst.qty += qty
        dst.avg_cost = (
            ((old_value + src.avg_cost * qty) / dst.qty).quantize(Decimal("0.01"))
            if dst.qty
            else ZERO
        )
        log_move(
            session,
            "transfer",
            product,
            qty,
            warehouse_from_id=from_warehouse_id,
            warehouse_to_id=to_warehouse_id,
            cost=src.avg_cost,
            comment=comment,
            date=date,
        )
    session.flush()


def write_off(
    session: Session,
    product: Product,
    warehouse_id: int,
    qty: int,
    *,
    units: list[SerialUnit] | None = None,
    comment: str = "",
    date: dt.date | None = None,
) -> Decimal:
    return issue(
        session,
        product,
        warehouse_id,
        qty,
        units=units,
        new_status="written_off",
        date=date,
        ref_type="writeoff",
        comment=comment or "Списание",
    )


def adjust(
    session: Session,
    product: Product,
    warehouse_id: int,
    new_qty: int,
    *,
    comment: str = "Инвентаризация",
    date: dt.date | None = None,
) -> int:
    """Корректировка количественного остатка. Возвращает дельту."""
    if product.track_serial:
        raise StockError(
            "Товар учитывается поэкземплярно — корректируйте статусы конкретных S/N."
        )
    balance = _get_or_create_balance(session, product.id, warehouse_id)
    delta = new_qty - balance.qty
    if delta == 0:
        return 0
    balance.qty = new_qty
    log_move(
        session,
        "adjust",
        product,
        abs(delta),
        warehouse_to_id=warehouse_id if delta > 0 else None,
        warehouse_from_id=warehouse_id if delta < 0 else None,
        cost=balance.avg_cost,
        ref_type="inventory",
        comment=f"{comment} ({delta:+d})",
        date=date,
    )
    session.flush()
    return delta


def _get_or_create_balance(
    session: Session, product_id: int, warehouse_id: int
) -> StockBalance:
    balance = session.scalar(
        select(StockBalance).where(
            StockBalance.product_id == product_id,
            StockBalance.warehouse_id == warehouse_id,
        )
    )
    if balance is None:
        balance = StockBalance(
            product_id=product_id, warehouse_id=warehouse_id, qty=0, avg_cost=ZERO
        )
        session.add(balance)
        session.flush()
    return balance
