"""Точка входа приложения."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool

from app import __version__
from app.db import SessionLocal, init_db
from app.models import Company, IntegrationSettings, Warehouse
from app.services import kyc as kyc_service
from app.services import marketing as marketing_service
from app.services import onec as onec_service

# Как часто планировщик проверяет, не пора ли что-то опубликовать
SCHEDULER_INTERVAL = 60
from app.routers import (
    assembly,
    catalog,
    dashboard,
    deals,
    documents,
    integrations,
    kyc,
    marketing,
    partners,
    public,
    purchases,
    reports,
    settings,
    stock,
)
from app.web import back_url, redirect, render, templates

BASE_DIR = Path(__file__).resolve().parent


def bootstrap() -> None:
    """Первый запуск: создаём таблицы и минимально необходимые записи."""
    init_db()
    with SessionLocal() as session:
        if session.scalar(select(Company).limit(1)) is None:
            session.add(Company(name="Моя компания"))
        if session.scalar(select(Warehouse).limit(1)) is None:
            session.add(
                Warehouse(code="ОСН", name="Основной склад", address="", is_active=True)
            )
        if session.scalar(select(IntegrationSettings).limit(1)) is None:
            session.add(IntegrationSettings())
        session.flush()
        kyc_service.seed_rules(session)
        session.commit()


async def scheduler() -> None:
    """Фоновый цикл: публикует запланированное и разбирает очередь обмена.

    Живёт внутри процесса приложения — отдельный демон для локальной
    установки был бы лишней деталью, которую пришлось бы запускать руками.
    """
    while True:
        try:
            await asyncio.sleep(SCHEDULER_INTERVAL)
            with SessionLocal() as session:
                published = marketing_service.publish_due(session)
                session.commit()
                if published:
                    print(f"[планировщик] опубликовано материалов: {published}")

                # Очередь 1С разбирается автоматически только при живом
                # подключении: на заглушке это создавало бы иллюзию обмена.
                client = onec_service.get_client(session)
                if not client.is_stub and onec_service.get_settings(session).onec_auto_push:
                    result = await run_in_threadpool(onec_service.process_queue, session, 25)
                    session.commit()
                    if result["total"]:
                        print(
                            f"[планировщик] обмен с 1С: выгружено {result['sent']}, "
                            f"ошибок {result['errors']}"
                        )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — цикл не должен падать целиком
            print(f"[планировщик] сбой итерации: {exc}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    bootstrap()
    task = asyncio.create_task(scheduler())
    try:
        yield
    finally:
        task.cancel()


app = FastAPI(title="CRM · Серверное оборудование", version=__version__, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")

for router in (
    dashboard.router,
    stock.router,
    assembly.router,
    deals.router,
    purchases.router,
    documents.router,
    catalog.router,
    partners.router,
    kyc.router,
    integrations.router,
    marketing.router,
    public.router,
    reports.router,
    settings.router,
):
    app.include_router(router)


@app.exception_handler(404)
async def not_found(request: Request, exc):
    return render(request, "404.html", status_code=404, title="Страница не найдена")


@app.exception_handler(IntegrityError)
async def integrity_error(request: Request, exc: IntegrityError):
    """Нарушение уникальности — это ошибка ввода, а не сбой приложения.

    Ограничения проверяются базой в момент фиксации транзакции, то есть уже
    за пределами обработчика маршрута, поэтому ловим их здесь и возвращаем
    пользователя на ту же страницу с понятным текстом.
    """
    detail = str(getattr(exc, "orig", exc))
    if "UNIQUE" in detail.upper():
        field = detail.rsplit(":", 1)[-1].strip()
        message = f"Такая запись уже существует ({field}). Измените значение и повторите."
    else:
        message = "Не удалось сохранить: данные нарушают ограничения базы."
    return redirect(back_url(request), err=message)


@app.get("/healthz", response_class=HTMLResponse, include_in_schema=False)
async def healthz():
    return "ok"


templates.env.globals["app_version"] = __version__
