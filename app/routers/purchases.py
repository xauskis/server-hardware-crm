"""Закупки: заказы поставщикам и поступления на склад."""

from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import TransactionalRoute, get_session
from app.models import (
    Partner,
    Product,
    PurchaseOrder,
    PurchaseOrderItem,
    Receipt,
    ReceiptItem,
    Warehouse,
)
from app.services import purchase as service
from app.services.numbering import next_number
from app.services.stock import StockError
from app.web import redirect, render, to_date, to_dec, to_int

router = APIRouter(prefix="/purchases", route_class=TransactionalRoute)


def _context(session: Session) -> dict:
    return {
        "suppliers": list(
            session.scalars(
                select(Partner)
                .where(Partner.is_active.is_(True), Partner.kind.in_(("supplier", "both")))
                .order_by(Partner.name)
            )
        ),
        "products": list(
            session.scalars(
                select(Product).where(Product.is_active.is_(True)).order_by(Product.name)
            )
        ),
        "warehouses": list(
            session.scalars(
                select(Warehouse).where(Warehouse.is_active.is_(True)).order_by(Warehouse.name)
            )
        ),
    }


# --------------------------------------------------------------------------
# Заказы поставщикам
# --------------------------------------------------------------------------


@router.get("")
async def index(request: Request, session: Session = Depends(get_session)):
    status = request.query_params.get("status", "").strip()
    stmt = select(PurchaseOrder)
    if status == "open":
        stmt = stmt.where(PurchaseOrder.status.in_(("draft", "sent", "partial")))
    elif status:
        stmt = stmt.where(PurchaseOrder.status == status)

    orders = list(session.scalars(stmt.order_by(PurchaseOrder.id.desc())))
    return render(
        request,
        "purchases/list.html",
        title="Заказы поставщикам",
        orders=orders,
        status=status,
        total=sum((o.amount for o in orders), to_dec("0")),
    )


@router.get("/new")
async def new(request: Request, session: Session = Depends(get_session)):
    return render(
        request, "purchases/form.html", title="Новый заказ", order=None, **_context(session)
    )


@router.post("/new")
async def create(request: Request, session: Session = Depends(get_session)):
    form = await request.form()
    supplier_id = to_int(form.get("supplier_id"))
    warehouse_id = to_int(form.get("warehouse_id"))
    if not supplier_id or not warehouse_id:
        return redirect("/purchases/new", err="Выберите поставщика и склад")

    order = PurchaseOrder(
        number=next_number(session, "po"),
        date=to_date(form.get("date"), dt.date.today()),
        supplier_id=supplier_id,
        warehouse_id=warehouse_id,
        status=str(form.get("status", "draft")),
        expected_date=to_date(form.get("expected_date")),
        note=str(form.get("note", "")).strip(),
    )
    session.add(order)
    session.flush()
    _save_order_items(session, order, form)

    return redirect(f"/purchases/{order.id}", ok=f"Заказ {order.number} создан")


# --------------------------------------------------------------------------
# Поступления (маршруты объявлены до /{order_id}, иначе перехватит числовой роут)
# --------------------------------------------------------------------------


@router.get("/receipts")
async def receipts(request: Request, session: Session = Depends(get_session)):
    rows = list(session.scalars(select(Receipt).order_by(Receipt.id.desc())))
    return render(
        request,
        "purchases/receipts.html",
        title="Поступления",
        rows=rows,
        total=sum((r.amount for r in rows), to_dec("0")),
    )


@router.get("/receipts/new")
async def receipt_new(request: Request, session: Session = Depends(get_session)):
    return render(
        request,
        "purchases/receipt_form.html",
        title="Поступление на склад",
        order=None,
        lines=[],
        **_context(session),
    )


@router.post("/receipts/new")
async def receipt_create(request: Request, session: Session = Depends(get_session)):
    form = await request.form()
    return _post_receipt(session, form, order=None, back="/purchases/receipts/new")


@router.get("/receipts/{receipt_id}")
async def receipt_card(request: Request, receipt_id: int, session: Session = Depends(get_session)):
    receipt = session.get(Receipt, receipt_id)
    if receipt is None:
        return redirect("/purchases/receipts", err="Поступление не найдено")
    return render(
        request,
        "purchases/receipt_card.html",
        title=f"Поступление {receipt.number}",
        receipt=receipt,
    )


# --------------------------------------------------------------------------
# Карточка заказа
# --------------------------------------------------------------------------


@router.get("/{order_id}")
async def card(request: Request, order_id: int, session: Session = Depends(get_session)):
    order = session.get(PurchaseOrder, order_id)
    if order is None:
        return redirect("/purchases", err="Заказ не найден")

    linked = list(
        session.scalars(select(Receipt).where(Receipt.order_id == order.id).order_by(Receipt.id))
    )
    return render(
        request,
        "purchases/form.html",
        title=f"Заказ {order.number}",
        order=order,
        receipts=linked,
        **_context(session),
    )


@router.post("/{order_id}")
async def update(request: Request, order_id: int, session: Session = Depends(get_session)):
    order = session.get(PurchaseOrder, order_id)
    if order is None:
        return redirect("/purchases", err="Заказ не найден")
    if order.status in ("received", "cancelled"):
        return redirect(f"/purchases/{order_id}", err="Закрытый заказ менять нельзя")

    form = await request.form()
    order.date = to_date(form.get("date"), order.date)
    order.supplier_id = to_int(form.get("supplier_id"), order.supplier_id)
    order.warehouse_id = to_int(form.get("warehouse_id"), order.warehouse_id)
    order.expected_date = to_date(form.get("expected_date"))
    order.note = str(form.get("note", "")).strip()
    _save_order_items(session, order, form)

    return redirect(f"/purchases/{order_id}", ok="Заказ сохранён")


