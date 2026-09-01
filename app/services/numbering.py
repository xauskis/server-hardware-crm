"""Нумерация документов: СЧ-2026-00014 и т.п."""

from __future__ import annotations

import datetime as dt

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Counter

PREFIXES = {
    "deal": "СД",
    "quote": "КП",
    "invoice": "СЧ",
    "upd": "УПД",
    "warranty": "ГТ",
    "po": "ЗП",
    "receipt": "ПР",
    "assembly": "СБ",
}


def next_number(session: Session, key: str, year: int | None = None) -> str:
    year = year or dt.date.today().year
    counter = session.scalar(
        select(Counter).where(Counter.key == key, Counter.year == year)
    )
    if counter is None:
        counter = Counter(key=key, year=year, value=0)
        session.add(counter)
    counter.value += 1
    session.flush()
    return f"{PREFIXES.get(key, key.upper())}-{year}-{counter.value:05d}"
