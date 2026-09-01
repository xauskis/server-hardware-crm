"""Склад: остатки, экземпляры, движения, приход/списание/перемещение."""

from __future__ import annotations

import datetime as dt
import io

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import TransactionalRoute, get_session
from app.models import Assembly, Category, Product, SerialUnit, StockMove, Warehouse
from app.services import assembly as assembly_service
from app.services import purchase, stock
from app.services.stock import StockError
from app.web import redirect, render, to_date, to_dec, to_int

router = APIRouter(prefix="/stock", route_class=TransactionalRoute)


def _context(session: Session) -> dict:
    return {
        "warehouses": list(
            session.scalars(
                select(Warehouse).where(Warehouse.is_active.is_(True)).order_by(Warehouse.name)
            )
        ),
        "products": list(
            session.scalars(
                select(Product).where(Product.is_active.is_(True)).order_by(Product.name)
            )
        ),
    }


# --------------------------------------------------------------------------
# Просмотр
# --------------------------------------------------------------------------


@router.get("")
async def balances(request: Request, session: Session = Depends(get_session)):
    params = request.query_params
    warehouse_id = to_int(params.get("warehouse"), 0) or None
    category_id = to_int(params.get("category"), 0) or None
    search = params.get("q", "").strip()
    show_zero = params.get("zero") == "1"

    rows = stock.balances(
        session,
        warehouse_id=warehouse_id,
        only_nonzero=not show_zero,
        search=search,
        category_id=category_id,
    )
    total_value = sum((r.total_cost for r in rows), to_dec("0"))

    return render(
        request,
        "stock/balances.html",
        title="Остатки",
        rows=rows,
        total_value=total_value,
        total_qty=sum(r.on_hand for r in rows),
        warehouse_id=warehouse_id,
        category_id=category_id,
        search=search,
        show_zero=show_zero,
        categories=list(session.scalars(select(Category).order_by(Category.sort_order))),
        **_context(session),
    )


@router.get("/units")
async def units(request: Request, session: Session = Depends(get_session)):
    params = request.query_params
    search = params.get("q", "").strip()
    status = params.get("status", "").strip()
    condition = params.get("condition", "").strip()
    warehouse_id = to_int(params.get("warehouse"), 0) or None

    stmt = select(SerialUnit)
    if search:
        like = f"%{search}%"
        stmt = stmt.where(
            SerialUnit.serial_number.ilike(like)
            | SerialUnit.product.has(Product.name.ilike(like))
            | SerialUnit.product.has(Product.sku.ilike(like))
        )
    if status:
        stmt = stmt.where(SerialUnit.status == status)
    else:
        stmt = stmt.where(SerialUnit.status.in_(("in_stock", "reserved", "in_assembly")))
    if condition:
        stmt = stmt.where(SerialUnit.condition == condition)
    if warehouse_id:
        stmt = stmt.where(SerialUnit.warehouse_id == warehouse_id)

    rows = list(session.scalars(stmt.order_by(SerialUnit.id.desc()).limit(500)))

    return render(
        request,
        "stock/units.html",
        title="Экземпляры",
        rows=rows,
        search=search,
        status=status,
        condition=condition,
        warehouse_id=warehouse_id,
        **_context(session),
    )


@router.get("/units/{unit_id}")
async def unit_card(request: Request, unit_id: int, session: Session = Depends(get_session)):
    unit = session.get(SerialUnit, unit_id)
    if unit is None:
        return redirect("/stock/units", err="Экземпляр не найден")

    moves = list(
        session.scalars(
            select(StockMove)
            .where(StockMove.serial_unit_id == unit.id)
            .order_by(StockMove.id.desc())
        )
    )
    built_from = session.get(Assembly, unit.produced_by_id) if unit.produced_by_id else None

    return render(
        request,
        "stock/unit_card.html",
        title=f"S/N {unit.serial_number}",
        unit=unit,
        moves=moves,
        built_from=built_from,
        parent=assembly_service.parent_assembly(session, unit),
        **_context(session),
    )


@router.post("/units/{unit_id}")
async def update_unit(request: Request, unit_id: int, session: Session = Depends(get_session)):
    unit = session.get(SerialUnit, unit_id)
    if unit is None:
        return redirect("/stock/units", err="Экземпляр не найден")

    form = await request.form()
    unit.condition = str(form.get("condition", unit.condition))
    unit.warranty_until = to_date(form.get("warranty_until"), unit.warranty_until)
    unit.note = str(form.get("note", "")).strip()
    return redirect(f"/stock/units/{unit_id}", ok="Экземпляр обновлён")


