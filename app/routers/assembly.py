"""Сборка серверов из комплектующих."""

from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import TransactionalRoute, get_session
from app.models import Assembly, AssemblyComponent, Category, Product, SerialUnit, Warehouse
from app.services import assembly as service
from app.services.numbering import next_number
from app.services.stock import StockError
from app.web import redirect, render, to_date, to_dec, to_int

router = APIRouter(prefix="/assembly", route_class=TransactionalRoute)


def _context(session: Session) -> dict:
    products = list(
        session.scalars(select(Product).where(Product.is_active.is_(True)).order_by(Product.name))
    )
    assemblable_ids = {
        c.id for c in session.scalars(select(Category).where(Category.is_assemblable.is_(True)))
    }
    return {
        "products": products,
        "result_products": [
            p for p in products if p.track_serial and (not assemblable_ids or p.category_id in assemblable_ids)
        ] or [p for p in products if p.track_serial],
        "warehouses": list(
            session.scalars(
                select(Warehouse).where(Warehouse.is_active.is_(True)).order_by(Warehouse.name)
            )
        ),
    }


@router.get("")
async def index(request: Request, session: Session = Depends(get_session)):
    status = request.query_params.get("status", "").strip()
    stmt = select(Assembly)
    if status:
        stmt = stmt.where(Assembly.status == status)
    rows = list(session.scalars(stmt.order_by(Assembly.id.desc())))
    return render(
        request, "assembly/list.html", title="Сборки", rows=rows, status=status
    )


@router.get("/new")
async def new(request: Request, session: Session = Depends(get_session)):
    return render(
        request,
        "assembly/form.html",
        title="Новая сборка",
        assembly=None,
        result_unit=None,
        **_context(session),
    )


@router.post("/new")
async def create(request: Request, session: Session = Depends(get_session)):
    form = await request.form()
    result_product_id = to_int(form.get("result_product_id"))
    warehouse_id = to_int(form.get("warehouse_id"))

    if not result_product_id or not warehouse_id:
        return redirect("/assembly/new", err="Выберите собираемую позицию и склад")

    assembly = Assembly(
        number=next_number(session, "assembly"),
        date=to_date(form.get("date"), dt.date.today()),
        status="draft",
        result_product_id=result_product_id,
        result_serial=str(form.get("result_serial", "")).strip(),
        result_condition=str(form.get("result_condition", "refurb")),
        warehouse_id=warehouse_id,
        labor_cost=to_dec(form.get("labor_cost")),
        note=str(form.get("note", "")).strip(),
    )
    session.add(assembly)
    session.flush()

    try:
        _save_components(session, assembly, form)
    except StockError as exc:
        session.rollback()
        return redirect("/assembly/new", err=str(exc))

    return redirect(f"/assembly/{assembly.id}", ok=f"Сборка {assembly.number} создана")


@router.get("/{assembly_id}")
async def card(request: Request, assembly_id: int, session: Session = Depends(get_session)):
    assembly = session.get(Assembly, assembly_id)
    if assembly is None:
        return redirect("/assembly", err="Сборка не найдена")

    return render(
        request,
        "assembly/form.html",
        title=f"Сборка {assembly.number}",
        assembly=assembly,
        result_unit=service.result_unit(session, assembly),
        estimated=service.estimate_cost(assembly),
        **_context(session),
    )


@router.post("/{assembly_id}")
async def update(request: Request, assembly_id: int, session: Session = Depends(get_session)):
    assembly = session.get(Assembly, assembly_id)
    if assembly is None:
        return redirect("/assembly", err="Сборка не найдена")
    if assembly.status != "draft":
        return redirect(
            f"/assembly/{assembly_id}", err="Менять можно только черновик сборки"
        )

    form = await request.form()
    assembly.date = to_date(form.get("date"), assembly.date)
    assembly.result_product_id = to_int(form.get("result_product_id"), assembly.result_product_id)
    assembly.result_serial = str(form.get("result_serial", "")).strip()
    assembly.result_condition = str(form.get("result_condition", assembly.result_condition))
    assembly.warehouse_id = to_int(form.get("warehouse_id"), assembly.warehouse_id)
    assembly.labor_cost = to_dec(form.get("labor_cost"))
    assembly.note = str(form.get("note", "")).strip()

    try:
        _save_components(session, assembly, form)
    except StockError as exc:
        session.rollback()
        return redirect(f"/assembly/{assembly_id}", err=str(exc))

    return redirect(f"/assembly/{assembly_id}", ok="Черновик сохранён")


