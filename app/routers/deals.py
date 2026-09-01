"""Сделки: воронка, позиции, резерв и отгрузка."""

from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import TransactionalRoute, get_session
from app.models import (
    DEAL_STAGES,
    Deal,
    DealItem,
    Document,
    OPEN_DEAL_STAGES,
    Partner,
    Product,
    Reservation,
    Warehouse,
)
from app.services import sales, stock
from app.services.numbering import next_number
from app.services.stock import StockError
from app.web import redirect, render, to_bool, to_date, to_dec, to_int

router = APIRouter(prefix="/deals", route_class=TransactionalRoute)


def _context(session: Session) -> dict:
    return {
        "partners": list(
            session.scalars(
                select(Partner)
                .where(Partner.is_active.is_(True), Partner.kind.in_(("client", "both")))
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


@router.get("")
async def index(request: Request, session: Session = Depends(get_session)):
    params = request.query_params
    stage = params.get("stage", "").strip()
    search = params.get("q", "").strip()

    stmt = select(Deal)
    if stage == "open":
        stmt = stmt.where(Deal.stage.in_(OPEN_DEAL_STAGES))
    elif stage:
        stmt = stmt.where(Deal.stage == stage)
    if search:
        like = f"%{search}%"
        stmt = stmt.where(
            Deal.number.ilike(like)
            | Deal.title.ilike(like)
            | Deal.partner.has(Partner.name.ilike(like))
        )

    deals = list(session.scalars(stmt.order_by(Deal.id.desc())))
    return render(
        request,
        "deals/list.html",
        title="Сделки",
        deals=deals,
        stage=stage,
        search=search,
        total=sum((d.amount for d in deals), to_dec("0")),
    )


@router.get("/board")
async def board(request: Request, session: Session = Depends(get_session)):
    columns = []
    for code, label in DEAL_STAGES.items():
        deals = list(
            session.scalars(select(Deal).where(Deal.stage == code).order_by(Deal.id.desc()))
        )
        columns.append(
            {
                "code": code,
                "label": label,
                "deals": deals,
                "total": sum((d.amount for d in deals), to_dec("0")),
            }
        )
    return render(request, "deals/board.html", title="Воронка", columns=columns)


@router.get("/new")
async def new(request: Request, session: Session = Depends(get_session)):
    partner_id = to_int(request.query_params.get("partner"), 0) or None
    return render(
        request,
        "deals/form.html",
        title="Новая сделка",
        deal=None,
        preset_partner_id=partner_id,
        reservations=[],
        documents=[],
        shortages=[],
        **_context(session),
    )


@router.post("/new")
async def create(request: Request, session: Session = Depends(get_session)):
    form = await request.form()
    partner_id = to_int(form.get("partner_id"))
    if not partner_id:
        return redirect("/deals/new", err="Выберите клиента")

    deal = Deal(
        number=next_number(session, "deal"),
        title=str(form.get("title", "")).strip(),
        partner_id=partner_id,
        stage=str(form.get("stage", "new")),
        manager=str(form.get("manager", "")).strip(),
        warehouse_id=to_int(form.get("warehouse_id"), 0) or None,
        expected_close=to_date(form.get("expected_close")),
        note=str(form.get("note", "")).strip(),
    )
    session.add(deal)
    session.flush()
    _save_items(session, deal, form)

    return redirect(f"/deals/{deal.id}", ok=f"Сделка {deal.number} создана")


@router.get("/{deal_id}")
async def card(request: Request, deal_id: int, session: Session = Depends(get_session)):
    deal = session.get(Deal, deal_id)
    if deal is None:
        return redirect("/deals", err="Сделка не найдена")

    reservations = list(
        session.scalars(
            select(Reservation).where(
                Reservation.deal_id == deal.id, Reservation.is_active.is_(True)
            )
        )
    )
    documents = list(
        session.scalars(
            select(Document).where(Document.deal_id == deal.id).order_by(Document.id.desc())
        )
    )

    availability = []
    if deal.is_open and deal.items:
        warehouse_id = deal.warehouse_id
        for item in deal.items:
            availability.append(
                {
                    "item": item,
                    "free": stock.available(session, item.product, warehouse_id),
                    "on_hand": stock.on_hand(session, item.product, warehouse_id),
                }
            )

    return render(
        request,
        "deals/form.html",
        title=f"Сделка {deal.number}",
        deal=deal,
        preset_partner_id=deal.partner_id,
        reservations=reservations,
        documents=documents,
        availability=availability,
        shortages=sales.check_availability(session, deal) if deal.is_open else [],
        sold_units=sales.sold_units(session, deal) if deal.stage in ("shipped", "won") else [],
        **_context(session),
    )


@router.post("/{deal_id}")
async def update(request: Request, deal_id: int, session: Session = Depends(get_session)):
    deal = session.get(Deal, deal_id)
    if deal is None:
        return redirect("/deals", err="Сделка не найдена")
    if deal.stage == "shipped":
        return redirect(f"/deals/{deal_id}", err="Отгруженную сделку менять нельзя")

    form = await request.form()
    deal.title = str(form.get("title", "")).strip()
    deal.partner_id = to_int(form.get("partner_id"), deal.partner_id)
    deal.manager = str(form.get("manager", "")).strip()
    deal.warehouse_id = to_int(form.get("warehouse_id"), 0) or None
    deal.expected_close = to_date(form.get("expected_close"))
    deal.paid = to_bool(form.get("paid"))
    deal.note = str(form.get("note", "")).strip()

    had_reservation = bool(
        session.scalar(
            select(Reservation).where(
                Reservation.deal_id == deal.id, Reservation.is_active.is_(True)
            )
        )
    )
    _save_items(session, deal, form)

    if had_reservation:
        try:
            sales.reserve(session, deal)
        except StockError as exc:
            sales.release(session, deal)
            return redirect(
                f"/deals/{deal_id}",
                err=f"Позиции сохранены, но резерв снят: {exc}",
            )

    return redirect(f"/deals/{deal_id}", ok="Сделка сохранена")


@router.post("/{deal_id}/stage")
async def change_stage(request: Request, deal_id: int, session: Session = Depends(get_session)):
    deal = session.get(Deal, deal_id)
    if deal is None:
        return redirect("/deals", err="Сделка не найдена")

    form = await request.form()
    stage = str(form.get("stage", "")).strip()
    if stage not in DEAL_STAGES:
        return redirect(f"/deals/{deal_id}", err="Неизвестная стадия")

    if stage == "shipped" and deal.stage != "shipped":
        return redirect(
            f"/deals/{deal_id}",
            err="Стадия «Отгружено» ставится кнопкой «Отгрузить» — она списывает товар",
        )

    if stage == "lost":
        released = sales.release(session, deal)
        deal.closed_at = dt.date.today()
        deal.stage = stage
        note = f", снято броней: {released}" if released else ""
        return redirect(f"/deals/{deal_id}", ok=f"Сделка проиграна{note}")

    if stage == "won":
        deal.closed_at = dt.date.today()

    deal.stage = stage
    return redirect(f"/deals/{deal_id}", ok=f"Стадия: {DEAL_STAGES[stage]}")


@router.post("/{deal_id}/reserve")
async def reserve(request: Request, deal_id: int, session: Session = Depends(get_session)):
    deal = session.get(Deal, deal_id)
    if deal is None:
        return redirect("/deals", err="Сделка не найдена")

    try:
        sales.reserve(session, deal)
    except StockError as exc:
        session.rollback()
        return redirect(f"/deals/{deal_id}", err=str(exc))

    return redirect(f"/deals/{deal_id}", ok="Товар зарезервирован под сделку")


@router.post("/{deal_id}/release")
async def release(request: Request, deal_id: int, session: Session = Depends(get_session)):
    deal = session.get(Deal, deal_id)
    if deal is None:
        return redirect("/deals", err="Сделка не найдена")

    count = sales.release(session, deal)
    return redirect(
        f"/deals/{deal_id}",
        ok=f"Резерв снят ({count})" if count else "Активных резервов не было",
    )


@router.post("/{deal_id}/ship")
async def ship(request: Request, deal_id: int, session: Session = Depends(get_session)):
    deal = session.get(Deal, deal_id)
    if deal is None:
        return redirect("/deals", err="Сделка не найдена")

    try:
        cost = sales.ship(session, deal)
    except StockError as exc:
        session.rollback()
        return redirect(f"/deals/{deal_id}", err=str(exc))

    return redirect(
        f"/deals/{deal_id}",
        ok=f"Отгружено. Себестоимость {cost} ₽, маржа {deal.margin} ₽",
    )


@router.post("/{deal_id}/delete")
async def delete(request: Request, deal_id: int, session: Session = Depends(get_session)):
    deal = session.get(Deal, deal_id)
    if deal is None:
        return redirect("/deals", err="Сделка не найдена")
    if deal.stage == "shipped":
        return redirect(
            f"/deals/{deal_id}", err="Отгруженную сделку удалять нельзя — она изменила склад"
        )

    sales.release(session, deal)
    number = deal.number
    session.delete(deal)
    return redirect("/deals", ok=f"Сделка {number} удалена")


def _save_items(session: Session, deal: Deal, form) -> None:
    """Переписывает позиции сделки из формы."""
    product_ids = form.getlist("item_product_id")
    quantities = form.getlist("item_qty")
    prices = form.getlist("item_price")
    discounts = form.getlist("item_discount")

    kept_costs = {item.product_id: item.cost for item in deal.items}
    for existing in list(deal.items):
        session.delete(existing)
    session.flush()

    for index, raw_id in enumerate(product_ids):
        product_id = to_int(raw_id)
        if not product_id:
            continue
        product = session.get(Product, product_id)
        if product is None:
            continue

        qty = to_int(quantities[index], 1) if index < len(quantities) else 1
        if qty <= 0:
            continue
        price = to_dec(prices[index]) if index < len(prices) else product.sale_price
        if price == 0:
            price = product.sale_price

        session.add(
            DealItem(
                deal_id=deal.id,
                product_id=product.id,
                qty=qty,
                price=price,
                cost=kept_costs.get(product.id, stock.unit_cost(session, product)),
                discount_pct=to_int(discounts[index], 0) if index < len(discounts) else 0,
            )
        )

    session.flush()
