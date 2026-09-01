"""Маркетинг: новости и статьи, публикация и автопостинг.

Новости и статьи хранятся в одной таблице и различаются процессом:
новость планируется на дату и уходит на сайт сама, статья публикуется
вручную из редактора. Отдача наружу — публичный JSON и RSS: сайт (Битрикс)
забирает их сам, поэтому CRM ничего не знает о его устройстве.

Каналы Telegram и ВКонтакте работают через свои HTTP API. Пока токены не
заданы, вместо отправки пишется отметка «заглушка» — сценарий публикации
проверяется целиком, наружу ничего не уходит.
"""

from __future__ import annotations

import datetime as dt
import json
import urllib.error
import urllib.parse
import urllib.request

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    Assembly,
    IntegrationSettings,
    Product,
    Publication,
    PublicationChannel,
    Receipt,
)
from app.services import markdown

TIMEOUT = 20

TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}


class ChannelError(Exception):
    """Канал публикации отказал."""


# --------------------------------------------------------------------------
# Служебное
# --------------------------------------------------------------------------


def get_settings(session: Session) -> IntegrationSettings:
    settings = session.scalar(select(IntegrationSettings).limit(1))
    if settings is None:
        settings = IntegrationSettings()
        session.add(settings)
        session.flush()
    return settings


def slugify(title: str) -> str:
    text = (title or "").strip().lower()
    result = []
    for char in text:
        if char in TRANSLIT:
            result.append(TRANSLIT[char])
        elif char.isalnum() and char.isascii():
            result.append(char)
        elif char in " -_/":
            result.append("-")
    slug = "".join(result)
    while "--" in slug:
        slug = slug.replace("--", "-")
    return slug.strip("-")[:200] or "post"


def unique_slug(session: Session, title: str, exclude_id: int | None = None) -> str:
    base = slugify(title)
    candidate = base
    index = 2
    while True:
        stmt = select(Publication).where(Publication.slug == candidate)
        if exclude_id:
            stmt = stmt.where(Publication.id != exclude_id)
        if session.scalar(stmt) is None:
            return candidate
        candidate = f"{base}-{index}"
        index += 1


def render_body(publication: Publication) -> str:
    return markdown.render(publication.body)


def excerpt(publication: Publication, limit: int = 220) -> str:
    if publication.summary.strip():
        return publication.summary.strip()
    return markdown.to_plain(publication.body, limit)


# --------------------------------------------------------------------------
# Каналы доставки
# --------------------------------------------------------------------------


def _post_json(url: str, data: dict) -> dict:
    body = urllib.parse.urlencode(data).encode("utf-8")
    request = urllib.request.Request(url, data=body, method="POST")
    request.add_header("Content-Type", "application/x-www-form-urlencoded")
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise ChannelError(f"HTTP {exc.code}: {exc.reason}") from exc
    except urllib.error.URLError as exc:
        raise ChannelError(f"нет связи: {exc.reason}") from exc
    except json.JSONDecodeError as exc:
        raise ChannelError("сервис вернул не-JSON") from exc


def send_telegram(settings: IntegrationSettings, publication: Publication) -> tuple[str, bool]:
    """Возвращает (идентификатор сообщения, признак заглушки)."""
    if not (settings.telegram_enabled and settings.telegram_bot_token and settings.telegram_chat_id):
        return "", True

    link = public_link(settings, publication)
    text = f"<b>{publication.title}</b>\n\n{excerpt(publication, 600)}"
    if link:
        text += f"\n\n{link}"

    result = _post_json(
        f"https://api.telegram.org/bot{settings.telegram_bot_token}/sendMessage",
        {
            "chat_id": settings.telegram_chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": "false",
        },
    )
    if not result.get("ok"):
        raise ChannelError(str(result.get("description", "Telegram отклонил сообщение")))
    return str(result.get("result", {}).get("message_id", "")), False


