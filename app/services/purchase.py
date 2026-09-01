"""Закупки: проведение поступлений и синхронизация с заказами поставщикам."""

from __future__ import annotations

import calendar
import datetime as dt

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import PurchaseOrder, PurchaseOrderItem, Receipt
from app.services import stock
from app.services.stock import StockError


def add_months(date: dt.date, months: int) -> dt.date:
    """Дата + N месяцев с прижатием к последнему дню месяца."""
    if not months:
        return date
    total = date.month - 1 + months
    year = date.year + total // 12
    month = total % 12 + 1
    day = min(date.day, calendar.monthrange(year, month)[1])
    return dt.date(year, month, day)


def parse_serials(raw: str) -> list[str]:
    """S/N вводят как попало — через запятую, пробел или с новой строки."""
    if not raw:
        return []
    cleaned = raw.replace(",", "\n").replace(";", "\n").replace("\t", "\n")
    return [part.strip() for part in cleaned.split("\n") if part.strip()]


def post_receipt(session: Session, receipt: Receipt) -> int:
    """Оприходовать поступление. Возвращает число созданных экземпляров.

    Операция атомарная: если хоть один S/N дублируется, откатывается всё
    поступление — иначе половина накладной осела бы на складе.
    """
    if not receipt.items:
        raise StockError("В поступлении нет позиций.")

    created = 0
    for item in receipt.items:
        product = item.product
        serials = parse_serials(item.serials_raw)
        warranty_until = (
            add_months(receipt.date, item.warranty_months)
            if item.warranty_months
            else None
        )
        units = stock.receive(
            session,
            product,
            receipt.warehouse_id,
            item.qty,
            item.price,
            serials=serials,
            condition=item.condition,
            warranty_until=warranty_until,
            date=receipt.date,
            ref_type="receipt",
            ref_id=receipt.id,
            comment=f"Поступление {receipt.number}",
        )
        created += len(units)

    if receipt.order_id:
        _sync_order(session, receipt)

    session.flush()
    return created


def _sync_order(session: Session, receipt: Receipt) -> None:
    """Разнести полученные количества по строкам заказа поставщику."""
    order = session.get(PurchaseOrder, receipt.order_id)
    if order is None:
        return

    for item in receipt.items:
        line = session.scalar(
            select(PurchaseOrderItem).where(
                PurchaseOrderItem.order_id == order.id,
                PurchaseOrderItem.product_id == item.product_id,
            )
        )
        if line is not None:
            line.qty_received += item.qty

    session.flush()
    if order.is_fully_received:
        order.status = "received"
    elif any(i.qty_received > 0 for i in order.items):
        order.status = "partial"


def pending_orders(session: Session) -> list[PurchaseOrder]:
    """Заказы в пути — то, что ждём от поставщиков."""
    return list(
        session.scalars(
            select(PurchaseOrder)
            .where(PurchaseOrder.status.in_(("sent", "partial")))
            .order_by(PurchaseOrder.expected_date)
        )
    )


def incoming_qty(session: Session, product_id: int) -> int:
    """Сколько штук этого товара ожидается по незакрытым заказам."""
    total = 0
    for order in pending_orders(session):
        for item in order.items:
            if item.product_id == product_id:
                total += item.qty_pending
    return total
