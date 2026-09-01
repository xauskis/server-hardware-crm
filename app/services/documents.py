"""Формирование печатных документов из сделки.

Документ хранит снимок позиций: если после выставления счёта в сделке
поменяют цену, уже напечатанный счёт останется прежним.
"""

from __future__ import annotations

import datetime as dt
import json
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Company, Deal, Document, DOC_TYPES
from app.services import sales
from app.services.money_words import rubles_in_words
from app.services.numbering import next_number
from app.services.purchase import add_months

ZERO = Decimal("0.00")


def get_company(session: Session) -> Company:
    company = session.scalar(select(Company).limit(1))
    if company is None:
        company = Company(name="Моя компания")
        session.add(company)
        session.flush()
    return company


def _party(obj) -> dict:
    """Реквизиты стороны — одинаковая структура для продавца и покупателя."""
    return {
        "name": getattr(obj, "name", ""),
        "full_name": getattr(obj, "full_name", "") or getattr(obj, "name", ""),
        "inn": getattr(obj, "inn", ""),
        "kpp": getattr(obj, "kpp", ""),
        "ogrn": getattr(obj, "ogrn", ""),
        "address": getattr(obj, "legal_address", ""),
        "phone": getattr(obj, "phone", ""),
        "email": getattr(obj, "email", ""),
        "bank_name": getattr(obj, "bank_name", ""),
        "bank_bik": getattr(obj, "bank_bik", ""),
        "bank_account": getattr(obj, "bank_account", ""),
        "corr_account": getattr(obj, "corr_account", ""),
    }


def build_payload(session: Session, deal: Deal, doc_type: str) -> dict:
    company = get_company(session)
    vat_rate = company.vat_rate

    units_by_product: dict[int, list[str]] = {}
    if doc_type in ("upd", "warranty"):
        for unit in sales.sold_units(session, deal):
            units_by_product.setdefault(unit.product_id, []).append(unit.serial_number)

    items = []
    total = ZERO
    for index, item in enumerate(deal.items, start=1):
        line_total = item.total
        total += line_total
        items.append(
            {
                "n": index,
                "name": item.product.display,
                "sku": item.product.sku,
                "part_number": item.product.part_number,
                "unit": item.product.unit,
                "qty": item.qty,
                "price": str(item.price),
                "discount_pct": item.discount_pct,
                "total": str(line_total),
                "serials": units_by_product.get(item.product_id, []),
            }
        )

    # Цены в прайсе указаны с НДС — выделяем налог «в том числе».
    vat = (total * Decimal(vat_rate) / (100 + Decimal(vat_rate))).quantize(Decimal("0.01"))

    payload = {
        "doc_type": doc_type,
        "doc_title": DOC_TYPES.get(doc_type, doc_type),
        "items": items,
        "items_count": len(items),
        "total": str(total),
        "vat": str(vat),
        "vat_rate": vat_rate,
        "subtotal": str(total - vat),
        "total_words": rubles_in_words(total),
        "seller": _party(company),
        "buyer": _party(deal.partner),
        "director": company.director_name,
        "accountant": company.accountant_name,
        "deal_number": deal.number,
        "deal_title": deal.title,
    }

    today = dt.date.today()
    if doc_type == "quote":
        valid = add_months(today, 0) + dt.timedelta(days=company.quote_valid_days)
        payload["valid_until"] = valid.isoformat()
    if doc_type == "warranty":
        payload["warranty_until"] = add_months(today, company.warranty_months).isoformat()
        payload["warranty_months"] = company.warranty_months

    return payload


def create(session: Session, deal: Deal, doc_type: str) -> Document:
    if doc_type not in DOC_TYPES:
        raise ValueError(f"Неизвестный тип документа: {doc_type}")
    if not deal.items:
        raise ValueError("Нельзя сформировать документ по сделке без позиций.")

    payload = build_payload(session, deal, doc_type)
    document = Document(
        doc_type=doc_type,
        number=next_number(session, doc_type),
        date=dt.date.today(),
        deal_id=deal.id,
        partner_id=deal.partner_id,
        total=Decimal(payload["total"]),
        vat_rate=payload["vat_rate"],
        payload=json.dumps(payload, ensure_ascii=False),
    )
    session.add(document)
    session.flush()

    # Формирование документа двигает сделку по воронке, но не откатывает её назад.
    order = ["new", "qualified", "proposal", "invoiced", "shipped", "won"]
    target = {"quote": "proposal", "invoice": "invoiced"}.get(doc_type)
    if target and deal.stage in order and order.index(deal.stage) < order.index(target):
        deal.stage = target

    return document


def load_payload(document: Document) -> dict:
    try:
        return json.loads(document.payload)
    except (ValueError, TypeError):
        return {}
