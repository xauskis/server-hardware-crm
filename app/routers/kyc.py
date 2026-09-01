"""Проверка контрагентов: запуск, история, настройка правил."""

from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Depends, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.db import TransactionalRoute, get_session
from app.models import KYC_STATUSES, KycCheck, KycRule, Partner
from app.services import kyc as service
from app.services import onec
from app.services.kyc import FocusError
from app.web import redirect, render, to_bool, to_int

router = APIRouter(prefix="/kyc", route_class=TransactionalRoute)


@router.get("")
async def index(request: Request, session: Session = Depends(get_session)):
    params = request.query_params
    status = params.get("status", "").strip()
    search = params.get("q", "").strip()

    stmt = select(KycCheck)
    if status:
        stmt = stmt.where(KycCheck.status == status)
    if search:
        like = f"%{search}%"
        stmt = stmt.where(
            KycCheck.inn.ilike(like) | KycCheck.partner.has(Partner.name.ilike(like))
        )
    checks = list(session.scalars(stmt.order_by(KycCheck.id.desc()).limit(300)))

    counters = {
        code: session.scalar(
            select(func.count(Partner.id)).where(
                Partner.is_active.is_(True), Partner.kyc_status == code
            )
        )
        or 0
        for code in KYC_STATUSES
    }

    stale = [
        partner
        for partner in session.scalars(
            select(Partner).where(Partner.is_active.is_(True)).order_by(Partner.name)
        )
        if service.needs_recheck(session, partner)
    ]

    settings = service.get_settings(session)
    return render(
        request,
        "kyc/index.html",
        title="Проверка контрагентов",
        checks=checks,
        counters=counters,
        stale=stale[:30],
        stale_count=len(stale),
        status=status,
        search=search,
        settings=settings,
        using_stub=not (settings.focus_enabled and settings.focus_api_key.strip()),
    )


@router.post("/check/{partner_id}")
async def check(request: Request, partner_id: int, session: Session = Depends(get_session)):
    partner = session.get(Partner, partner_id)
    if partner is None:
        return redirect("/partners", err="Контрагент не найден")

    back = request.query_params.get("back") or f"/partners/{partner_id}"

    try:
        # Сетевой вызов уводим в пул потоков, чтобы не блокировать сервер
        result = await run_in_threadpool(service.check_partner, session, partner, "")
    except FocusError as exc:
        return redirect(back, err=str(exc))

    if result.status == "error":
        return redirect(back, err=result.summary)

    # Проверенный контрагент сам встаёт в очередь на выгрузку в 1С
    queued = ""
    settings = onec.get_settings(session)
    if partner.kyc_ok and settings.onec_auto_push:
        onec.enqueue(session, "partner", partner.id)
        queued = ", поставлен в очередь на выгрузку в 1С"

    prefix = {"passed": "Проверка пройдена", "warning": "Есть замечания",
              "rejected": "Работа не рекомендована"}.get(result.status, "Проверка выполнена")
    return redirect(back, ok=f"{prefix}: {result.summary}{queued}")


@router.post("/check-all")
async def check_all(request: Request, session: Session = Depends(get_session)):
    """Массовая проверка тех, у кого проверка устарела или её не было."""
    targets = [
        partner
        for partner in session.scalars(
            select(Partner).where(Partner.is_active.is_(True), Partner.inn != "")
        )
        if service.needs_recheck(session, partner)
    ][:50]

    if not targets:
        return redirect("/kyc", ok="Все контрагенты проверены, устаревших нет")

    done = {"passed": 0, "warning": 0, "rejected": 0, "error": 0}
    settings = onec.get_settings(session)
    for partner in targets:
        try:
            result = await run_in_threadpool(service.check_partner, session, partner, "")
        except FocusError:
            done["error"] += 1
            continue
        done[result.status] = done.get(result.status, 0) + 1
        if partner.kyc_ok and settings.onec_auto_push:
            onec.enqueue(session, "partner", partner.id)

    return redirect(
        "/kyc",
        ok=(
            f"Проверено {len(targets)}: пройдено {done['passed']}, "
            f"с замечаниями {done['warning']}, отказано {done['rejected']}, "
            f"ошибок {done['error']}"
        ),
    )


