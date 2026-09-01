"""Проверка контрагентов через Контур.Фокус (API 3.0).

Как устроено
------------
Запрос к сервису — GET на `<base>/<метод>?inn=<ИНН>&key=<ключ>`; ответ всегда
приходит **массивом**, даже если запрашивали одну организацию. Мы вызываем три
метода и складываем их ответы в один словарь:

    req         реквизиты ЕГРЮЛ: статус, наименование, адрес, руководители
    briefReport светофор экспресс-отчёта (green / yellow / redStatements)
    analytics   маркеры с кодовыми именами: q#### количества, s#### суммы,
                m#### флаги, d#### даты

Расшифровка кодов аналитики выдаётся вместе с ключом доступа, поэтому правила
оценки живут в таблице KycRule и редактируются в интерфейсе: код здесь ничего
не знает о смысле конкретного маркера, он умеет только пройти по пути в ответе
и сравнить значение. Добавить новый стоп-фактор можно, не трогая приложение.

Пока ключа нет, работает заглушка: она отдаёт данные той же структуры, что и
боевой сервис, — интерфейс и правила можно проверять уже сейчас.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import IntegrationSettings, KycCheck, KycRule, Partner

TIMEOUT = 20
METHODS = ("req", "briefReport", "analytics")


class FocusError(Exception):
    """Сервис проверки недоступен или отказал в запросе."""


# --------------------------------------------------------------------------
# Результат проверки
# --------------------------------------------------------------------------


@dataclass
class Finding:
    code: str
    title: str
    level: str
    value: str = ""
    hint: str = ""


@dataclass
class Verdict:
    status: str = "passed"
    risk: str = "low"
    summary: str = ""
    findings: list[Finding] = field(default_factory=list)
    payload: dict = field(default_factory=dict)

    @property
    def critical(self) -> list[Finding]:
        return [f for f in self.findings if f.level == "critical"]

    @property
    def warnings(self) -> list[Finding]:
        return [f for f in self.findings if f.level == "warning"]


# --------------------------------------------------------------------------
# Клиенты
# --------------------------------------------------------------------------


class FocusClient:
    """Боевой клиент. Сетевые вызовы блокирующие — дёргать через threadpool."""

    is_stub = False

    def __init__(self, api_key: str, base_url: str = "https://focus-api.kontur.ru/api3"):
        if not api_key:
            raise FocusError("Не задан ключ доступа к Контур.Фокусу.")
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")

    def fetch(self, inn: str) -> dict:
        merged: dict[str, Any] = {}
        for method in METHODS:
            chunk = self._call(method, inn)
            if chunk:
                merged.update(chunk)
        if not merged:
            raise FocusError(f"Организация с ИНН {inn} в Контур.Фокусе не найдена.")
        return merged

    def _call(self, method: str, inn: str) -> dict:
        query = urllib.parse.urlencode({"inn": inn, "key": self.api_key})
        url = f"{self.base_url}/{method}?{query}"
        request = urllib.request.Request(url, headers={"Accept": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
                data = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise FocusError(_http_message(method, exc)) from exc
        except urllib.error.URLError as exc:
            raise FocusError(f"Нет связи с Контур.Фокусом: {exc.reason}") from exc
        except json.JSONDecodeError as exc:
            raise FocusError(f"Сервис вернул не-JSON в методе {method}.") from exc

        # Ответ — массив записей, по одной на запрошенный ИНН
        if isinstance(data, list):
            return data[0] if data else {}
        return data if isinstance(data, dict) else {}


class StubFocusClient:
    """Заглушка: правдоподобные данные той же структуры, что у боевого API.

    Результат детерминирован по ИНН — один и тот же контрагент всегда даёт
    один и тот же вердикт, поэтому на заглушке можно осмысленно тестировать.
    """

    is_stub = True

    def __init__(self, partner_name: str = ""):
        self.partner_name = partner_name

    def fetch(self, inn: str) -> dict:
        digest = hashlib.sha256(inn.encode()).hexdigest()
        bucket = int(digest[:2], 16) % 10  # 0..9

        # 0 — ликвидирована, 1 — красные записи, 2-3 — жёлтые, остальные чистые
        liquidated = bucket == 0
        red = bucket == 1
        yellow = bucket in (2, 3)

        name = self.partner_name or f"ООО «Контрагент {inn[-4:]}»"
        years = 1 + int(digest[2:4], 16) % 18
        registered = dt.date.today() - dt.timedelta(days=365 * years + 17)

        payload: dict[str, Any] = {
            "inn": inn,
            "ogrn": "1" + digest[:12].translate(str.maketrans("abcdef", "012345")),
            "focusHref": f"https://focus.kontur.ru/entity?query={inn}",
            "UL": {
                "kpp": inn[:4] + "01001" if len(inn) >= 4 else "",
                "opf": "Общества с ограниченной ответственностью",
                "legalName": {
                    "short": name,
                    "full": name.replace("ООО «", "Общество с ограниченной ответственностью «"),
                    "readable": name,
                },
                "legalAddress": {
                    "parsedAddressRF": {
                        "zipCode": "1" + digest[4:9].translate(str.maketrans("abcdef", "012345")),
                        "oneLineFormatOfAddress": "г. Москва, ул. Примерная, д. "
                        + str(1 + bucket),
                    },
                    "isInaccuracy": red,
                },
                "status": {
                    "statusString": "Ликвидировано" if liquidated else "Действующее",
                    "code": "701" if liquidated else "001",
                },
                "registrationDate": registered.isoformat(),
                "heads": [
                    {
                        "fio": "Иванов Иван Иванович",
                        "innfl": "77" + digest[9:19].translate(str.maketrans("abcdef", "012345")),
                        "position": "Генеральный директор",
                        "date": registered.isoformat(),
                    }
                ],
            },
            "briefReport": {
                "summary": {
                    "greenStatements": not (red or yellow or liquidated),
                    "yellowStatements": yellow,
                    "redStatements": red or liquidated,
                }
            },
            "analytics": {
                "isMSP": bucket > 2,
                "isRNP": bucket == 1,
                "q7022": 0 if bucket == 0 else 4 + bucket * 7,
                "q4002": 12 + bucket * 5,
                "s6003": 1000000 * (25 + bucket * 13),
                "e6014": "ABCDE"[min(4, bucket // 2)],
            },
            "_stub": True,
        }
        return payload


def get_client(session: Session, partner_name: str = ""):
    """Боевой клиент, если ключ задан; иначе заглушка."""
    settings = get_settings(session)
    if settings.focus_enabled and settings.focus_api_key.strip():
        return FocusClient(settings.focus_api_key.strip(), settings.focus_base_url)
    return StubFocusClient(partner_name)


def get_settings(session: Session) -> IntegrationSettings:
    settings = session.scalar(select(IntegrationSettings).limit(1))
    if settings is None:
        settings = IntegrationSettings()
        session.add(settings)
        session.flush()
    return settings


def _http_message(method: str, exc: urllib.error.HTTPError) -> str:
    """Понятный текст вместо голого кода ответа."""
    hints = {
        400: "Некорректный запрос — проверьте ИНН.",
        401: "Ключ доступа к Контур.Фокусу не принят.",
        403: "Метод недоступен на вашем тарифе Фокуса.",
        404: "Метод не найден — проверьте адрес API.",
        429: "Превышен лимит запросов к Фокусу, попробуйте позже.",
    }
    hint = hints.get(exc.code, f"Фокус вернул ошибку HTTP {exc.code}.")
    return f"{hint} (метод {method})"


# --------------------------------------------------------------------------
# Правила оценки
# --------------------------------------------------------------------------

DEFAULT_RULES = [
    # Правила, смысл которых не зависит от словаря маркеров
    dict(code="UL.status.code", title="Организация не в статусе «Действующее»",
         level="critical", condition="ne", threshold="001", sort_order=10,
         hint="Код 001 — действующее юрлицо. Любой другой код означает "
              "ликвидацию, реорганизацию или прекращение деятельности."),
    dict(code="IP.status.code", title="ИП прекратил деятельность",
         level="critical", condition="ne", threshold="001", sort_order=11,
         hint="Проверяется только для индивидуальных предпринимателей."),
    dict(code="briefReport.summary.redStatements", title="Экспресс-отчёт: красные записи",
         level="critical", condition="truthy", sort_order=20,
         hint="Фокус нашёл существенные негативные факты: банкротство, "
              "исполнительные производства, недостоверные сведения."),
    dict(code="briefReport.summary.yellowStatements", title="Экспресс-отчёт: жёлтые записи",
         level="warning", condition="truthy", sort_order=21,
         hint="Факты, требующие внимания, но не запрещающие работу."),
    dict(code="analytics.isRNP", title="В реестре недобросовестных поставщиков",
         level="critical", condition="truthy", sort_order=30,
         hint="РНП ФАС — контрагент нарушал госконтракты."),
    dict(code="analytics.isMSP", title="Субъект малого и среднего предпринимательства",
         level="info", condition="truthy", sort_order=90,
         hint="Справочно: влияет на условия работы и отсрочки."),
    # Правила по кодам аналитики: смысл кодов приходит вместе с ключом,
    # поэтому они выключены — включите после сверки со словарём маркеров.
    dict(code="analytics.q7022", title="Среднесписочная численность ниже порога",
         level="warning", condition="lt", threshold="2", sort_order=40,
         is_active=False,
         hint="Код q7022 — среднесписочная численность работников. "
              "Сверьте код со словарём маркеров вашего тарифа перед включением."),
    dict(code="analytics.e6014", title="Низкая оценка финансового состояния",
         level="warning", condition="in", threshold="D,E", sort_order=41,
         is_active=False,
         hint="Буквенная оценка финансового состояния. Сверьте шкалу "
              "со словарём маркеров перед включением."),
]


def seed_rules(session: Session) -> int:
    """Заводит правила по умолчанию, не трогая уже настроенные."""
    created = 0
    for spec in DEFAULT_RULES:
        exists = session.scalar(select(KycRule).where(KycRule.code == spec["code"]))
        if exists is not None:
            continue
        session.add(KycRule(**spec))
        created += 1
    session.flush()
    return created


def dig(payload: dict, path: str):
    """Значение по пути «UL.status.code». Поддерживает индексы списков."""
    current: Any = payload
    for part in path.split("."):
        if isinstance(current, list):
            if not part.isdigit() or int(part) >= len(current):
                return None
            current = current[int(part)]
        elif isinstance(current, dict):
            if part not in current:
                return None
            current = current[part]
        else:
            return None
    return current


def matches(value, condition: str, threshold: str) -> bool:
    """Сработало ли правило. Отсутствующее значение не срабатывает никогда."""
    if value is None:
        return False

    if condition == "truthy":
        return bool(value)
    if condition == "falsy":
        return not bool(value)
    if condition == "exists":
        return True
    if condition == "eq":
        return str(value).strip().lower() == threshold.strip().lower()
    if condition == "ne":
        return str(value).strip().lower() != threshold.strip().lower()
    if condition == "in":
        options = {p.strip().lower() for p in threshold.split(",") if p.strip()}
        return str(value).strip().lower() in options
    if condition in ("gt", "lt"):
        try:
            left, right = float(value), float(threshold)
        except (TypeError, ValueError):
            return False
        return left > right if condition == "gt" else left < right
    return False


def find_inaccuracy(payload: dict) -> bool:
    """Есть ли где-нибудь в ответе отметка о недостоверности сведений ЕГРЮЛ."""
    stack: list[Any] = [payload]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            if node.get("isInaccuracy"):
                return True
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return False


def evaluate(session: Session, payload: dict) -> Verdict:
    """Прогоняет ответ сервиса через правила и выносит вердикт."""
    verdict = Verdict(payload=payload)

    rules = list(
        session.scalars(
            select(KycRule).where(KycRule.is_active.is_(True)).order_by(KycRule.sort_order)
        )
    )
    for rule in rules:
        value = dig(payload, rule.code)
        if matches(value, rule.condition, rule.threshold):
            verdict.findings.append(
                Finding(
                    code=rule.code,
                    title=rule.title,
                    level=rule.level,
                    value=_readable(value),
                    hint=rule.hint,
                )
            )

    # Встроенная проверка: признак недостоверности может стоять на адресе,
    # руководителе или учредителе — путь заранее неизвестен, поэтому ищем везде.
    if find_inaccuracy(payload):
        verdict.findings.append(
            Finding(
                code="egr.isInaccuracy",
                title="В ЕГРЮЛ есть отметка о недостоверности сведений",
                level="critical",
                value="да",
                hint="Налоговая признала недостоверными сведения об адресе, "
                     "руководителе, учредителях или управляющей компании.",
            )
        )

    if verdict.critical:
        verdict.status, verdict.risk = "rejected", "high"
    elif verdict.warnings:
        verdict.status, verdict.risk = "warning", "medium"
    else:
        verdict.status, verdict.risk = "passed", "low"

    verdict.summary = _summarize(verdict, payload)
    return verdict


def _summarize(verdict: Verdict, payload: dict) -> str:
    name = (
        dig(payload, "UL.legalName.short")
        or dig(payload, "IP.fio")
        or dig(payload, "UL.legalName.full")
        or "контрагент"
    )
    status = dig(payload, "UL.status.statusString") or dig(payload, "IP.status.statusString") or "—"
    if verdict.status == "rejected":
        reasons = ", ".join(f.title.lower() for f in verdict.critical)
        return f"{name}: работа не рекомендована — {reasons}."
    if verdict.status == "warning":
        reasons = ", ".join(f.title.lower() for f in verdict.warnings)
        return f"{name}: можно работать с осторожностью — {reasons}."
    return f"{name}: статус «{status}», стоп-факторов не найдено."


def _readable(value) -> str:
    if isinstance(value, bool):
        return "да" if value else "нет"
    if isinstance(value, (int, float)):
        return str(value)
    return str(value)[:200]


# --------------------------------------------------------------------------
# Проверка контрагента целиком
# --------------------------------------------------------------------------


def normalize_inn(raw: str) -> str:
    return "".join(ch for ch in str(raw or "") if ch.isdigit())


def inn_is_valid(inn: str) -> bool:
    """Проверка контрольных цифр ИНН — отсеивает опечатки до обращения к API."""
    if len(inn) == 10:
        weights = [2, 4, 10, 3, 5, 9, 4, 6, 8]
        control = sum(w * int(d) for w, d in zip(weights, inn)) % 11 % 10
        return control == int(inn[9])
    if len(inn) == 12:
        w1 = [7, 2, 4, 10, 3, 5, 9, 4, 6, 8]
        w2 = [3, 7, 2, 4, 10, 3, 5, 9, 4, 6, 8]
        c1 = sum(w * int(d) for w, d in zip(w1, inn)) % 11 % 10
        c2 = sum(w * int(d) for w, d in zip(w2, inn)) % 11 % 10
        return c1 == int(inn[10]) and c2 == int(inn[11])
    return False


def check_partner(session: Session, partner: Partner, operator: str = "") -> KycCheck:
    """Проверяет контрагента и сохраняет результат. Сетевой вызов внутри."""
    inn = normalize_inn(partner.inn)
    if not inn:
        raise FocusError("У контрагента не заполнен ИНН.")
    if not inn_is_valid(inn):
        raise FocusError(f"ИНН {inn} не проходит проверку контрольных цифр.")

    client = get_client(session, partner.name)
    check = KycCheck(
        partner_id=partner.id,
        inn=inn,
        provider="focus",
        is_stub=client.is_stub,
        operator=operator,
    )

    try:
        payload = client.fetch(inn)
    except FocusError as exc:
        check.status = "error"
        check.risk = ""
        check.error = str(exc)
        check.summary = f"Проверка не выполнена: {exc}"
        session.add(check)
        partner.kyc_status = "error"
        partner.kyc_checked_at = dt.datetime.now()
        partner.kyc_summary = check.summary
        session.flush()
        return check

    verdict = evaluate(session, payload)
    check.status = verdict.status
    check.risk = verdict.risk
    check.summary = verdict.summary
    check.findings = json.dumps(
        [f.__dict__ for f in verdict.findings], ensure_ascii=False
    )
    check.payload = json.dumps(payload, ensure_ascii=False)
    session.add(check)

    partner.kyc_status = verdict.status
    partner.kyc_risk = verdict.risk
    partner.kyc_checked_at = dt.datetime.now()
    partner.kyc_summary = verdict.summary
    partner.focus_href = payload.get("focusHref", "") or partner.focus_href
    _apply_registry_data(partner, payload)

    session.flush()
    return check


def _apply_registry_data(partner: Partner, payload: dict) -> None:
    """Подтягивает реквизиты из ЕГРЮЛ в карточку — вручную их не набирают."""
    entity = payload.get("UL") or payload.get("IP") or {}

    partner.ogrn = payload.get("ogrn", "") or partner.ogrn
    partner.kpp = entity.get("kpp", "") or partner.kpp
    partner.ogrn_status = (entity.get("status") or {}).get("statusString", "") or partner.ogrn_status

    full_name = dig(payload, "UL.legalName.full") or dig(payload, "IP.fio")
    if full_name:
        partner.full_name = full_name

    address = dig(payload, "UL.legalAddress.parsedAddressRF.oneLineFormatOfAddress")
    if address:
        partner.legal_address = address

    heads = entity.get("heads") or []
    if heads:
        head = heads[0]
        position = head.get("position", "Руководитель")
        partner.director = f"{head.get('fio', '')} ({position})".strip()

    registered = entity.get("registrationDate")
    if registered:
        try:
            partner.registration_date = dt.date.fromisoformat(registered)
        except ValueError:
            pass


def load_findings(check: KycCheck) -> list[dict]:
    try:
        return json.loads(check.findings)
    except (ValueError, TypeError):
        return []


def load_payload(check: KycCheck) -> dict:
    try:
        return json.loads(check.payload)
    except (ValueError, TypeError):
        return {}


def needs_recheck(session: Session, partner: Partner) -> bool:
    """Не устарела ли проверка по настроенному сроку."""
    if partner.kyc_status in ("not_checked", "error"):
        return True
    if partner.kyc_checked_at is None:
        return True
    days = get_settings(session).focus_recheck_days or 180
    return (dt.datetime.now() - partner.kyc_checked_at).days >= days
