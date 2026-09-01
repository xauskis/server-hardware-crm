"""Обмен с облачной 1С через стандартный интерфейс OData.

Подключение
-----------
Адрес приложения в 1С:Фреш выглядит так:

    https://1cfresh.com/a/<конфигурация>/<номер>/odata/standard.odata/

Авторизация — HTTP Basic под отдельным служебным пользователем. Завести его
и разрешить состав объектов нужно в самой 1С:
*Администрирование → Синхронизация данных → Настройки стандартного интерфейса
OData* — на вкладке «Авторизация» создать пользователя (роль
«УдалённыйДоступOData» назначится сама), на вкладке «Состав» отметить
справочники, которые мы будем писать.

Что синхронизируется
--------------------
Ведущая система по складу — CRM, поэтому в 1С уходят справочники:

    контрагенты   только после успешной проверки KYC
    номенклатура  чтобы позиции существовали в учёте

Остатки **читаются** из 1С для сверки, но документы движения товара
автоматически не создаются: их структура зависит от конфигурации, и
ошибочно проведённый документ испортил бы учёт. Сверка показывает
расхождения, проводит их бухгалтер.

Имена объектов OData различаются между Бухгалтерией, УТ, УНФ и ERP, поэтому
они вынесены в настройки: пресеты в ONEC_PRESETS, а любое имя можно
переопределить вручную.
"""

from __future__ import annotations

import base64
import datetime as dt
import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    ONEC_PRESETS,
    IntegrationSettings,
    Partner,
    Product,
    SyncTask,
)
from app.services import stock as stock_service

TIMEOUT = 30
MAX_ATTEMPTS = 5

# Символы синтаксиса OData, которые нельзя кодировать; кириллица в именах
# объектов кодируется, иначе 1С не примет запрос.
ODATA_SAFE = "/()'$=&?,"


class OneCError(Exception):
    """1С недоступна, отказала в доступе или вернула ошибку."""


@dataclass
class StockDiff:
    product: Product
    crm_qty: int
    onec_qty: int

    @property
    def delta(self) -> int:
        return self.crm_qty - self.onec_qty

    @property
    def matched(self) -> bool:
        return self.delta == 0


# --------------------------------------------------------------------------
# Клиенты
# --------------------------------------------------------------------------


class OneCClient:
    """Боевой клиент OData. Вызовы блокирующие — запускать через threadpool."""

    is_stub = False

    def __init__(self, base_url: str, username: str, password: str):
        if not base_url.strip():
            raise OneCError("Не задан адрес базы 1С.")
        self.base_url = base_url.strip().rstrip("/")
        token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
        self.auth_header = f"Basic {token}"

    # -- низкий уровень ----------------------------------------------------

    def _request(self, method: str, path: str, body: dict | None = None) -> dict:
        # Имена объектов кириллические — обязательно кодируем путь
        encoded = urllib.parse.quote(path, safe=ODATA_SAFE)
        url = f"{self.base_url}/{encoded}"
        url += ("&" if "?" in url else "?") + "$format=json"

        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        request = urllib.request.Request(url, data=data, method=method)
        request.add_header("Authorization", self.auth_header)
        request.add_header("Accept", "application/json")
        if data is not None:
            request.add_header("Content-Type", "application/json")

        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
                raw = response.read().decode("utf-8")
                return json.loads(raw) if raw.strip() else {}
        except urllib.error.HTTPError as exc:
            raise OneCError(_http_message(exc)) from exc
        except urllib.error.URLError as exc:
            raise OneCError(f"Нет связи с 1С: {exc.reason}") from exc
        except json.JSONDecodeError as exc:
            raise OneCError("1С вернула ответ не в формате JSON.") from exc

    # -- операции ----------------------------------------------------------

    def test_connection(self, entity: str) -> str:
        result = self._request("GET", f"{entity}?$top=1")
        count = len(result.get("value", []))
        return f"Подключение работает, объект «{entity}» доступен (записей в пробе: {count})."

    def find_by_field(self, entity: str, field: str, value: str) -> dict | None:
        escaped = str(value).replace("'", "''")
        result = self._request("GET", f"{entity}?$filter={field} eq '{escaped}'&$top=1")
        rows = result.get("value", [])
        return rows[0] if rows else None

    def create(self, entity: str, fields: dict) -> dict:
        return self._request("POST", entity, fields)

    def update(self, entity: str, ref: str, fields: dict) -> dict:
        return self._request("PATCH", f"{entity}(guid'{ref}')", fields)

    def read_all(self, entity: str, select_fields: str = "", top: int = 2000) -> list[dict]:
        query = f"{entity}?$top={top}"
        if select_fields:
            query += f"&$select={select_fields}"
        return self._request("GET", query).get("value", [])


