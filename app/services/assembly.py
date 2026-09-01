"""Сборка и разборка серверов.

Сборка — это складская операция: комплектующие уходят с остатков, а на их
месте появляется новый экземпляр с собственным серийным номером, чья
себестоимость равна сумме компонентов плюс работа. Разборка разворачивает
операцию обратно, если собранный сервер ещё не продан.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Assembly, AssemblyComponent, SerialUnit
from app.services import stock
from app.services.stock import StockError

ZERO = Decimal("0.00")


def result_unit(session: Session, assembly: Assembly) -> SerialUnit | None:
    return session.scalar(
        select(SerialUnit).where(SerialUnit.produced_by_id == assembly.id)
    )


def parent_assembly(session: Session, unit: SerialUnit) -> Assembly | None:
    """В какой активной сборке стоит этот экземпляр."""
    return session.scalar(
        select(Assembly)
        .join(AssemblyComponent, AssemblyComponent.assembly_id == Assembly.id)
        .where(
            AssemblyComponent.serial_unit_id == unit.id,
            Assembly.status == "assembled",
        )
    )


def estimate_cost(assembly: Assembly) -> Decimal:
    parts = sum((c.cost * c.qty for c in assembly.components), ZERO)
    return (parts + assembly.labor_cost).quantize(Decimal("0.01"))


def build(session: Session, assembly: Assembly) -> SerialUnit:
    """Собрать сервер: списать комплектующие, оприходовать готовое изделие."""
    if assembly.status != "draft":
        raise StockError(f"Сборка {assembly.number} уже в статусе «{assembly.status}».")
    if not assembly.components:
        raise StockError("В сборке нет ни одного компонента.")
    if not assembly.result_serial.strip():
        raise StockError("Укажите серийный номер собираемого сервера.")

    result_product = assembly.result_product
    if not result_product.track_serial:
        raise StockError(
            f"«{result_product.name}» не учитывается по серийным номерам — "
            "включите поэкземплярный учёт в карточке номенклатуры."
        )

    clash = session.scalar(
        select(SerialUnit).where(
            SerialUnit.product_id == result_product.id,
            SerialUnit.serial_number == assembly.result_serial.strip(),
        )
    )
    if clash is not None:
        raise StockError(
            f"S/N «{assembly.result_serial}» для «{result_product.name}» уже занят."
        )

    total_cost = ZERO

    for comp in assembly.components:
        product = comp.product
        if comp.serial_unit_id:
            unit = comp.serial_unit
            if unit.status != "in_stock":
                raise StockError(
                    f"S/N «{unit.serial_number}» ({product.name}) недоступен: "
                    f"статус «{unit.status}»."
                )
            if unit.warehouse_id != assembly.warehouse_id:
                raise StockError(
                    f"S/N «{unit.serial_number}» лежит на другом складе — "
                    "сначала переместите его."
                )
            comp.cost = unit.cost
            comp.qty = 1
            total_cost += unit.cost
            stock.log_move(
                session,
                "assembly_consume",
                product,
                1,
                serial_unit=unit,
                warehouse_from_id=unit.warehouse_id,
                cost=unit.cost,
                ref_type="assembly",
                ref_id=assembly.id,
                comment=f"В сборку {assembly.number}",
                date=assembly.date,
            )
            unit.status = "in_assembly"
        else:
            spent = stock.issue(
                session,
                product,
                assembly.warehouse_id,
                comp.qty,
                new_status="in_assembly",
                date=assembly.date,
                ref_type="assembly",
                ref_id=assembly.id,
                comment=f"В сборку {assembly.number}",
            )
            comp.cost = (spent / comp.qty).quantize(Decimal("0.01")) if comp.qty else ZERO
            total_cost += spent

    total_cost = (total_cost + assembly.labor_cost).quantize(Decimal("0.01"))

    unit = SerialUnit(
        product_id=result_product.id,
        serial_number=assembly.result_serial.strip(),
        condition=assembly.result_condition,
        status="in_stock",
        warehouse_id=assembly.warehouse_id,
        cost=total_cost,
        received_at=assembly.date,
        produced_by_id=assembly.id,
        note=f"Собран по документу {assembly.number}",
    )
    session.add(unit)
    session.flush()

    stock.log_move(
        session,
        "assembly_produce",
        result_product,
        1,
        serial_unit=unit,
        warehouse_to_id=assembly.warehouse_id,
        cost=total_cost,
        ref_type="assembly",
        ref_id=assembly.id,
        comment=f"Выпуск по сборке {assembly.number}",
        date=assembly.date,
    )

    assembly.total_cost = total_cost
    assembly.status = "assembled"
    session.flush()
    return unit


def disassemble(session: Session, assembly: Assembly, date: dt.date | None = None) -> None:
    """Разобрать сервер обратно на комплектующие."""
    if assembly.status != "assembled":
        raise StockError("Разобрать можно только собранный сервер.")

    date = date or dt.date.today()
    unit = result_unit(session, assembly)
    if unit is None:
        raise StockError("Не найден экземпляр, выпущенный этой сборкой.")
    if unit.status != "in_stock":
        raise StockError(
            f"Сервер S/N «{unit.serial_number}» в статусе «{unit.status}» — "
            "разборка возможна только для свободного экземпляра на складе."
        )

    stock.log_move(
        session,
        "out",
        assembly.result_product,
        1,
        serial_unit=unit,
        warehouse_from_id=unit.warehouse_id,
        cost=unit.cost,
        ref_type="disassembly",
        ref_id=assembly.id,
        comment=f"Разборка {assembly.number}",
        date=date,
    )
    unit.status = "written_off"
    unit.note = f"{unit.note}\nРазобран {date:%d.%m.%Y}".strip()

    for comp in assembly.components:
        product = comp.product
        if comp.serial_unit_id:
            part = comp.serial_unit
            part.status = "in_stock"
            part.warehouse_id = assembly.warehouse_id
            stock.log_move(
                session,
                "in",
                product,
                1,
                serial_unit=part,
                warehouse_to_id=assembly.warehouse_id,
                cost=part.cost,
                ref_type="disassembly",
                ref_id=assembly.id,
                comment=f"Возврат из сборки {assembly.number}",
                date=date,
            )
        else:
            stock.receive(
                session,
                product,
                assembly.warehouse_id,
                comp.qty,
                comp.cost,
                date=date,
                ref_type="disassembly",
                ref_id=assembly.id,
                comment=f"Возврат из сборки {assembly.number}",
            )

    assembly.status = "disassembled"
    session.flush()