def send_vk(settings: IntegrationSettings, publication: Publication) -> tuple[str, bool]:
    if not (settings.vk_enabled and settings.vk_access_token and settings.vk_group_id):
        return "", True

    link = public_link(settings, publication)
    message = f"{publication.title}\n\n{excerpt(publication, 800)}"
    if link:
        message += f"\n\n{link}"

    group = settings.vk_group_id.lstrip("-")
    result = _post_json(
        "https://api.vk.com/method/wall.post",
        {
            "owner_id": f"-{group}",
            "from_group": "1",
            "message": message,
            "access_token": settings.vk_access_token,
            "v": "5.199",
        },
    )
    if "error" in result:
        raise ChannelError(str(result["error"].get("error_msg", "ВКонтакте отклонил запись")))
    return str(result.get("response", {}).get("post_id", "")), False


def public_link(settings: IntegrationSettings, publication: Publication) -> str:
    base = (settings.site_base_url or "").strip().rstrip("/")
    if not base:
        return ""
    section = "news" if publication.kind == "news" else "articles"
    return f"{base}/{section}/{publication.slug}"


CHANNEL_SENDERS = {"telegram": send_telegram, "vk": send_vk}


# --------------------------------------------------------------------------
# Публикация
# --------------------------------------------------------------------------


def publish(session: Session, publication: Publication, force: bool = False) -> dict:
    """Публикует материал и разносит по выбранным каналам.

    Сайт получает публикацию через фид — отдельной отправки не требуется,
    достаточно перевести материал в статус «Опубликована».
    """
    if publication.status == "published" and not force:
        return {"already": True, "sent": 0, "errors": 0}

    now = dt.datetime.now()
    publication.status = "published"
    publication.published_at = publication.published_at or now
    if publication.publish_at is None:
        publication.publish_at = now

    settings = get_settings(session)
    stats = {"already": False, "sent": 0, "errors": 0, "stubs": 0}

    for channel in publication.target_list:
        delivery = session.scalar(
            select(PublicationChannel).where(
                PublicationChannel.publication_id == publication.id,
                PublicationChannel.channel == channel,
            )
        )
        if delivery is None:
            delivery = PublicationChannel(publication_id=publication.id, channel=channel)
            session.add(delivery)

        if delivery.status == "sent" and not force:
            continue

        if channel == "site":
            delivery.status = "sent" if settings.feed_enabled else "disabled"
            delivery.external_id = publication.slug
            delivery.sent_at = now
            delivery.error = ""
            delivery.is_stub = False
            stats["sent"] += 1 if delivery.status == "sent" else 0
            continue

        sender = CHANNEL_SENDERS.get(channel)
        if sender is None:
            delivery.status = "disabled"
            delivery.error = f"Канал «{channel}» не поддерживается"
            continue

        try:
            external_id, is_stub = sender(settings, publication)
        except ChannelError as exc:
            delivery.status = "error"
            delivery.error = str(exc)
            stats["errors"] += 1
            continue

        delivery.is_stub = is_stub
        delivery.external_id = external_id
        delivery.error = ""
        delivery.sent_at = now
        if is_stub:
            delivery.status = "disabled"
            delivery.error = "Канал не настроен — отправка не выполнялась"
            stats["stubs"] += 1
        else:
            delivery.status = "sent"
            stats["sent"] += 1

    session.flush()
    return stats


def publish_due(session: Session) -> int:
    """Публикует всё, чей срок наступил. Точка входа планировщика."""
    now = dt.datetime.now()
    due = list(
        session.scalars(
            select(Publication).where(
                Publication.status == "scheduled",
                Publication.publish_at.is_not(None),
                Publication.publish_at <= now,
            )
        )
    )
    for publication in due:
        publish(session, publication)
    return len(due)


def retry_delivery(session: Session, delivery: PublicationChannel) -> dict:
    publication = session.get(Publication, delivery.publication_id)
    if publication is None:
        return {"errors": 1}
    delivery.status = "pending"
    return publish(session, publication, force=True)


# --------------------------------------------------------------------------
# Автоматические черновики из событий CRM
# --------------------------------------------------------------------------