@router.get("/moves")
async def moves(request: Request, session: Session = Depends(get_session)):
    params = request.query_params
    move_type = params.get("type", "").strip()
    warehouse_id = to_int(params.get("warehouse"), 0) or None
    date_from = to_date(params.get("from"), dt.date.today() - dt.timedelta(days=30))
    date_to = to_date(params.get("to"), dt.date.today())

    stmt = select(StockMove).where(
        StockMove.doc_date >= date_from, StockMove.doc_date <= date_to
    )
    if move_type:
        stmt = stmt.where(StockMove.move_type == move_type)
    if warehouse_id:
        stmt = stmt.where(
            (StockMove.warehouse_from_id == warehouse_id)
            | (StockMove.warehouse_to_id == warehouse_id)
        )

    rows = list(session.scalars(stmt.order_by(StockMove.id.desc()).limit(500)))

    return render(
        request,
        "stock/moves.html",
        title="Движения",
        rows=rows,
        move_type=move_type,
        warehouse_id=warehouse_id,
        date_from=date_from,
        date_to=date_to,
        **_context(session),
    )


# --------------------------------------------------------------------------
# Операции
# --------------------------------------------------------------------------


@router.get("/receive")
async def receive_form(request: Request, session: Session = Depends(get_session)):
    return render(
        request, "stock/receive.html", title="Приход на склад", **_context(session)
    )


@router.post("/receive")
async def receive_post(request: Request, session: Session = Depends(get_session)):
    form = await request.form()
    product = session.get(Product, to_int(form.get("product_id")))
    warehouse_id = to_int(form.get("warehouse_id"))
    qty = to_int(form.get("qty"), 1)

    if product is None or not warehouse_id:
        return redirect("/stock/receive", err="Выберите позицию и склад")
    if qty <= 0:
        return redirect("/stock/receive", err="Количество должно быть больше нуля")

    date = to_date(form.get("date"), dt.date.today())
    months = to_int(form.get("warranty_months"), 0)

    try:
        stock.receive(
            session,
            product,
            warehouse_id,
            qty,
            to_dec(form.get("cost")),
            serials=purchase.parse_serials(str(form.get("serials", ""))),
            condition=str(form.get("condition", "new")),
            warranty_until=purchase.add_months(date, months) if months else None,
            date=date,
            ref_type="manual",
            comment=str(form.get("comment", "")).strip() or "Ручной приход",
        )
    except StockError as exc:
        return redirect("/stock/receive", err=str(exc))

    return redirect(
        f"/catalog/{product.id}", ok=f"Оприходовано {qty} × {product.name}"
    )


@router.get("/writeoff")
async def writeoff_form(request: Request, session: Session = Depends(get_session)):
    return render(request, "stock/writeoff.html", title="Списание", **_context(session))


@router.post("/writeoff")
async def writeoff_post(request: Request, session: Session = Depends(get_session)):
    form = await request.form()
    product = session.get(Product, to_int(form.get("product_id")))
    warehouse_id = to_int(form.get("warehouse_id"))
    qty = to_int(form.get("qty"), 1)

    if product is None or not warehouse_id:
        return redirect("/stock/writeoff", err="Выберите позицию и склад")

    try:
        units = None
        if product.track_serial:
            serials = purchase.parse_serials(str(form.get("serials", "")))
            units = _units_by_serials(session, product.id, serials, warehouse_id)
            qty = len(units)
        stock.write_off(
            session,
            product,
            warehouse_id,
            qty,
            units=units,
            comment=str(form.get("comment", "")).strip() or "Списание",
            date=to_date(form.get("date"), dt.date.today()),
        )
    except StockError as exc:
        return redirect("/stock/writeoff", err=str(exc))

    return redirect(f"/catalog/{product.id}", ok=f"Списано {qty} × {product.name}")


@router.get("/transfer")
async def transfer_form(request: Request, session: Session = Depends(get_session)):
    return render(request, "stock/transfer.html", title="Перемещение", **_context(session))