class StubOneCClient:
    """Заглушка: ведёт себя как 1С, но никуда не ходит.

    Выдаёт устойчивые псевдо-GUID, чтобы очередь, повторные отправки и
    привязка Ref_Key проверялись до подключения реальной базы.
    """

    is_stub = True

    def __init__(self):
        self._store: dict[str, dict] = {}

    @staticmethod
    def _fake_ref(seed: str) -> str:
        import hashlib

        digest = hashlib.md5(seed.encode("utf-8")).hexdigest()
        return f"{digest[:8]}-{digest[8:12]}-{digest[12:16]}-{digest[16:20]}-{digest[20:32]}"

    def test_connection(self, entity: str) -> str:
        return (
            f"Заглушка: реальное подключение к 1С не настроено. "
            f"Объект «{entity}» принят условно — данные никуда не уходят."
        )

    def find_by_field(self, entity: str, field: str, value: str) -> dict | None:
        return self._store.get(f"{entity}:{field}:{value}")

    def create(self, entity: str, fields: dict) -> dict:
        ref = self._fake_ref(entity + json.dumps(fields, ensure_ascii=False, sort_keys=True))
        record = dict(fields, Ref_Key=ref)
        self._store[f"{entity}:Description:{fields.get('Description', '')}"] = record
        return record

    def update(self, entity: str, ref: str, fields: dict) -> dict:
        return dict(fields, Ref_Key=ref)

    def read_all(self, entity: str, select_fields: str = "", top: int = 2000) -> list[dict]:
        return []


def get_settings(session: Session) -> IntegrationSettings:
    settings = session.scalar(select(IntegrationSettings).limit(1))
    if settings is None:
        settings = IntegrationSettings()
        session.add(settings)
        session.flush()
    return settings


def get_client(session: Session):
    settings = get_settings(session)
    if settings.onec_enabled and settings.onec_base_url.strip() and settings.onec_username.strip():
        return OneCClient(settings.onec_base_url, settings.onec_username, settings.onec_password)
    return StubOneCClient()


# --------------------------------------------------------------------------
# Очередь выгрузки
# --------------------------------------------------------------------------


def enqueue(session: Session, entity_type: str, entity_id: int, operation: str = "upsert") -> SyncTask:
    """Ставит объект в очередь. Повторная постановка не плодит дубликаты."""
    pending = session.scalar(
        select(SyncTask).where(
            SyncTask.entity_type == entity_type,
            SyncTask.entity_id == entity_id,
            SyncTask.status == "pending",
        )
    )
    if pending is not None:
        return pending

    task = SyncTask(entity_type=entity_type, entity_id=entity_id, operation=operation)
    session.add(task)
    session.flush()
    return task


def pending_count(session: Session) -> int:
    from sqlalchemy import func

    return session.scalar(
        select(func.count(SyncTask.id)).where(SyncTask.status == "pending")
    ) or 0


