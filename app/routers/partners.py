"""Контрагенты: клиенты и поставщики."""

from __future__ import annotations

from decimal import Decimal

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import TransactionalRoute, get_session
from app.models import Contact, Deal, Partner, PurchaseOrder
from app.web import redirect, render, to_bool, to_int

router = APIRouter(prefix="/partners", route_class=TransactionalRoute)

FIELDS = [
    "name", "full_name", "inn", "kpp", "ogrn", "legal_address", "actual_address",
    "bank_name", "bank_bik", "bank_account", "corr_account", "phone", "email",
    "site", "note",
]


@router.get("")
async def index(request: Request, session: Session = Depends(get_session)):
    params = request.query_params
    search = params.get("q", "").strip()
    kind = params.get("kind", "").strip()

    stmt = select(Partner).where(Partner.is_active.is_(True))
    if search:
        like = f"%{search}%"
        stmt = stmt.where(
            Partner.name.ilike(like) | Partner.inn.ilike(like) | Partner.email.ilike(like)
        )
    if kind == "client":
        stmt = stmt.where(Partner.kind.in_(("client", "both")))
    elif kind == "supplier":
        stmt = stmt.where(Partner.kind.in_(("supplier", "both")))

    partners = list(session.scalars(stmt.order_by(Partner.name)))
    rows = []
    for partner in partners:
        deals = list(session.scalars(select(Deal).where(Deal.partner_id == partner.id)))
        won = [d for d in deals if d.stage in ("shipped", "won")]
        rows.append(
            {
                "partner": partner,
                "deals": len(deals),
                "revenue": sum((d.amount for d in won), Decimal("0.00")),
            }
        )

    return render(
        request,
        "partners/list.html",
        title="Контрагенты",
        rows=rows,
        search=search,
        kind=kind,
    )


@router.get("/new")
async def new(request: Request):
    return render(request, "partners/form.html", title="Новый контрагент", partner=None)


@router.post("/new")
async def create(request: Request, session: Session = Depends(get_session)):
    form = await request.form()
    name = str(form.get("name", "")).strip()
    if not name:
        return redirect("/partners/new", err="Укажите название контрагента")

    partner = Partner(name=name)
    _apply(partner, form)
    session.add(partner)
    session.flush()
    return redirect(f"/partners/{partner.id}", ok=f"Контрагент «{name}» создан")


@router.get("/{partner_id}")
async def card(request: Request, partner_id: int, session: Session = Depends(get_session)):
    partner = session.get(Partner, partner_id)
    if partner is None:
        return redirect("/partners", err="Контрагент не найден")

    deals = list(
        session.scalars(
            select(Deal).where(Deal.partner_id == partner.id).order_by(Deal.id.desc())
        )
    )
    orders = list(
        session.scalars(
            select(PurchaseOrder)
            .where(PurchaseOrder.supplier_id == partner.id)
            .order_by(PurchaseOrder.id.desc())
        )
    )
    return render(
        request,
        "partners/card.html",
        title=partner.name,
        partner=partner,
        deals=deals,
        orders=orders,
    )


@router.get("/{partner_id}/edit")
async def edit(request: Request, partner_id: int, session: Session = Depends(get_session)):
    partner = session.get(Partner, partner_id)
    if partner is None:
        return redirect("/partners", err="Контрагент не найден")
    return render(
        request, "partners/form.html", title=f"Правка · {partner.name}", partner=partner
    )


@router.post("/{partner_id}/edit")
async def update(request: Request, partner_id: int, session: Session = Depends(get_session)):
    partner = session.get(Partner, partner_id)
    if partner is None:
        return redirect("/partners", err="Контрагент не найден")
    form = await request.form()
    _apply(partner, form)
    return redirect(f"/partners/{partner.id}", ok="Изменения сохранены")


@router.post("/{partner_id}/contacts")
async def add_contact(request: Request, partner_id: int, session: Session = Depends(get_session)):
    partner = session.get(Partner, partner_id)
    if partner is None:
        return redirect("/partners", err="Контрагент не найден")

    form = await request.form()
    name = str(form.get("name", "")).strip()
    if not name:
        return redirect(f"/partners/{partner_id}", err="Укажите имя контакта")

    session.add(
        Contact(
            partner_id=partner.id,
            name=name,
            position=str(form.get("position", "")).strip(),
            phone=str(form.get("phone", "")).strip(),
            email=str(form.get("email", "")).strip(),
            note=str(form.get("note", "")).strip(),
        )
    )
    return redirect(f"/partners/{partner_id}", ok=f"Контакт «{name}» добавлен")


@router.post("/{partner_id}/contacts/{contact_id}/delete")
async def delete_contact(
    request: Request, partner_id: int, contact_id: int, session: Session = Depends(get_session)
):
    contact = session.get(Contact, contact_id)
    if contact is not None and contact.partner_id == partner_id:
        session.delete(contact)
        return redirect(f"/partners/{partner_id}", ok="Контакт удалён")
    return redirect(f"/partners/{partner_id}", err="Контакт не найден")


@router.post("/{partner_id}/archive")
async def archive(request: Request, partner_id: int, session: Session = Depends(get_session)):
    partner = session.get(Partner, partner_id)
    if partner is None:
        return redirect("/partners", err="Контрагент не найден")
    partner.is_active = not partner.is_active
    return redirect(
        "/partners",
        ok=f"«{partner.name}» {'возвращён в работу' if partner.is_active else 'скрыт'}",
    )


def _apply(partner: Partner, form) -> None:
    for field in FIELDS:
        value = form.get(field)
        if value is not None:
            setattr(partner, field, str(value).strip())
    kind = str(form.get("kind", "client")).strip()
    partner.kind = kind if kind in ("client", "supplier", "both") else "client"
    if form.get("is_active") is not None:
        partner.is_active = to_bool(form.get("is_active"))
