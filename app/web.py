"""Общие утилиты веб-слоя: шаблоны, фильтры, разбор форм, флеш-сообщения."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

from fastapi import Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates

from app import models

BASE_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

MONTHS_GEN = [
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
]

# Разряды разделяем неразрывным пробелом, чтобы сумма не переносилась по строке.
NBSP = "\u00a0"


# --------------------------------------------------------------------------
# Фильтры шаблонов
# --------------------------------------------------------------------------


def money(value) -> str:
    """1234567.5 → «1 234 567,50»"""
    if value is None or value == "":
        return "—"
    if not isinstance(value, Decimal):
        try:
            value = Decimal(str(value))
        except (InvalidOperation, ValueError):
            return str(value)
    quantized = value.quantize(Decimal("0.01"))
    sign = "-" if quantized < 0 else ""
    whole, frac = f"{abs(quantized):.2f}".split(".")
    grouped = f"{int(whole):,}".replace(",", NBSP)
    return f"{sign}{grouped},{frac}"


def money0(value) -> str:
    """Округлённо, без копеек — для дашборда и заголовков."""
    if value is None:
        return "—"
    if not isinstance(value, Decimal):
        value = Decimal(str(value))
    return f"{int(value.quantize(Decimal('1'))):,}".replace(",", NBSP)


def num(value) -> str:
    if value is None:
        return "—"
    return f"{int(value):,}".replace(",", NBSP)


def rudate(value) -> str:
    if value is None:
        return "—"
    if isinstance(value, dt.datetime):
        value = value.date()
    return value.strftime("%d.%m.%Y")


def rudatetime(value) -> str:
    if value is None:
        return "—"
    return value.strftime("%d.%m.%Y %H:%M")


def rulongdate(value) -> str:
    """17 августа 2026 г. — для печатных форм."""
    if value is None:
        return "—"
    if isinstance(value, str):
        value = dt.date.fromisoformat(value)
    if isinstance(value, dt.datetime):
        value = value.date()
    return f"{value.day} {MONTHS_GEN[value.month - 1]} {value.year} г."


def isodate(value) -> str:
    if value is None:
        return ""
    if isinstance(value, dt.datetime):
        value = value.date()
    return value.isoformat()


templates.env.filters["money"] = money
templates.env.filters["money0"] = money0
templates.env.filters["num"] = num
templates.env.filters["rudate"] = rudate
templates.env.filters["rudatetime"] = rudatetime
templates.env.filters["rulongdate"] = rulongdate
templates.env.filters["isodate"] = isodate

templates.env.globals.update(
    CONDITIONS=models.CONDITIONS,
    UNIT_STATUSES=models.UNIT_STATUSES,
    MOVE_TYPES=models.MOVE_TYPES,
    DEAL_STAGES=models.DEAL_STAGES,
    PO_STATUSES=models.PO_STATUSES,
    ASSEMBLY_STATUSES=models.ASSEMBLY_STATUSES,
    DOC_TYPES=models.DOC_TYPES,
    PARTNER_KINDS=models.PARTNER_KINDS,
    FORM_FACTORS=models.FORM_FACTORS,
    KYC_STATUSES=models.KYC_STATUSES,
    RISK_LEVELS=models.RISK_LEVELS,
    RULE_LEVELS=models.RULE_LEVELS,
    SYNC_STATUSES=models.SYNC_STATUSES,
    SYNC_ENTITIES=models.SYNC_ENTITIES,
    PUBLICATION_KINDS=models.PUBLICATION_KINDS,
    PUBLICATION_STATUSES=models.PUBLICATION_STATUSES,
    CHANNELS=models.CHANNELS,
    CHANNEL_STATUSES=models.CHANNEL_STATUSES,
    ARTICLE_CATEGORIES=models.ARTICLE_CATEGORIES,
    today=dt.date.today,
    now=dt.datetime.now,
)


# --------------------------------------------------------------------------
# Рендер и редиректы
# --------------------------------------------------------------------------


def render(request: Request, template: str, status_code: int = 200, **context):
    context.setdefault("path", request.url.path)
    context.setdefault("ok", request.query_params.get("ok"))
    context.setdefault("err", request.query_params.get("err"))
    # Starlette 1.x принимает request первым аргументом и сам кладёт его в контекст.
    return templates.TemplateResponse(request, template, context, status_code=status_code)


def back_url(request: Request, default: str = "/") -> str:
    """Адрес, с которого пришёл пользователь, без старых флеш-сообщений."""
    referer = request.headers.get("referer")
    if not referer:
        return default
    parts = urlsplit(referer)
    if parts.netloc and parts.netloc != request.url.netloc:
        return default
    query = [
        (key, value)
        for key, value in parse_qsl(parts.query)
        if key not in ("ok", "err")
    ]
    return urlunsplit(("", "", parts.path or default, urlencode(query), ""))


def redirect(url: str, ok: str = "", err: str = "") -> RedirectResponse:
    """Redirect с флеш-сообщением в query-строке — локальному приложению
    этого достаточно, отдельное хранилище сессий не нужно."""
    if ok or err:
        sep = "&" if "?" in url else "?"
        key, text = ("ok", ok) if ok else ("err", err)
        url = f"{url}{sep}{key}={quote(text)}"
    return RedirectResponse(url, status_code=303)


# --------------------------------------------------------------------------
# Разбор значений форм
# --------------------------------------------------------------------------


def _unformat(value) -> str:
    """Убирает разделители разрядов — пользователь мог вставить «1 234 567,89»."""
    return str(value).strip().replace(" ", "").replace("\u00a0", "").replace("\u202f", "")


def to_int(value, default: int = 0) -> int:
    try:
        return int(_unformat(value))
    except (TypeError, ValueError):
        return default


def to_dec(value, default: str = "0") -> Decimal:
    if value is None or str(value).strip() == "":
        return Decimal(default)
    try:
        return Decimal(_unformat(value).replace(",", ".")).quantize(Decimal("0.01"))
    except InvalidOperation:
        return Decimal(default)
    text = str(value).strip().replace(" ", "").replace(" ", "").replace(",", NBSP)
    try:
        return Decimal(text).quantize(Decimal("0.01"))
    except InvalidOperation:
        return Decimal(default)


def to_date(value, default: dt.date | None = None) -> dt.date | None:
    if not value:
        return default
    try:
        return dt.date.fromisoformat(str(value).strip())
    except ValueError:
        return default


def to_bool(value) -> bool:
    return str(value).lower() in ("1", "true", "on", "yes", "да")


def form_rows(form, *fields: str) -> list[dict]:
    """Собирает построчные данные табличных форм.

    В форме позиции приходят параллельными списками (item_product[], item_qty[]…);
    здесь они сшиваются обратно в строки. Строки без первого поля отбрасываются —
    это пустые заготовки, которые пользователь не заполнил.
    """
    columns = {field: form.getlist(f"item_{field}") for field in fields}
    length = max((len(v) for v in columns.values()), default=0)
    rows = []
    for index in range(length):
        row = {
            field: (values[index] if index < len(values) else "")
            for field, values in columns.items()
        }
        if str(row.get(fields[0], "")).strip():
            rows.append(row)
    return rows