def process_queue(session: Session, limit: int = 25) -> dict:
    """Разбирает очередь. Возвращает сводку по результатам."""
    tasks = list(
        session.scalars(
            select(SyncTask)
            .where(SyncTask.status == "pending", SyncTask.attempts < MAX_ATTEMPTS)
            .order_by(SyncTask.id)
            .limit(limit)
        )
    )
    if not tasks:
        return {"sent": 0, "errors": 0, "skipped": 0, "total": 0}

    client = get_client(session)
    settings = get_settings(session)
    result = {"sent": 0, "errors": 0, "skipped": 0, "total": len(tasks)}

    for task in tasks:
        task.attempts += 1
        task.is_stub = client.is_stub
        try:
            if task.entity_type == "partner":
                outcome = _push_partner(session, client, settings, task)
            elif task.entity_type == "product":
                outcome = _push_product(session, client, settings, task)
            else:
                outcome = ("skipped", "", f"Тип «{task.entity_type}» не выгружается автоматически")
            status, ref, message = outcome
        except OneCError as exc:
            status, ref, message = "error", "", str(exc)

        task.status = status
        task.external_ref = ref or task.external_ref
        task.last_error = "" if status == "sent" else message
        task.processed_at = dt.datetime.now()
        result[status if status in result else "skipped"] += 1

    session.flush()
    return result


def _push_partner(session, client, settings, task) -> tuple[str, str, str]:
    partner = session.get(Partner, task.entity_id)
    if partner is None:
        return "skipped", "", "Контрагент удалён"

    # Ключевое правило: в 1С попадает только проверенный контрагент
    if not partner.kyc_ok:
        return (
            "skipped",
            "",
            f"Проверка KYC не пройдена (статус «{partner.kyc_status}») — выгрузка запрещена",
        )

    entity = settings.onec_entity("partners")
    preset = ONEC_PRESETS.get(settings.onec_preset, ONEC_PRESETS["accounting"])
    mapping = preset["partner_fields"]

    fields = {
        mapping["name"]: partner.name,
        mapping["inn"]: partner.inn,
    }
    if partner.full_name:
        fields[mapping["full_name"]] = partner.full_name
    if partner.kpp:
        fields[mapping["kpp"]] = partner.kpp

    created = False
    if partner.onec_ref:
        client.update(entity, partner.onec_ref, fields)
        ref = partner.onec_ref
    else:
        # Контрагент мог быть заведён в 1С раньше — ищем по ИНН, чтобы не задвоить
        existing = client.find_by_field(entity, mapping["inn"], partner.inn)
        if existing and existing.get("Ref_Key"):
            ref = _clean_ref(existing["Ref_Key"])
            client.update(entity, ref, fields)
        else:
            record = client.create(entity, fields)
            ref = _clean_ref(record.get("Ref_Key", ""))
            created = True

    if not ref:
        return "error", "", "1С не вернула Ref_Key созданного элемента"

    partner.onec_ref = ref
    partner.onec_synced_at = dt.datetime.now()
    task.payload = json.dumps(fields, ensure_ascii=False)
    return "sent", ref, f"Контрагент {'создан' if created else 'обновлён'} в 1С"


def _push_product(session, client, settings, task) -> tuple[str, str, str]:
    product = session.get(Product, task.entity_id)
    if product is None:
        return "skipped", "", "Позиция удалена"

    entity = settings.onec_entity("products")
    preset = ONEC_PRESETS.get(settings.onec_preset, ONEC_PRESETS["accounting"])
    mapping = preset["product_fields"]

    fields = {
        mapping["name"]: product.display[:150],
        mapping["sku"]: product.sku,
    }

    if product.onec_ref:
        client.update(entity, product.onec_ref, fields)
        ref = product.onec_ref
    else:
        existing = client.find_by_field(entity, mapping["sku"], product.sku)
        if existing and existing.get("Ref_Key"):
            ref = _clean_ref(existing["Ref_Key"])
            client.update(entity, ref, fields)
        else:
            record = client.create(entity, fields)
            ref = _clean_ref(record.get("Ref_Key", ""))

    if not ref:
        return "error", "", "1С не вернула Ref_Key созданного элемента"

    product.onec_ref = ref
    product.onec_synced_at = dt.datetime.now()
    task.payload = json.dumps(fields, ensure_ascii=False)
    return "sent", ref, "Номенклатура выгружена в 1С"


