"""Аналитика: продажи, маржа, оценка склада, неликвиды."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import (
    DEAL_STAGES,
    Deal,
    DealItem,
    OPEN_DEAL_STAGES,
    Product,
    PurchaseOrder,
    SerialUnit,
    StockBalance,
    StockMove,
)
from app.services import stock

ZERO = Decimal("0.00")
CLOSED_WON = ("shipped", "won")


@dataclass
class SalesSummary:
    revenue: Decimal = ZERO
    cost: Decimal = ZERO
    deals: int = 0

    @property
    def margin(self) -> Decimal:
        return self.revenue - self.cost

    @property
    def margin_pct(self) -> Decimal:
        if not self.revenue:
            return ZERO
        return (self.margin / self.revenue * 100).quantize(Decimal("0.1"))

    @property
    def avg_check(self) -> Decimal:
        if not self.deals:
            return ZERO
        return (self.revenue / self.deals).quantize(Decimal("0.01"))


@dataclass
class ProductStat:
    product: Product
    qty: int = 0
    revenue: Decimal = ZERO
    cost: Decimal = ZERO

    @property
    def margin(self) -> Decimal:
        return self.revenue - self.cost

    @property
    def margin_pct(self) -> Decimal:
        if not self.revenue:
            return ZERO
        return (self.margin / self.revenue * 100).quantize(Decimal("0.1"))


@dataclass
class DeadStockRow:
    product: Product
    qty: int
    days_idle: int
    value: Decimal
    serials: list[str] = field(default_factory=list)


def closed_deals(
    session: Session, date_from: dt.date, date_to: dt.date
) -> list[Deal]:
    """Отгруженные и выигранные сделки за период."""
    stmt = select(Deal).where(Deal.stage.in_(CLOSED_WON))
    deals = []
    for deal in session.scalars(stmt.order_by(Deal.id.desc())):
        marker = deal.shipped_at or deal.closed_at or deal.created_at.date()
        if date_from <= marker <= date_to:
            deals.append(deal)
    return deals


def sales_summary(session: Session, date_from: dt.date, date_to: dt.date) -> SalesSummary:
    summary = SalesSummary()
    for deal in closed_deals(session, date_from, date_to):
        summary.revenue += deal.amount
        summary.cost += deal.cost_amount
        summary.deals += 1
    return summary


def sales_by_month(session: Session, months: int = 12) -> list[tuple[str, Decimal, Decimal]]:
    """Помесячная динамика: (метка, выручка, маржа)."""
    today = dt.date.today()
    buckets: dict[tuple[int, int], list[Decimal]] = {}
    labels: list[tuple[int, int]] = []

    year, month = today.year, today.month
    for _ in range(months):
        labels.append((year, month))
        month -= 1
        if month == 0:
            month = 12
            year -= 1
    labels.reverse()
    for key in labels:
        buckets[key] = [ZERO, ZERO]

    start = dt.date(labels[0][0], labels[0][1], 1)
    for deal in closed_deals(session, start, today):
        marker = deal.shipped_at or deal.closed_at or deal.created_at.date()
        key = (marker.year, marker.month)
        if key in buckets:
            buckets[key][0] += deal.amount
            buckets[key][1] += deal.margin

    names = "янв фев мар апр май июн июл авг сен окт ноя дек".split()
    return [
        (f"{names[m - 1]} {str(y)[2:]}", buckets[(y, m)][0], buckets[(y, m)][1])
        for y, m in labels
    ]


def top_products(
    session: Session, date_from: dt.date, date_to: dt.date, limit: int = 10
) -> list[ProductStat]:
    stats: dict[int, ProductStat] = {}
    for deal in closed_deals(session, date_from, date_to):
        for item in deal.items:
            stat = stats.get(item.product_id)
            if stat is None:
                stat = stats[item.product_id] = ProductStat(product=item.product)
            stat.qty += item.qty
            stat.revenue += item.total
            stat.cost += item.cost * item.qty
    ordered = sorted(stats.values(), key=lambda s: s.revenue, reverse=True)
    return ordered[:limit]


def funnel(session: Session) -> list[tuple[str, str, int, Decimal]]:
    """Воронка: (код, название, количество, сумма)."""
    result = []
    for code, label in DEAL_STAGES.items():
        deals = list(session.scalars(select(Deal).where(Deal.stage == code)))
        result.append((code, label, len(deals), sum((d.amount for d in deals), ZERO)))
    return result


def pipeline_value(session: Session) -> Decimal:
    """Сумма всех незакрытых сделок."""
    total = ZERO
    for deal in session.scalars(select(Deal).where(Deal.stage.in_(OPEN_DEAL_STAGES))):
        total += deal.amount
    return total


def stock_valuation(session: Session) -> tuple[Decimal, int]:
    """Стоимость склада по себестоимости и количество позиций."""
    total = ZERO
    count = 0

    # func.sum по колонке типа Money уже возвращает рубли — делить не нужно.
    count += session.scalar(
        select(func.count(SerialUnit.id)).where(
            SerialUnit.status.in_(("in_stock", "reserved"))
        )
    ) or 0
    total += stock.stock_sum(session, SerialUnit.status.in_(("in_stock", "reserved")))

    for balance in session.scalars(select(StockBalance).where(StockBalance.qty > 0)):
        count += balance.qty
        total += balance.avg_cost * balance.qty

    return total.quantize(Decimal("0.01")), count


def dead_stock(session: Session, days: int = 90) -> list[DeadStockRow]:
    """Позиции, лежащие на складе дольше указанного срока."""
    today = dt.date.today()
    cutoff = today - dt.timedelta(days=days)
    rows: list[DeadStockRow] = []

    by_product: dict[int, list[SerialUnit]] = {}
    for unit in session.scalars(
        select(SerialUnit).where(
            SerialUnit.status == "in_stock",
            SerialUnit.received_at.is_not(None),
            SerialUnit.received_at <= cutoff,
        )
    ):
        by_product.setdefault(unit.product_id, []).append(unit)

    for product_id, units in by_product.items():
        product = session.get(Product, product_id)
        oldest = min(u.received_at for u in units)
        rows.append(
            DeadStockRow(
                product=product,
                qty=len(units),
                days_idle=(today - oldest).days,
                value=sum((u.cost for u in units), ZERO),
                serials=[u.serial_number for u in units][:12],
            )
        )

    for balance in session.scalars(select(StockBalance).where(StockBalance.qty > 0)):
        last_move = session.scalar(
            select(func.max(StockMove.doc_date)).where(
                StockMove.product_id == balance.product_id
            )
        )
        if last_move is None:
            continue
        last_date = last_move if isinstance(last_move, dt.date) else dt.date.fromisoformat(str(last_move))
        if last_date <= cutoff:
            rows.append(
                DeadStockRow(
                    product=balance.product,
                    qty=balance.qty,
                    days_idle=(today - last_date).days,
                    value=balance.avg_cost * balance.qty,
                )
            )

    return sorted(rows, key=lambda r: r.days_idle, reverse=True)


def stock_by_category(session: Session) -> list[tuple[str, int, Decimal]]:
    grouped: dict[str, list] = {}
    for row in stock.balances(session, only_nonzero=True):
        name = row.product.category.name if row.product.category else "Без категории"
        bucket = grouped.setdefault(name, [0, ZERO])
        bucket[0] += row.on_hand
        bucket[1] += row.total_cost
    return sorted(
        ((name, qty, value) for name, (qty, value) in grouped.items()),
        key=lambda t: t[2],
        reverse=True,
    )


def purchases_summary(
    session: Session, date_from: dt.date, date_to: dt.date
) -> tuple[Decimal, int]:
    total = ZERO
    count = 0
    for order in session.scalars(
        select(PurchaseOrder).where(
            PurchaseOrder.date >= date_from,
            PurchaseOrder.date <= date_to,
            PurchaseOrder.status != "cancelled",
        )
    ):
        total += order.amount
        count += 1
    return total, count


def deal_margins(
    session: Session, date_from: dt.date, date_to: dt.date
) -> list[Deal]:
    return sorted(
        closed_deals(session, date_from, date_to),
        key=lambda d: d.margin,
        reverse=True,
    )


def sold_qty(session: Session, product_id: int, days: int = 90) -> int:
    """Сколько штук продано за период — для расчёта оборачиваемости."""
    cutoff = dt.date.today() - dt.timedelta(days=days)
    total = session.scalar(
        select(func.coalesce(func.sum(DealItem.qty), 0))
        .join(Deal, Deal.id == DealItem.deal_id)
        .where(
            DealItem.product_id == product_id,
            Deal.stage.in_(CLOSED_WON),
            Deal.shipped_at >= cutoff,
        )
    )
    return total or 0