@router.get("/rules")
async def rules(request: Request, session: Session = Depends(get_session)):
    return render(
        request,
        "kyc/rules.html",
        title="Правила проверки",
        rules=list(session.scalars(select(KycRule).order_by(KycRule.sort_order, KycRule.id))),
    )


@router.post("/rules")
async def save_rule(request: Request, session: Session = Depends(get_session)):
    form = await request.form()
    code = str(form.get("code", "")).strip()
    title = str(form.get("title", "")).strip()
    if not code or not title:
        return redirect("/kyc/rules", err="Нужны код маркера и название правила")

    rule_id = to_int(form.get("id"), 0)
    clash = session.scalar(select(KycRule).where(KycRule.code == code))
    if clash is not None and clash.id != rule_id:
        return redirect("/kyc/rules", err=f"Правило с кодом «{code}» уже есть")

    rule = session.get(KycRule, rule_id) if rule_id else KycRule(code=code)
    rule.code = code
    rule.title = title
    rule.level = str(form.get("level", "warning"))
    rule.condition = str(form.get("condition", "truthy"))
    rule.threshold = str(form.get("threshold", "")).strip()
    rule.hint = str(form.get("hint", "")).strip()
    rule.is_active = to_bool(form.get("is_active"))
    rule.sort_order = to_int(form.get("sort_order"), 100)
    session.add(rule)
    return redirect("/kyc/rules", ok=f"Правило «{title}» сохранено")


@router.post("/rules/{rule_id}/toggle")
async def toggle_rule(request: Request, rule_id: int, session: Session = Depends(get_session)):
    rule = session.get(KycRule, rule_id)
    if rule is None:
        return redirect("/kyc/rules", err="Правило не найдено")
    rule.is_active = not rule.is_active
    state = "включено" if rule.is_active else "выключено"
    return redirect("/kyc/rules", ok=f"Правило «{rule.title}» {state}")


@router.post("/rules/{rule_id}/delete")
async def delete_rule(request: Request, rule_id: int, session: Session = Depends(get_session)):
    rule = session.get(KycRule, rule_id)
    if rule is None:
        return redirect("/kyc/rules", err="Правило не найдено")
    title = rule.title
    session.delete(rule)
    return redirect("/kyc/rules", ok=f"Правило «{title}» удалено")


@router.post("/rules/restore")
async def restore_rules(request: Request, session: Session = Depends(get_session)):
    created = service.seed_rules(session)
    return redirect(
        "/kyc/rules",
        ok=f"Добавлено стандартных правил: {created}" if created
        else "Все стандартные правила уже заведены",
    )


@router.get("/{check_id}")
async def card(request: Request, check_id: int, session: Session = Depends(get_session)):
    check = session.get(KycCheck, check_id)
    if check is None:
        return redirect("/kyc", err="Проверка не найдена")

    payload = service.load_payload(check)
    entity = payload.get("UL") or payload.get("IP") or {}
    return render(
        request,
        "kyc/check.html",
        title=f"Проверка от {check.checked_at:%d.%m.%Y}",
        check=check,
        findings=service.load_findings(check),
        payload=payload,
        entity=entity,
        analytics=payload.get("analytics") or {},
        heads=entity.get("heads") or [],
        address=service.dig(payload, "UL.legalAddress.parsedAddressRF.oneLineFormatOfAddress"),
        history=list(
            session.scalars(
                select(KycCheck)
                .where(KycCheck.partner_id == check.partner_id, KycCheck.id != check.id)
                .order_by(KycCheck.id.desc())
                .limit(10)
            )
        ),
        today=dt.date.today(),
    )
