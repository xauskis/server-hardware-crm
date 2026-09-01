"""Публичные фиды для сайта.

Сайт (Битрикс) забирает контент сам: JSON для рендера разделов и RSS для
агрегаторов. CRM ничего не знает об устройстве сайта — меняется он,
а не интеграция.

Раздача идёт только опубликованных материалов, без служебных полей.
"""

from __future__ import annotations

import datetime as dt
from email.utils import format_datetime
from xml.sax.saxutils import escape

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import TransactionalRoute, get_session
from app.models import Publication
from app.services import marketing as service
from app.web import to_int

router = APIRouter(prefix="/feed", route_class=TransactionalRoute)

CACHE_HEADERS = {"Cache-Control": "public, max-age=300"}


def _feed_disabled() -> JSONResponse:
    return JSONResponse(
        {"error": "feed_disabled", "message": "Отдача фида выключена в настройках CRM."},
        status_code=503,
    )


def _collect(session: Session, kind: str, limit: int) -> tuple[list[dict], object]:
    settings = service.get_settings(session)
    items = [
        service.as_feed_item(settings, publication)
        for publication in service.published(session, kind, limit)
    ]
    return items, settings


@router.get("/news.json")
async def news_feed(request: Request, session: Session = Depends(get_session)):
    settings = service.get_settings(session)
    if not settings.feed_enabled:
        return _feed_disabled()
    items, _ = _collect(session, "news", to_int(request.query_params.get("limit"), 50))
    return JSONResponse(
        {"kind": "news", "count": len(items), "items": items}, headers=CACHE_HEADERS
    )


@router.get("/articles.json")
async def articles_feed(request: Request, session: Session = Depends(get_session)):
    settings = service.get_settings(session)
    if not settings.feed_enabled:
        return _feed_disabled()
    items, _ = _collect(session, "article", to_int(request.query_params.get("limit"), 50))
    return JSONResponse(
        {"kind": "article", "count": len(items), "items": items}, headers=CACHE_HEADERS
    )


@router.get("/all.json")
async def all_feed(request: Request, session: Session = Depends(get_session)):
    settings = service.get_settings(session)
    if not settings.feed_enabled:
        return _feed_disabled()
    items, _ = _collect(session, "", to_int(request.query_params.get("limit"), 100))
    return JSONResponse({"count": len(items), "items": items}, headers=CACHE_HEADERS)


@router.get("/item/{slug}.json")
async def item_feed(request: Request, slug: str, session: Session = Depends(get_session)):
    settings = service.get_settings(session)
    if not settings.feed_enabled:
        return _feed_disabled()

    publication = session.scalar(
        select(Publication).where(
            Publication.slug == slug, Publication.status == "published"
        )
    )
    if publication is None:
        return JSONResponse(
            {"error": "not_found", "message": "Материал не найден или не опубликован."},
            status_code=404,
        )

    publication.views += 1
    return JSONResponse(
        service.as_feed_item(settings, publication), headers=CACHE_HEADERS
    )


@router.get("/rss.xml")
async def rss(request: Request, session: Session = Depends(get_session)):
    settings = service.get_settings(session)
    if not settings.feed_enabled:
        return Response("Фид выключен", status_code=503, media_type="text/plain")

    from app.services.documents import get_company

    company = get_company(session)
    kind = request.query_params.get("kind", "")
    site = (settings.site_base_url or str(request.base_url)).rstrip("/")
    items = service.published(session, kind if kind in ("news", "article") else "", 50)

    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<rss version="2.0"><channel>',
        f"<title>{escape(company.name)} — новости и аналитика</title>",
        f"<link>{escape(site)}</link>",
        f"<description>{escape('Новости компании и аналитика рынка серверного оборудования')}</description>",
        "<language>ru</language>",
        f"<lastBuildDate>{format_datetime(dt.datetime.now())}</lastBuildDate>",
    ]

    for publication in items:
        link = service.public_link(settings, publication) or f"{site}/{publication.slug}"
        published_at = publication.published_at or publication.created_at
        parts.extend(
            [
                "<item>",
                f"<title>{escape(publication.title)}</title>",
                f"<link>{escape(link)}</link>",
                f"<guid isPermaLink='false'>publication-{publication.id}</guid>",
                f"<pubDate>{format_datetime(published_at)}</pubDate>",
                f"<description>{escape(service.excerpt(publication))}</description>",
                f"<category>{escape(publication.category or ('Новости' if publication.kind == 'news' else 'Аналитика'))}</category>",
                "</item>",
            ]
        )

    parts.append("</channel></rss>")
    return Response(
        "".join(parts), media_type="application/rss+xml; charset=utf-8", headers=CACHE_HEADERS
    )
