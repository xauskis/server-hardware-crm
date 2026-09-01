"""Маркетинг: новости с автопостингом и статьи-аналитика."""

from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Depends, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.db import TransactionalRoute, get_session
from app.models import (
    ARTICLE_CATEGORIES,
    CHANNELS,
    Publication,
    PublicationChannel,
)
from app.services import marketing as service
from app.web import redirect, render, to_int

router = APIRouter(prefix="/marketing", route_class=TransactionalRoute)


def _parse_dt(value: str) -> dt.datetime | None:
    if not value:
        return None
    for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return dt.datetime.strptime(value.strip(), fmt)
        except ValueError:
            continue
    return None


def _apply(session: Session, publication: Publication, form) -> None:
    title = str(form.get("title", "")).strip()
    if title and title != publication.title:
        publication.title = title
        if not str(form.get("slug", "")).strip():
            publication.slug = service.unique_slug(session, title, publication.id)

    manual_slug = str(form.get("slug", "")).strip()
    if manual_slug:
        publication.slug = service.slugify(manual_slug)

    publication.summary = str(form.get("summary", "")).strip()
    publication.body = str(form.get("body", ""))
    publication.cover_url = str(form.get("cover_url", "")).strip()
    publication.category = str(form.get("category", "")).strip()
    publication.tags = str(form.get("tags", "")).strip()
    publication.author = str(form.get("author", "")).strip()

    targets = [c for c in form.getlist("targets") if c in CHANNELS]
    publication.targets = ",".join(targets) if targets else "site"


@router.get("")
async def index(request: Request, session: Session = Depends(get_session)):
    counts = {
        kind: {
            status: session.scalar(
                select(func.count(Publication.id)).where(
                    Publication.kind == kind, Publication.status == status
                )
            )
            or 0
            for status in ("draft", "scheduled", "published")
        }
        for kind in ("news", "article")
    }

    scheduled = list(
        session.scalars(
            select(Publication)
            .where(Publication.status == "scheduled")
            .order_by(Publication.publish_at)
            .limit(10)
        )
    )
    recent = list(
        session.scalars(
            select(Publication)
            .where(Publication.status == "published")
            .order_by(Publication.published_at.desc())
            .limit(10)
        )
    )
    problems = list(
        session.scalars(
            select(PublicationChannel)
            .where(PublicationChannel.status == "error")
            .order_by(PublicationChannel.id.desc())
            .limit(10)
        )
    )

    settings = service.get_settings(session)
    return render(
        request,
        "marketing/index.html",
        title="Маркетинг",
        counts=counts,
        scheduled=scheduled,
        recent=recent,
        problems=problems,
        settings=settings,
        suggestions_count=len(service.suggest_drafts(session)),
        feed_base=str(request.base_url).rstrip("/"),
    )


@router.get("/news")
async def news(request: Request, session: Session = Depends(get_session)):
    return _listing(request, session, "news", "Новости")


@router.get("/articles")
async def articles(request: Request, session: Session = Depends(get_session)):
    return _listing(request, session, "article", "Статьи и аналитика")


def _listing(request: Request, session: Session, kind: str, title: str):
    status = request.query_params.get("status", "").strip()
    search = request.query_params.get("q", "").strip()

    stmt = select(Publication).where(Publication.kind == kind)
    if status:
        stmt = stmt.where(Publication.status == status)
    if search:
        like = f"%{search}%"
        stmt = stmt.where(Publication.title.ilike(like) | Publication.body.ilike(like))

    rows = list(session.scalars(stmt.order_by(Publication.id.desc())))
    return render(
        request,
        "marketing/list.html",
        title=title,
        kind=kind,
        rows=rows,
        status=status,
        search=search,
    )


@router.get("/new")
async def new(request: Request, session: Session = Depends(get_session)):
    kind = request.query_params.get("kind", "news")
    return render(
        request,
        "marketing/editor.html",
        title="Новая публикация",
        publication=None,
        kind=kind if kind in ("news", "article") else "news",
        categories=ARTICLE_CATEGORIES,
        deliveries=[],
        settings=service.get_settings(session),
    )


@router.post("/new")
async def create(request: Request, session: Session = Depends(get_session)):
    form = await request.form()
    title = str(form.get("title", "")).strip()
    if not title:
        return redirect("/marketing/new", err="Укажите заголовок")

    kind = str(form.get("kind", "news"))
    publication = Publication(
        kind=kind if kind in ("news", "article") else "news",
        title=title,
        slug=service.unique_slug(session, title),
        status="draft",
    )
    session.add(publication)
    session.flush()
    _apply(session, publication, form)

    return redirect(f"/marketing/{publication.id}", ok=f"Черновик «{title}» создан")


@router.get("/suggestions")
async def suggestions(request: Request, session: Session = Depends(get_session)):
    return render(
        request,
        "marketing/suggestions.html",
        title="Черновики из событий склада",
        items=service.suggest_drafts(session),
    )