# --------------------------------------------------------------------------
# Сверка остатков
# --------------------------------------------------------------------------


def compare_stock(session: Session) -> tuple[list[StockDiff], str]:
    """Сравнивает остатки CRM с остатками из регистра 1С.

    Возвращает список расхождений и пояснение. Ничего не меняет:
    решение о корректировке принимает человек.
    """
    settings = get_settings(session)
    client = get_client(session)

    if client.is_stub:
        return [], (
            "Подключение к 1С не настроено — сверять не с чем. "
            "Заполните адрес базы и служебного пользователя в настройках интеграций."
        )

    entity = (settings.onec_stock_entity or "").strip()
    if not entity:
        return [], "Не указан регистр остатков 1С в настройках интеграций."

    rows = client.read_all(entity)
    by_ref: dict[str, int] = {}
    for row in rows:
        ref = str(row.get("Номенклатура_Key") or row.get("Номенклатура") or "").strip()
        qty = row.get("КоличествоBalance") or row.get("Количество") or 0
        if ref:
            by_ref[ref] = by_ref.get(ref, 0) + int(float(qty))

    diffs: list[StockDiff] = []
    for product in session.scalars(select(Product).where(Product.is_active.is_(True))):
        crm_qty = stock_service.on_hand(session, product)
        onec_qty = by_ref.get(product.onec_ref, 0) if product.onec_ref else 0
        if crm_qty or onec_qty:
            diffs.append(StockDiff(product=product, crm_qty=crm_qty, onec_qty=onec_qty))

    diffs.sort(key=lambda d: abs(d.delta), reverse=True)
    note = (
        f"Прочитано строк регистра: {len(rows)}. "
        "Документы движения товара автоматически не создаются — "
        "расхождения проводит бухгалтер в 1С."
    )
    return diffs, note


def enqueue_all_products(session: Session) -> int:
    """Ставит в очередь всю активную номенклатуру."""
    count = 0
    for product in session.scalars(select(Product).where(Product.is_active.is_(True))):
        enqueue(session, "product", product.id)
        count += 1
    return count


def enqueue_checked_partners(session: Session) -> int:
    """Ставит в очередь всех контрагентов, прошедших проверку."""
    from app.models import KYC_ALLOWED_FOR_1C

    count = 0
    for partner in session.scalars(
        select(Partner).where(
            Partner.is_active.is_(True), Partner.kyc_status.in_(KYC_ALLOWED_FOR_1C)
        )
    ):
        enqueue(session, "partner", partner.id)
        count += 1
    return count


def _clean_ref(value) -> str:
    """Ref_Key приходит либо голым GUID, либо в обёртке guid'...'.

    Снимать обёртку через strip("guid'") нельзя: GUID состоит из шестнадцатеричных
    цифр, и ведущая «d» была бы срезана вместе с кавычкой.
    """
    text = str(value or "").strip()
    if text.lower().startswith("guid'") and text.endswith("'"):
        return text[5:-1]
    return text


def _http_message(exc: urllib.error.HTTPError) -> str:
    detail = ""
    try:
        body = exc.read().decode("utf-8", "replace")[:400]
        parsed = json.loads(body)
        detail = (
            parsed.get("odata.error", {}).get("message", {}).get("value")
            or parsed.get("message")
            or body
        )
    except Exception:  # noqa: BLE001 — тело ошибки может быть любым
        detail = ""

    hints = {
        401: "1С отклонила логин или пароль служебного пользователя.",
        403: "У пользователя нет прав на этот объект. Проверьте вкладку «Состав» "
             "в настройках стандартного интерфейса OData.",
        404: "Объект не найден — проверьте имя справочника и адрес базы.",
        429: "1С ограничила частоту запросов, попробуйте позже.",
    }
    base = hints.get(exc.code, f"1С вернула ошибку HTTP {exc.code}.")
    return f"{base} {detail}".strip()