@router.post("/{order_id}/status")
async def set_status(request: Request, order_id: int, session: Session = Depends(get_session)):
    order = session.get(PurchaseOrder, order_id)
    if order is None:
        return redirect("/purchases", err="Заказ не найден")

    form = await request.form()
    status = str(form.get("status", "")).strip()
    if status not in ("draft", "sent", "cancelled"):
        return redirect(f"/purchases/{order_id}", err="Такой статус вручную не ставится")
    order.status = status
    return redirect(f"/purchases/{order_id}", ok="Статус обновлён")


@router.post("/{order_id}/delete")
async def delete(request: Request, order_id: int, session: Session = Depends(get_session)):
    order = session.get(PurchaseOrder, order_id)
    if order is None:
        return redirect("/purchases", err="Заказ не найден")
    if any(i.qty_received for i in order.items):
        return redirect(
            f"/purchases/{order_id}", err="По заказу уже есть поступления — удалить нельзя"
        )
    number = order.number
    session.delete(order)
    return redirect("/purchases", ok=f"Заказ {number} удалён")


@router.get("/{order_id}/receive")
async def receive_form(request: Request, order_id: int, session: Session = Depends(get_session)):
    order = session.get(PurchaseOrder, order_id)
    if order is None:
        return redirect("/purchases", err="Заказ не найден")

    lines = [
        {"product": item.product, "qty": item.qty_pending, "price": item.price}
        for item in order.items
        if item.qty_pending > 0
    ]
    if not lines:
        return redirect(f"/purchases/{order_id}", err="По заказу всё уже получено")

    return render(
        request,
        "purchases/receipt_form.html",
        title=f"Поступление по заказу {order.number}",
        order=order,
        lines=lines,
        **_context(session),
    )


@router.post("/{order_id}/receive")
async def receive_post(request: Request, order_id: int, session: Session = Depends(get_session)):
    order = session.get(PurchaseOrder, order_id)
    if order is None:
        return redirect("/purchases", err="Заказ не найден")
    form = await request.form()
    return _post_receipt(session, form, order=order, back=f"/purchases/{order_id}/receive")


# --------------------------------------------------------------------------
# Внутреннее
# --------------------------------------------------------------------------


def _post_receipt(session: Session, form, order: PurchaseOrder | None, back: str):
    warehouse_id = to_int(form.get("warehouse_id")) or (order.warehouse_id if order else 0)
    if not warehouse_id:
        return redirect(back, err="Выберите склад")

    supplier_id = to_int(form.get("supplier_id"), 0) or (order.supplier_id if order else None)

    receipt = Receipt(
        number=next_number(session, "receipt"),
        date=to_date(form.get("date"), dt.date.today()),
        supplier_id=supplier_id,
        order_id=order.id if order else None,
        warehouse_id=warehouse_id,
        note=str(form.get("note", "")).strip(),
    )
    session.add(receipt)
    session.flush()

    product_ids = form.getlist("item_product_id")
    quantities = form.getlist("item_qty")
    prices = form.getlist("item_price")
    conditions = form.getlist("item_condition")
    warranties = form.getlist("item_warranty")
    serials = form.getlist("item_serials")

    added = 0
    for index, raw_id in enumerate(product_ids):
        product_id = to_int(raw_id)
        qty = to_int(quantities[index], 0) if index < len(quantities) else 0
        if not product_id or qty <= 0:
            continue
        session.add(
            ReceiptItem(
                receipt_id=receipt.id,
                product_id=product_id,
                qty=qty,
                price=to_dec(prices[index]) if index < len(prices) else to_dec("0"),
                condition=str(conditions[index]) if index < len(conditions) else "new",
                warranty_months=to_int(warranties[index], 0) if index < len(warranties) else 0,
                serials_raw=str(serials[index]) if index < len(serials) else "",
            )
        )
        added += 1

    if not added:
        session.rollback()
        return redirect(back, err="Не заполнено ни одной строки поступления")

    session.flush()
    try:
        created = service.post_receipt(session, receipt)
    except StockError as exc:
        session.rollback()
        return redirect(back, err=str(exc))

    detail = f", заведено экземпляров: {created}" if created else ""
    return redirect(
        f"/purchases/receipts/{receipt.id}",
        ok=f"Поступление {receipt.number} проведено{detail}",
    )


def _save_order_items(session: Session, order: PurchaseOrder, form) -> None:
    product_ids = form.getlist("item_product_id")
    quantities = form.getlist("item_qty")
    prices = form.getlist("item_price")

    received = {i.product_id: i.qty_received for i in order.items}
    for existing in list(order.items):
        session.delete(existing)
    session.flush()

    for index, raw_id in enumerate(product_ids):
        product_id = to_int(raw_id)
        if not product_id:
            continue
        qty = to_int(quantities[index], 1) if index < len(quantities) else 1
        if qty <= 0:
            continue
        session.add(
            PurchaseOrderItem(
                order_id=order.id,
                product_id=product_id,
                qty=qty,
                qty_received=received.get(product_id, 0),
                price=to_dec(prices[index]) if index < len(prices) else to_dec("0"),
            )
        )
    session.flush()
