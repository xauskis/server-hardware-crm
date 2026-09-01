"""Печатные формы: КП, счёт, УПД, гарантийный талон."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import TransactionalRoute, get_session
from app.models import DOC_TYPES, Deal, Document
from app.services import documents as service
from app.web import redirect, render, to_int

router = APIRouter(prefix="/documents", route_class=TransactionalRoute)

TEMPLATES = {
    "quote": "print/quote.html",
    "invoice": "print/invoice.html",
    "upd": "print/upd.html",
    "warranty": "print/warranty.html",
}


@router.get("")
async def index(request: Request, session: Session = Depends(get_session)):
    doc_type = request.query_params.get("type", "").strip()
    stmt = select(Document)
    if doc_type:
        stmt = stmt.where(Document.doc_type == doc_type)
    rows = list(session.scalars(stmt.order_by(Document.id.desc())))
    return render(
        request, "documents/list.html", title="Документы", rows=rows, doc_type=doc_type
    )


@router.post("/create")
async def create(request: Request, session: Session = Depends(get_session)):
    form = await request.form()
    deal = session.get(Deal, to_int(form.get("deal_id")))
    doc_type = str(form.get("doc_type", "")).strip()

    if deal is None:
        return redirect("/deals", err="Сделка не найдена")
    if doc_type not in DOC_TYPES:
        return redirect(f"/deals/{deal.id}", err="Неизвестный тип документа")
    if doc_type in ("upd", "warranty") and deal.stage not in ("shipped", "won"):
        return redirect(
            f"/deals/{deal.id}",
            err=f"{DOC_TYPES[doc_type]} формируется после отгрузки",
        )

    try:
        document = service.create(session, deal, doc_type)
    except ValueError as exc:
        return redirect(f"/deals/{deal.id}", err=str(exc))

    return redirect(f"/documents/{document.id}", ok=f"{DOC_TYPES[doc_type]} {document.number}")


@router.get("/{document_id}")
async def view(request: Request, document_id: int, session: Session = Depends(get_session)):
    document = session.get(Document, document_id)
    if document is None:
        return redirect("/documents", err="Документ не найден")

    return render(
        request,
        TEMPLATES.get(document.doc_type, "print/invoice.html"),
        title=f"{DOC_TYPES.get(document.doc_type, '')} {document.number}",
        document=document,
        d=service.load_payload(document),
    )


@router.post("/{document_id}/delete")
async def delete(request: Request, document_id: int, session: Session = Depends(get_session)):
    document = session.get(Document, document_id)
    if document is None:
        return redirect("/documents", err="Документ не найден")

    back = f"/deals/{document.deal_id}" if document.deal_id else "/documents"
    number = document.number
    session.delete(document)
    return redirect(back, ok=f"Документ {number} удалён")
