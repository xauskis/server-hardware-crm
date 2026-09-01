"""Отчёты: продажи, маржа, оценка склада, неликвиды."""

from __future__ import annotations

import datetime as dt
import io
from decimal import Decimal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.db import TransactionalRoute, get_session
from app.services import reports as service
from app.web import render, to_date, to_int

router = APIRouter(prefix="/reports", route_class=TransactionalRoute)


def _period(params) -> tuple[dt.date, dt.date]:
    today = dt.date.today()
    date_from = to_date(params.get("from"), today.replace(day=1))
    date_to = to_date(params.get("to"), today)
    if date_from > date_to:
        date_from, date_to = date_to, date_from
    return date_from, date_to


@router.get("")
async def index(request: Request, session: Session = Depends(get_session)):
    date_from, date_to = _period(request.query_params)
    valuation, positions = service.stock_valuation(session)
    purchases_total, purchases_count = service.purchases_summary(session, date_from, date_to)

    return render(
        request,
        "reports/index.html",
        title="Отчёты",
        date_from=date_from,
        date_to=date_to,
        summary=service.sales_summary(session, date_from, date_to),
        top=service.top_products(session, date_from, date_to, 15),
        chart=service.sales_by_month(session, 12),
        by_category=service.stock_by_category(session),
        valuation=valuation,
        positions=positions,
        purchases_total=purchases_total,
        purchases_count=purchases_count,
        pipeline=service.pipeline_value(session),
        funnel=service.funnel(session),
    )


@router.get("/margin")
async def margin(request: Request, session: Session = Depends(get_session)):
    date_from, date_to = _period(request.query_params)
    deals = service.deal_margins(session, date_from, date_to)
    return render(
        request,
        "reports/margin.html",
        title="Маржа по сделкам",
        date_from=date_from,
        date_to=date_to,
        deals=deals,
        summary=service.sales_summary(session, date_from, date_to),
    )


@router.get("/dead-stock")
async def dead_stock(request: Request, session: Session = Depends(get_session)):
    days = to_int(request.query_params.get("days"), 90)
    rows = service.dead_stock(session, days)
    return render(
        request,
        "reports/dead_stock.html",
        title="Неликвиды",
        rows=rows,
        days=days,
        total_value=sum((r.value for r in rows), Decimal("0.00")),
    )


@router.get("/export")
async def export(request: Request, session: Session = Depends(get_session)):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    date_from, date_to = _period(request.query_params)
    workbook = Workbook()

    sheet = workbook.active
    sheet.title = "Сделки"
    sheet.append(["Номер", "Дата", "Клиент", "Стадия", "Сумма", "Себестоимость", "Маржа", "Маржа %"])
    for deal in service.deal_margins(session, date_from, date_to):
        sheet.append(
            [
                deal.number,
                (deal.shipped_at or deal.created_at.date()).strftime("%d.%m.%Y"),
                deal.partner.name,
                deal.stage,
                float(deal.amount),
                float(deal.cost_amount),
                float(deal.margin),
                float(deal.margin_pct),
            ]
        )

    products = workbook.create_sheet("Топ товаров")
    products.append(["Артикул", "Наименование", "Продано", "Выручка", "Себестоимость", "Маржа"])
    for stat in service.top_products(session, date_from, date_to, 100):
        products.append(
            [
                stat.product.sku,
                stat.product.display,
                stat.qty,
                float(stat.revenue),
                float(stat.cost),
                float(stat.margin),
            ]
        )

    header_fill = PatternFill("solid", fgColor="1F2937")
    for page, widths in ((sheet, (16, 12, 34, 14, 15, 16, 15, 10)), (products, (16, 44, 10, 15, 16, 15))):
        for cell in page[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = header_fill
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        for column, width in zip("ABCDEFGH", widths):
            page.column_dimensions[column].width = width
        page.freeze_panes = "A2"

    buffer = io.BytesIO()
    workbook.save(buffer)
    buffer.seek(0)

    filename = f"otchet-{date_from:%Y%m%d}-{date_to:%Y%m%d}.xlsx"
    return StreamingResponse(
        buffer,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