@router.post("/transfer")
async def transfer_post(request: Request, session: Session = Depends(get_session)):
    form = await request.form()
    product = session.get(Product, to_int(form.get("product_id")))
    from_id = to_int(form.get("from_warehouse_id"))
    to_id = to_int(form.get("to_warehouse_id"))
    qty = to_int(form.get("qty"), 1)

    if product is None or not from_id or not to_id:
        return redirect("/stock/transfer", err="Заполните позицию и оба склада")

    try:
        units = None
        if product.track_serial:
            serials = purchase.parse_serials(str(form.get("serials", "")))
            units = _units_by_serials(session, product.id, serials, from_id)
            qty = len(units)
        stock.transfer(
            session,
            product,
            from_id,
            to_id,
            qty,
            units=units,
            date=to_date(form.get("date"), dt.date.today()),
            comment=str(form.get("comment", "")).strip(),
        )
    except StockError as exc:
        return redirect("/stock/transfer", err=str(exc))

    return redirect(f"/catalog/{product.id}", ok=f"Перемещено {qty} × {product.name}")


@router.get("/inventory")
async def inventory_form(request: Request, session: Session = Depends(get_session)):
    warehouse_id = to_int(request.query_params.get("warehouse"), 0) or None
    rows = []
    if warehouse_id:
        rows = [
            row
            for row in stock.balances(session, warehouse_id=warehouse_id, only_nonzero=False)
            if not row.product.track_serial
        ]
    return render(
        request,
        "stock/inventory.html",
        title="Инвентаризация",
        rows=rows,
        warehouse_id=warehouse_id,
        **_context(session),
    )


@router.post("/inventory")
async def inventory_post(request: Request, session: Session = Depends(get_session)):
    form = await request.form()
    warehouse_id = to_int(form.get("warehouse_id"))
    if not warehouse_id:
        return redirect("/stock/inventory", err="Выберите склад")

    product_ids = form.getlist("product_id")
    fact_values = form.getlist("fact")
    changed = 0

    for raw_id, raw_fact in zip(product_ids, fact_values):
        if str(raw_fact).strip() == "":
            continue
        product = session.get(Product, to_int(raw_id))
        if product is None or product.track_serial:
            continue
        try:
            if stock.adjust(session, product, warehouse_id, to_int(raw_fact)):
                changed += 1
        except StockError:
            continue

    return redirect(
        f"/stock/inventory?warehouse={warehouse_id}",
        ok=f"Инвентаризация проведена, скорректировано позиций: {changed}"
        if changed
        else "Расхождений не найдено",
    )


# --------------------------------------------------------------------------
# Выгрузка
# --------------------------------------------------------------------------


@router.get("/export")
async def export(request: Request, session: Session = Depends(get_session)):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    warehouse_id = to_int(request.query_params.get("warehouse"), 0) or None
    rows = stock.balances(session, warehouse_id=warehouse_id, only_nonzero=True)

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Остатки"
    headers = [
        "Артикул", "Наименование", "Категория", "Производитель",
        "Part number", "Ед.", "На складе", "Резерв", "Свободно",
        "Себестоимость", "Сумма", "Цена продажи",
    ]
    sheet.append(headers)

    header_fill = PatternFill("solid", fgColor="1F2937")
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    for row in rows:
        product = row.product
        sheet.append(
            [
                product.sku,
                product.name,
                product.category.name if product.category else "",
                product.manufacturer.name if product.manufacturer else "",
                product.part_number,
                product.unit,
                row.on_hand,
                row.reserved,
                row.available,
                float(row.cost),
                float(row.total_cost),
                float(product.sale_price),
            ]
        )

    for column, width in zip("ABCDEFGHIJKL", (16, 52, 20, 16, 18, 6, 11, 9, 10, 15, 15, 15)):
        sheet.column_dimensions[column].width = width
    sheet.freeze_panes = "A2"

    buffer = io.BytesIO()
    workbook.save(buffer)
    buffer.seek(0)

    filename = f"ostatki-{dt.date.today():%Y-%m-%d}.xlsx"
    return StreamingResponse(
        buffer,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def _units_by_serials(
    session: Session, product_id: int, serials: list[str], warehouse_id: int
) -> list[SerialUnit]:
    """Находит экземпляры по введённым S/N и проверяет, что они доступны."""
    if not serials:
        raise StockError("Позиция учитывается по серийным номерам — укажите S/N.")

    units = []
    for serial in serials:
        unit = session.scalar(
            select(SerialUnit).where(
                SerialUnit.product_id == product_id,
                SerialUnit.serial_number == serial,
            )
        )
        if unit is None:
            raise StockError(f"S/N «{serial}» не найден.")
        if unit.status != "in_stock":
            raise StockError(f"S/N «{serial}» недоступен: статус «{unit.status}».")
        if unit.warehouse_id != warehouse_id:
            raise StockError(f"S/N «{serial}» находится на другом складе.")
        units.append(unit)
    return units