@router.post("/suggestions/create")
async def create_from_suggestion(request: Request, session: Session = Depends(get_session)):
    form = await request.form()
    suggestion = {
        "key": str(form.get("key", "")).strip(),
        "title": str(form.get("title", "")).strip(),
        "body": str(form.get("body", "")),
    }
    if not suggestion["title"]:
        return redirect("/marketing/suggestions", err="Пустая заготовка")

    publication = service.create_from_suggestion(session, suggestion)
    return redirect(
        f"/marketing/{publication.id}",
        ok="Черновик создан — отредактируйте и опубликуйте",
    )


@router.post("/preview")
async def preview(request: Request):
    """Предпросмотр тем же рендером, что и публикация, — без второй реализации."""
    from fastapi.responses import HTMLResponse

    from app.services import markdown

    form = await request.form()
    return HTMLResponse(markdown.render(str(form.get("body", ""))))


@router.post("/delivery/{delivery_id}/retry")
async def retry_delivery(
    request: Request, delivery_id: int, session: Session = Depends(get_session)
):
    delivery = session.get(PublicationChannel, delivery_id)
    if delivery is None:
        return redirect("/marketing", err="Отправка не найдена")

    await run_in_threadpool(service.retry_delivery, session, delivery)
    back = f"/marketing/{delivery.publication_id}"
    if delivery.status == "sent":
        return redirect(back, ok=f"Канал «{CHANNELS.get(delivery.channel)}»: отправлено")
    return redirect(back, err=f"Канал «{CHANNELS.get(delivery.channel)}»: {delivery.error}")


@router.get("/{publication_id}")
async def editor(request: Request, publication_id: int, session: Session = Depends(get_session)):
    publication = session.get(Publication, publication_id)
    if publication is None:
        return redirect("/marketing", err="Публикация не найдена")

    return render(
        request,
        "marketing/editor.html",
        title=publication.title,
        publication=publication,
        kind=publication.kind,
        categories=ARTICLE_CATEGORIES,
        deliveries=publication.deliveries,
        preview=service.render_body(publication),
        settings=service.get_settings(session),
        public_url=service.public_link(service.get_settings(session), publication),
        feed_base=str(request.base_url).rstrip("/"),
    )


@router.post("/{publication_id}")
async def update(request: Request, publication_id: int, session: Session = Depends(get_session)):
    publication = session.get(Publication, publication_id)
    if publication is None:
        return redirect("/marketing", err="Публикация не найдена")

    form = await request.form()
    _apply(session, publication, form)
    return redirect(f"/marketing/{publication_id}", ok="Сохранено")


@router.post("/{publication_id}/publish")
async def publish(request: Request, publication_id: int, session: Session = Depends(get_session)):
    publication = session.get(Publication, publication_id)
    if publication is None:
        return redirect("/marketing", err="Публикация не найдена")
    if not publication.body.strip():
        return redirect(f"/marketing/{publication_id}", err="Пустой текст — публиковать нечего")

    stats = await run_in_threadpool(service.publish, session, publication, True)

    parts = [f"каналов доставлено: {stats['sent']}"]
    if stats.get("stubs"):
        parts.append(f"не настроено: {stats['stubs']}")
    if stats["errors"]:
        parts.append(f"ошибок: {stats['errors']}")
    message = f"Опубликовано ({', '.join(parts)})"

    if stats["errors"]:
        return redirect(f"/marketing/{publication_id}", err=message)
    return redirect(f"/marketing/{publication_id}", ok=message)


@router.post("/{publication_id}/schedule")
async def schedule(request: Request, publication_id: int, session: Session = Depends(get_session)):
    publication = session.get(Publication, publication_id)
    if publication is None:
        return redirect("/marketing", err="Публикация не найдена")

    form = await request.form()
    when = _parse_dt(str(form.get("publish_at", "")))
    if when is None:
        return redirect(f"/marketing/{publication_id}", err="Укажите дату и время публикации")
    if when <= dt.datetime.now():
        return redirect(
            f"/marketing/{publication_id}",
            err="Время публикации уже прошло — выберите будущий момент или опубликуйте сразу",
        )

    publication.publish_at = when
    publication.status = "scheduled"
    return redirect(
        f"/marketing/{publication_id}",
        ok=f"Запланировано на {when:%d.%m.%Y %H:%M} — уйдёт на сайт автоматически",
    )


@router.post("/{publication_id}/unpublish")
async def unpublish(request: Request, publication_id: int, session: Session = Depends(get_session)):
    publication = session.get(Publication, publication_id)
    if publication is None:
        return redirect("/marketing", err="Публикация не найдена")

    publication.status = "draft"
    publication.publish_at = None
    return redirect(
        f"/marketing/{publication_id}",
        ok="Снято с публикации — из фида сайта материал пропадёт при следующем обновлении",
    )


@router.post("/{publication_id}/delete")
async def delete(request: Request, publication_id: int, session: Session = Depends(get_session)):
    publication = session.get(Publication, publication_id)
    if publication is None:
        return redirect("/marketing", err="Публикация не найдена")

    kind = publication.kind
    title = publication.title
    session.delete(publication)
    section = "/marketing/news" if kind == "news" else "/marketing/articles"
    return redirect(section, ok=f"«{title}» удалена")