@router.post("/{assembly_id}/build")
async def build(request: Request, assembly_id: int, session: Session = Depends(get_session)):
    assembly = session.get(Assembly, assembly_id)
    if assembly is None:
        return redirect("/assembly", err="Сборка не найдена")

    try:
        unit = service.build(session, assembly)
    except StockError as exc:
        session.rollback()
        return redirect(f"/assembly/{assembly_id}", err=str(exc))

    return redirect(
        f"/assembly/{assembly_id}",
        ok=f"Сервер собран: S/N {unit.serial_number}, себестоимость {assembly.total_cost} ₽",
    )


@router.post("/{assembly_id}/disassemble")
async def disassemble(request: Request, assembly_id: int, session: Session = Depends(get_session)):
    assembly = session.get(Assembly, assembly_id)
    if assembly is None:
        return redirect("/assembly", err="Сборка не найдена")

    try:
        service.disassemble(session, assembly)
    except StockError as exc:
        session.rollback()
        return redirect(f"/assembly/{assembly_id}", err=str(exc))

    return redirect(
        f"/assembly/{assembly_id}", ok="Сервер разобран, комплектующие вернулись на склад"
    )


@router.post("/{assembly_id}/delete")
async def delete(request: Request, assembly_id: int, session: Session = Depends(get_session)):
    assembly = session.get(Assembly, assembly_id)
    if assembly is None:
        return redirect("/assembly", err="Сборка не найдена")
    if assembly.status != "draft":
        return redirect(
            f"/assembly/{assembly_id}",
            err="Удалить можно только черновик — проведённую сборку разберите",
        )
    number = assembly.number
    session.delete(assembly)
    return redirect("/assembly", ok=f"Черновик {number} удалён")


def _save_components(session: Session, assembly: Assembly, form) -> None:
    """Переписывает состав сборки из формы."""
    product_ids = form.getlist("item_product_id")
    serials = form.getlist("item_serial")
    quantities = form.getlist("item_qty")

    for existing in list(assembly.components):
        session.delete(existing)
    session.flush()

    used_serials: set[int] = set()
    for index, raw_id in enumerate(product_ids):
        product_id = to_int(raw_id)
        if not product_id:
            continue
        product = session.get(Product, product_id)
        if product is None:
            continue

        serial = str(serials[index]).strip() if index < len(serials) else ""
        qty = to_int(quantities[index], 1) if index < len(quantities) else 1

        component = AssemblyComponent(assembly_id=assembly.id, product_id=product.id)

        if product.track_serial:
            if not serial:
                raise StockError(
                    f"«{product.name}» учитывается по S/N — укажите серийный номер компонента."
                )
            unit = session.scalar(
                select(SerialUnit).where(
                    SerialUnit.product_id == product.id,
                    SerialUnit.serial_number == serial,
                )
            )
            if unit is None:
                raise StockError(f"S/N «{serial}» ({product.name}) не найден на складе.")
            if unit.id in used_serials:
                raise StockError(f"S/N «{serial}» указан в сборке дважды.")
            if unit.status != "in_stock":
                raise StockError(
                    f"S/N «{serial}» недоступен: статус «{unit.status}»."
                )
            used_serials.add(unit.id)
            component.serial_unit_id = unit.id
            component.qty = 1
            component.cost = unit.cost
        else:
            if qty <= 0:
                raise StockError(f"«{product.name}»: количество должно быть больше нуля.")
            component.qty = qty

        session.add(component)

    session.flush()
