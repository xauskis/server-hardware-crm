"""Главный экран: показатели, тревоги, свежие события."""

from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import TransactionalRoute, get_session
from app.models import Assembly, Deal, OPEN_DEAL_STAGES, StockMove
from app.services import purchase, reports, stock
from app.web import render

router = APIRouter(route_class=TransactionalRoute)


@router.get("/")
async def index(request: Request, session: Session = Depends(get_session)):
    today = dt.date.today()
    month_start = today.replace(day=1)

    valuation, positions = reports.stock_valuation(session)
    month = reports.sales_summary(session, month_start, today)

    open_deals = list(
        session.scalars(
            select(Deal)
            .where(Deal.stage.in_(OPEN_DEAL_STAGES))
            .order_by(Deal.created_at.desc())
        )
    )

    recent_moves = list(
        session.scalars(
            select(StockMove).order_by(StockMove.id.desc()).limit(12)
        )
    )

    recent_assemblies = list(
        session.scalars(select(Assembly).order_by(Assembly.id.desc()).limit(5))
    )

    return render(
        request,
        "dashboard.html",
        title="Обзор",
        valuation=valuation,
        positions=positions,
        month=month,
        pipeline=reports.pipeline_value(session),
        open_deals=open_deals[:8],
        open_deals_count=len(open_deals),
        low_stock=stock.low_stock(session)[:8],
        recent_moves=recent_moves,
        recent_assemblies=recent_assemblies,
        pending_orders=purchase.pending_orders(session)[:6],
        funnel=reports.funnel(session),
        chart=reports.sales_by_month(session, 6),
    )