def suggest_drafts(session: Session, days: int = 14) -> list[dict]:
    """Предлагает темы новостей по тому, что реально происходило на складе.

    Черновики не публикуются сами: система готовит заготовку, решение и текст
    остаются за человеком.
    """
    since = dt.date.today() - dt.timedelta(days=days)
    suggestions: list[dict] = []

    for receipt in session.scalars(
        select(Receipt).where(Receipt.date >= since).order_by(Receipt.id.desc()).limit(20)
    ):
        if not receipt.items:
            continue
        key = f"receipt:{receipt.id}"
        if _draft_exists(session, key):
            continue
        names = [item.product.display for item in receipt.items[:3]]
        total_qty = sum(item.qty for item in receipt.items)
        suggestions.append(
            {
                "key": key,
                "title": f"Пополнение склада: {names[0]}"
                + (f" и ещё {len(receipt.items) - 1} позиции" if len(receipt.items) > 1 else ""),
                "body": (
                    f"На склад поступило {total_qty} ед. оборудования.\n\n"
                    + "\n".join(f"- {name}" for name in names)
                    + "\n\nПозиции доступны к заказу. Уточняйте наличие и конфигурацию "
                    "у менеджеров."
                ),
                "reason": f"Поступление {receipt.number} от {receipt.date:%d.%m.%Y}",
            }
        )

    for assembly in session.scalars(
        select(Assembly)
        .where(Assembly.status == "assembled", Assembly.date >= since)
        .order_by(Assembly.id.desc())
        .limit(10)
    ):
        key = f"assembly:{assembly.id}"
        if _draft_exists(session, key):
            continue
        specs = assembly.result_product.specs or ""
        suggestions.append(
            {
                "key": key,
                "title": f"Собрали {assembly.result_product.display} под заказ",
                "body": (
                    f"Собрали и протестировали конфигурацию на базе "
                    f"{assembly.result_product.display}.\n\n"
                    + (f"{specs}\n\n" if specs else "")
                    + f"Комплектующих в сборке: {len(assembly.components)}. "
                    "Собираем серверы под задачу заказчика — от файлового хранилища "
                    "до узла виртуализации."
                ),
                "reason": f"Сборка {assembly.number} от {assembly.date:%d.%m.%Y}",
            }
        )

    low = [
        row for row in _fresh_arrivals(session, since)
    ]
    if low:
        key = f"arrivals:{since.isoformat()}"
        if not _draft_exists(session, key):
            suggestions.append(
                {
                    "key": key,
                    "title": "Новые позиции в наличии",
                    "body": "Пополнили ассортимент:\n\n"
                    + "\n".join(f"- {name}" for name in low[:8]),
                    "reason": f"Новых позиций с {since:%d.%m.%Y}: {len(low)}",
                }
            )

    return suggestions


def _fresh_arrivals(session: Session, since: dt.date) -> list[str]:
    products = session.scalars(
        select(Product).where(Product.is_active.is_(True)).order_by(Product.id.desc()).limit(40)
    )
    return [p.display for p in products if p.created_at.date() >= since]


def _draft_exists(session: Session, key: str) -> bool:
    return session.scalar(
        select(Publication).where(Publication.source_event == key)
    ) is not None


def create_from_suggestion(session: Session, suggestion: dict, author: str = "") -> Publication:
    publication = Publication(
        kind="news",
        title=suggestion["title"],
        slug=unique_slug(session, suggestion["title"]),
        summary=markdown.to_plain(suggestion["body"], 200),
        body=suggestion["body"],
        status="draft",
        targets="site",
        author=author,
        source_event=suggestion["key"],
    )
    session.add(publication)
    session.flush()
    return publication


# --------------------------------------------------------------------------
# Данные для публичных фидов
# --------------------------------------------------------------------------


def published(session: Session, kind: str = "", limit: int = 50) -> list[Publication]:
    stmt = select(Publication).where(Publication.status == "published")
    if kind:
        stmt = stmt.where(Publication.kind == kind)
    return list(session.scalars(stmt.order_by(Publication.published_at.desc()).limit(limit)))


def as_feed_item(settings: IntegrationSettings, publication: Publication) -> dict:
    return {
        "id": publication.id,
        "kind": publication.kind,
        "slug": publication.slug,
        "title": publication.title,
        "summary": excerpt(publication),
        "category": publication.category,
        "tags": [t.strip() for t in publication.tags.split(",") if t.strip()],
        "author": publication.author,
        "cover": publication.cover_url,
        "url": public_link(settings, publication),
        "published_at": publication.published_at.isoformat() if publication.published_at else None,
        "reading_minutes": publication.reading_minutes,
        "html": render_body(publication),
    }
