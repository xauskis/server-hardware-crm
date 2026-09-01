"""Номенклатура и вспомогательные справочники."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import TransactionalRoute, get_session
from app.models import (
    Category,
    Manufacturer,
    Product,
    SerialUnit,
    StockBalance,
    StockMove,
    Warehouse,
)
from app.services import purchase, reports, stock
from app.web import redirect, render, to_bool, to_dec, to_int

router = APIRouter(prefix="/catalog", route_class=TransactionalRoute)


def _lookups(session: Session) -> dict:
    return {
        "categories": list(session.scalars(select(Category).order_by(Category.sort_order, Category.name))),
        "manufacturers": list(session.scalars(select(Manufacturer).order_by(Manufacturer.name))),
        "warehouses": list(session.scalars(select(Warehouse).where(Warehouse.is_active.is_(True)).order_by(Warehouse.name))),
    }


@router.get("")
async def index(request: Request, session: Session = Depends(get_session)):
    params = request.query_params
    search = params.get("q", "").strip()
    category_id = to_int(params.get("category"), 0)
    manufacturer_id = to_int(params.get("manufacturer"), 0)
    show_archived = params.get("archived") == "1"

    stmt = select(Product)
    if not show_archived:
        stmt = stmt.where(Product.is_active.is_(True))
    if search:
        like = f"%{search}%"
        stmt = stmt.where(
            Product.name.ilike(like)
            | Product.sku.ilike(like)
            | Product.part_number.ilike(like)
            | Product.specs.ilike(like)
        )
    if category_id:
        stmt = stmt.where(Product.category_id == category_id)
    if manufacturer_id:
        stmt = stmt.where(Product.manufacturer_id == manufacturer_id)

    products = list(session.scalars(stmt.order_by(Product.name)))
    rows = [
        {
            "product": product,
            "on_hand": stock.on_hand(session, product),
            "reserved": stock.reserved(session, product),
            "cost": stock.unit_cost(session, product),
        }
        for product in products
    ]

    return render(
        request,
        "catalog/list.html",
        title="Номенклатура",
        rows=rows,
        search=search,
        category_id=category_id,
        manufacturer_id=manufacturer_id,
        show_archived=show_archived,
        **_lookups(session),
    )


@router.get("/new")
async def new(request: Request, session: Session = Depends(get_session)):
    return render(
        request,
        "catalog/form.html",
        title="Новая позиция",
        product=None,
        **_lookups(session),
    )


@router.post("/new")
async def create(request: Request, session: Session = Depends(get_session)):
    form = await request.form()
    sku = str(form.get("sku", "")).strip()
    name = str(form.get("name", "")).strip()

    if not name:
        return redirect("/catalog/new", err="Укажите наименование")
    if not sku:
        sku = _autosku(session, form)
    if session.scalar(select(Product).where(Product.sku == sku)):
        return redirect("/catalog/new", err=f"Артикул «{sku}» уже занят")

    product = Product(sku=sku, name=name)
    _apply(product, form)
    session.add(product)
    session.flush()
    return redirect(f"/catalog/{product.id}", ok=f"Позиция «{name}» создана")


@router.get("/refs")
async def refs(request: Request, session: Session = Depends(get_session)):
    return render(
        request,
        "catalog/refs.html",
        title="Справочники",
        all_warehouses=list(session.scalars(select(Warehouse).order_by(Warehouse.name))),
        **_lookups(session),
    )


@router.post("/refs/category")
async def save_category(request: Request, session: Session = Depends(get_session)):
    form = await request.form()
    name = str(form.get("name", "")).strip()
    if not name:
        return redirect("/catalog/refs", err="Укажите название категории")

    category_id = to_int(form.get("id"), 0)
    clash = session.scalar(select(Category).where(Category.name == name))
    if clash is not None and clash.id != category_id:
        return redirect("/catalog/refs", err=f"Категория «{name}» уже есть")

    category = session.get(Category, category_id) if category_id else Category(name=name)
    category.name = name
    category.is_assemblable = to_bool(form.get("is_assemblable"))
    category.serial_by_default = to_bool(form.get("serial_by_default"))
    category.sort_order = to_int(form.get("sort_order"), 100)
    session.add(category)
    return redirect("/catalog/refs", ok=f"Категория «{name}» сохранена")


@router.post("/refs/manufacturer")
async def save_manufacturer(request: Request, session: Session = Depends(get_session)):
    form = await request.form()
    name = str(form.get("name", "")).strip()
    if not name:
        return redirect("/catalog/refs", err="Укажите название производителя")

    manufacturer_id = to_int(form.get("id"), 0)
    clash = session.scalar(select(Manufacturer).where(Manufacturer.name == name))
    if clash is not None and clash.id != manufacturer_id:
        return redirect("/catalog/refs", err=f"Производитель «{name}» уже есть")

    manufacturer = (
        session.get(Manufacturer, manufacturer_id)
        if manufacturer_id
        else Manufacturer(name=name)
    )
    manufacturer.name = name
    manufacturer.note = str(form.get("note", "")).strip()
    session.add(manufacturer)
    return redirect("/catalog/refs", ok=f"Производитель «{name}» сохранён")


@router.post("/refs/warehouse")
async def save_warehouse(request: Request, session: Session = Depends(get_session)):
    form = await request.form()
    name = str(form.get("name", "")).strip()
    code = str(form.get("code", "")).strip().upper()
    if not name or not code:
        return redirect("/catalog/refs", err="Нужны и код, и название склада")

    warehouse_id = to_int(form.get("id"), 0)
    warehouse = (
        session.get(Warehouse, warehouse_id) if warehouse_id else Warehouse(code=code, name=name)
    )
    clash = session.scalar(select(Warehouse).where(Warehouse.code == code))
    if clash is not None and clash.id != warehouse.id:
        return redirect("/catalog/refs", err=f"Код склада «{code}» уже используется")

    warehouse.code = code
    warehouse.name = name
    warehouse.address = str(form.get("address", "")).strip()
    warehouse.is_active = to_bool(form.get("is_active"))
    session.add(warehouse)
    return redirect("/catalog/refs", ok=f"Склад «{name}» сохранён")


@router.get("/{product_id}")
async def card(request: Request, product_id: int, session: Session = Depends(get_session)):
    product = session.get(Product, product_id)
    if product is None:
        return redirect("/catalog", err="Позиция не найдена")

    by_warehouse = []
    for warehouse in session.scalars(select(Warehouse).order_by(Warehouse.name)):
        qty = stock.on_hand(session, product, warehouse.id)
        if qty:
            by_warehouse.append(
                {
                    "warehouse": warehouse,
                    "qty": qty,
                    "reserved": stock.reserved(session, product, warehouse.id),
                    "cost": stock.unit_cost(session, product, warehouse.id),
                }
            )

    units = list(
        session.scalars(
            select(SerialUnit)
            .where(SerialUnit.product_id == product.id)
            .order_by(SerialUnit.status, SerialUnit.received_at.desc())
        )
    ) if product.track_serial else []

    moves = list(
        session.scalars(
            select(StockMove)
            .where(StockMove.product_id == product.id)
            .order_by(StockMove.id.desc())
            .limit(50)
        )
    )

    return render(
        request,
        "catalog/card.html",
        title=product.display,
        product=product,
        by_warehouse=by_warehouse,
        units=units,
        moves=moves,
        on_hand=stock.on_hand(session, product),
        reserved=stock.reserved(session, product),
        cost=stock.unit_cost(session, product),
        incoming=purchase.incoming_qty(session, product.id),
        sold_90=reports.sold_qty(session, product.id, 90),
    )


@router.get("/{product_id}/edit")
async def edit(request: Request, product_id: int, session: Session = Depends(get_session)):
    product = session.get(Product, product_id)
    if product is None:
        return redirect("/catalog", err="Позиция не найдена")
    return render(
        request,
        "catalog/form.html",
        title=f"Правка · {product.name}",
        product=product,
        **_lookups(session),
    )


@router.post("/{product_id}/edit")
async def update(request: Request, product_id: int, session: Session = Depends(get_session)):
    product = session.get(Product, product_id)
    if product is None:
        return redirect("/catalog", err="Позиция не найдена")

    form = await request.form()
    sku = str(form.get("sku", "")).strip()
    clash = session.scalar(select(Product).where(Product.sku == sku))
    if clash is not None and clash.id != product.id:
        return redirect(f"/catalog/{product_id}/edit", err=f"Артикул «{sku}» уже занят")

    has_stock = stock.on_hand(session, product) > 0
    wants_serial = to_bool(form.get("track_serial"))
    if has_stock and wants_serial != product.track_serial:
        return redirect(
            f"/catalog/{product_id}/edit",
            err="Нельзя менять способ учёта, пока на складе есть остаток по позиции",
        )

    product.sku = sku or product.sku
    product.name = str(form.get("name", "")).strip() or product.name
    _apply(product, form)
    return redirect(f"/catalog/{product.id}", ok="Изменения сохранены")


@router.post("/{product_id}/archive")
async def archive(request: Request, product_id: int, session: Session = Depends(get_session)):
    product = session.get(Product, product_id)
    if product is None:
        return redirect("/catalog", err="Позиция не найдена")
    if product.is_active and stock.on_hand(session, product) > 0:
        return redirect(
            f"/catalog/{product_id}", err="Нельзя архивировать позицию с остатком на складе"
        )
    product.is_active = not product.is_active
    state = "возвращена в работу" if product.is_active else "отправлена в архив"
    return redirect(f"/catalog/{product_id}", ok=f"Позиция {state}")


def _apply(product: Product, form) -> None:
    product.category_id = to_int(form.get("category_id"), 0) or None
    product.manufacturer_id = to_int(form.get("manufacturer_id"), 0) or None
    product.part_number = str(form.get("part_number", "")).strip()
    product.form_factor = str(form.get("form_factor", "")).strip()
    product.specs = str(form.get("specs", "")).strip()
    product.unit = str(form.get("unit", "шт")).strip() or "шт"
    product.track_serial = to_bool(form.get("track_serial"))
    product.min_stock = to_int(form.get("min_stock"), 0)
    product.sale_price = to_dec(form.get("sale_price"))
    product.note = str(form.get("note", "")).strip()


def _autosku(session: Session, form) -> str:
    """Артикул из части-номера или порядкового номера, если поле оставили пустым."""
    part = str(form.get("part_number", "")).strip().upper()
    if part and not session.scalar(select(Product).where(Product.sku == part)):
        return part
    index = (session.scalar(select(Product.id).order_by(Product.id.desc())) or 0) + 1
    while session.scalar(select(Product).where(Product.sku == f"SKU-{index:05d}")):
        index += 1
    return f"SKU-{index:05d}"
