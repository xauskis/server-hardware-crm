"""Интеграции: Контур.Фокус, облачная 1С, каналы публикации."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.db import TransactionalRoute, get_session
from app.models import ONEC_PRESETS, Partner, Product, SyncTask
from app.services import kyc as kyc_service
from app.services import onec
from app.services.kyc import FocusError
from app.services.onec import OneCError
from app.web import redirect, render, to_bool, to_int

router = APIRouter(prefix="/integrations", route_class=TransactionalRoute)

TEXT_FIELDS = [
    "focus_api_key", "focus_base_url",
    "onec_base_url", "onec_username", "onec_password",
    "onec_partners_entity", "onec_products_entity", "onec_stock_entity",
    "telegram_bot_token", "telegram_chat_id",
    "vk_access_token", "vk_group_id", "site_base_url",
]

FLAGS = [
    "focus_enabled", "onec_enabled", "onec_auto_push",
    "telegram_enabled", "vk_enabled", "feed_enabled",
]


@router.get("")
async def index(request: Request, session: Session = Depends(get_session)):
    settings = onec.get_settings(session)

    queue_stats = {
        status: session.scalar(
            select(func.count(SyncTask.id)).where(SyncTask.status == status)
        )
        or 0
        for status in ("pending", "sent", "error", "skipped")
    }

    return render(
        request,
        "integrations/index.html",
        title="Интеграции",
        settings=settings,
        presets=ONEC_PRESETS,
        queue=queue_stats,
        partners_total=session.scalar(
            select(func.count(Partner.id)).where(Partner.is_active.is_(True))
        ) or 0,
        partners_in_onec=session.scalar(
            select(func.count(Partner.id)).where(Partner.onec_ref != "")
        ) or 0,
        products_total=session.scalar(
            select(func.count(Product.id)).where(Product.is_active.is_(True))
        ) or 0,
        products_in_onec=session.scalar(
            select(func.count(Product.id)).where(Product.onec_ref != "")
        ) or 0,
    )


@router.post("")
async def save(request: Request, session: Session = Depends(get_session)):
    form = await request.form()
    settings = onec.get_settings(session)

    for field in TEXT_FIELDS:
        value = form.get(field)
        if value is not None:
            setattr(settings, field, str(value).strip())
    for flag in FLAGS:
        setattr(settings, flag, to_bool(form.get(flag)))

    preset = str(form.get("onec_preset", "accounting"))
    settings.onec_preset = preset if preset in ONEC_PRESETS else "accounting"
    settings.focus_recheck_days = to_int(form.get("focus_recheck_days"), 180)

    return redirect("/integrations", ok="Настройки интеграций сохранены")


@router.post("/test-focus")
async def test_focus(request: Request, session: Session = Depends(get_session)):
    settings = kyc_service.get_settings(session)
    if not (settings.focus_enabled and settings.focus_api_key.strip()):
        return redirect(
            "/integrations",
            err="Ключ Контур.Фокуса не задан — система работает на заглушке",
        )

    client = kyc_service.FocusClient(settings.focus_api_key.strip(), settings.focus_base_url)
    # Проверяем на собственном ИНН из реквизитов компании либо на любом контрагенте
    from app.services.documents import get_company

    probe = kyc_service.normalize_inn(get_company(session).inn)
    if not probe:
        partner = session.scalar(select(Partner).where(Partner.inn != "").limit(1))
        probe = kyc_service.normalize_inn(partner.inn) if partner else ""
    if not probe:
        return redirect("/integrations", err="Не на ком проверить: заполните ИНН компании")

    try:
        payload = await run_in_threadpool(client.fetch, probe)
    except FocusError as exc:
        return redirect("/integrations", err=f"Фокус: {exc}")

    name = kyc_service.dig(payload, "UL.legalName.short") or payload.get("inn", probe)
    return redirect("/integrations", ok=f"Контур.Фокус отвечает. Проверено на «{name}».")


@router.post("/test-onec")
async def test_onec(request: Request, session: Session = Depends(get_session)):
    settings = onec.get_settings(session)
    client = onec.get_client(session)
    entity = settings.onec_entity("partners")

    try:
        message = await run_in_threadpool(client.test_connection, entity)
    except OneCError as exc:
        return redirect("/integrations", err=f"1С: {exc}")

    return redirect("/integrations", ok=message)


# --------------------------------------------------------------------------
# Очередь обмена
# --------------------------------------------------------------------------


@router.get("/queue")
async def queue(request: Request, session: Session = Depends(get_session)):
    status = request.query_params.get("status", "").strip()
    stmt = select(SyncTask)
    if status:
        stmt = stmt.where(SyncTask.status == status)

    tasks = list(session.scalars(stmt.order_by(SyncTask.id.desc()).limit(300)))
    labels: dict[int, str] = {}
    for task in tasks:
        if task.entity_type == "partner":
            obj = session.get(Partner, task.entity_id)
            labels[task.id] = obj.name if obj else f"#{task.entity_id} (удалён)"
        elif task.entity_type == "product":
            obj = session.get(Product, task.entity_id)
            labels[task.id] = obj.display if obj else f"#{task.entity_id} (удалён)"
        else:
            labels[task.id] = f"#{task.entity_id}"

    return render(
        request,
        "integrations/queue.html",
        title="Очередь обмена с 1С",
        tasks=tasks,
        labels=labels,
        status=status,
        pending=onec.pending_count(session),
    )


@router.post("/queue/process")
async def process(request: Request, session: Session = Depends(get_session)):
    result = await run_in_threadpool(onec.process_queue, session, 50)
    if not result["total"]:
        return redirect("/integrations/queue", ok="Очередь пуста")

    text = (
        f"Обработано {result['total']}: выгружено {result['sent']}, "
        f"ошибок {result['errors']}, пропущено {result['skipped']}"
    )
    return redirect("/integrations/queue", ok=text if not result["errors"] else "",
                    err=text if result["errors"] else "")


@router.post("/queue/{task_id}/retry")
async def retry(request: Request, task_id: int, session: Session = Depends(get_session)):
    task = session.get(SyncTask, task_id)
    if task is None:
        return redirect("/integrations/queue", err="Задача не найдена")
    task.status = "pending"
    task.attempts = 0
    task.last_error = ""
    return redirect("/integrations/queue", ok="Задача возвращена в очередь")


@router.post("/queue/clear")
async def clear(request: Request, session: Session = Depends(get_session)):
    removed = 0
    for task in session.scalars(select(SyncTask).where(SyncTask.status.in_(("sent", "skipped")))):
        session.delete(task)
        removed += 1
    return redirect("/integrations/queue", ok=f"Удалено завершённых задач: {removed}")


@router.post("/enqueue/partners")
async def enqueue_partners(request: Request, session: Session = Depends(get_session)):
    count = onec.enqueue_checked_partners(session)
    return redirect(
        "/integrations/queue",
        ok=f"В очередь поставлено проверенных контрагентов: {count}" if count
        else "Нет контрагентов с пройденной проверкой — сначала запустите KYC",
    )


@router.post("/enqueue/products")
async def enqueue_products(request: Request, session: Session = Depends(get_session)):
    count = onec.enqueue_all_products(session)
    return redirect("/integrations/queue", ok=f"В очередь поставлено позиций: {count}")


@router.get("/stock")
async def stock_compare(request: Request, session: Session = Depends(get_session)):
    try:
        diffs, note = await run_in_threadpool(onec.compare_stock, session)
    except OneCError as exc:
        diffs, note = [], f"Сверка не выполнена: {exc}"

    return render(
        request,
        "integrations/stock.html",
        title="Сверка остатков с 1С",
        diffs=diffs,
        note=note,
        mismatched=[d for d in diffs if not d.matched],
    )
