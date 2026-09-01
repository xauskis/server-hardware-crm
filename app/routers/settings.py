"""Реквизиты организации — подставляются в печатные формы."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.db import TransactionalRoute, get_session
from app.services.documents import get_company
from app.web import redirect, render, to_int

router = APIRouter(prefix="/settings", route_class=TransactionalRoute)

TEXT_FIELDS = [
    "name", "full_name", "inn", "kpp", "ogrn", "legal_address", "phone",
    "email", "site", "director_name", "accountant_name", "bank_name",
    "bank_bik", "bank_account", "corr_account",
]


@router.get("")
async def edit(request: Request, session: Session = Depends(get_session)):
    return render(
        request, "settings.html", title="Настройки", company=get_company(session)
    )


@router.post("")
async def save(request: Request, session: Session = Depends(get_session)):
    form = await request.form()
    company = get_company(session)

    for field in TEXT_FIELDS:
        setattr(company, field, str(form.get(field, "")).strip())

    company.vat_rate = to_int(form.get("vat_rate"), 20)
    company.quote_valid_days = to_int(form.get("quote_valid_days"), 14)
    company.warranty_months = to_int(form.get("warranty_months"), 12)

    return redirect("/settings", ok="Реквизиты сохранены")
