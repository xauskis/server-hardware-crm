"""Самопроверка приложения: обход страниц и сквозной бизнес-цикл.

Запускать против ЗАПУЩЕННОГО сервера на тестовой базе — скрипт создаёт
номенклатуру, склад, сделки и движения, поэтому на рабочую базу его
натравливать нельзя. Проще всего использовать test.bat в корне проекта.

    python tests/selfcheck.py --url http://127.0.0.1:8013

Зависимостей нет, только стандартная библиотека.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

TODAY = dt.date.today().isoformat()

failures: list[tuple[str, str]] = []
checks = 0
BASE = "http://127.0.0.1:8013"


# --------------------------------------------------------------------------
# Инфраструктура проверок
# --------------------------------------------------------------------------


def request(path: str, data=None) -> tuple[str, str]:
    url = BASE + urllib.parse.quote(path, safe="/?=&")
    body = urllib.parse.urlencode(data, doseq=True).encode() if data is not None else None
    req = urllib.request.Request(url, data=body, method="POST" if data is not None else "GET")
    if body:
        req.add_header("Content-Type", "application/x-www-form-urlencoded")
    with urllib.request.urlopen(req, timeout=40) as response:
        text = response.read().decode("utf-8", "replace")
        # Неразрывные пробелы в суммах мешают сравнивать строки
        return response.geturl(), text.replace(" ", " ")


def flash(url: str) -> tuple[str, str]:
    params = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    if "ok" in params:
        return "ok", params["ok"][0]
    if "err" in params:
        return "err", params["err"][0]
    return "none", ""


def check(label: str, condition, detail: str = "") -> None:
    global checks
    checks += 1
    if condition:
        print(f"  ok   {label}")
    else:
        print(f"  FAIL {label}  {detail}")
        failures.append((label, detail))


def expect_ok(label: str, url: str, must_contain: str = "") -> str:
    kind, text = flash(url)
    check(label, kind == "ok" and must_contain in text, f"[{kind}] {text}")
    return text


def expect_err(label: str, url: str, must_contain: str = "") -> str:
    kind, text = flash(url)
    check(label, kind == "err" and must_contain.lower() in text.lower(), f"[{kind}] {text}")
    return text


def entity_id(url: str, label: str = "") -> int:
    tail = urllib.parse.urlparse(url).path.rsplit("/", 1)[1]
    if not tail.isdigit():
        kind, text = flash(url)
        raise AssertionError(f"{label}: ожидался id в адресе, получено {url!r} [{kind}] {text}")
    return int(tail)


def options_of(html: str, select_name: str) -> dict[int, str]:
    """Разбирает конкретный <select> — на странице их несколько."""
    block = re.search(rf'<select name="{select_name}"[^>]*>(.*?)</select>', html, re.S)
    if not block:
        return {}
    pairs = re.findall(r'<option value="(\d+)"[^>]*>([^<]*)</option>', block.group(1))
    return {int(value): text.strip() for value, text in pairs}


# --------------------------------------------------------------------------
# 1. Все страницы отвечают
# --------------------------------------------------------------------------

PAGES = [
    "/", "/healthz", "/static/css/app.css", "/static/js/app.js",
    "/deals", "/deals/board", "/deals/new", "/deals/1",
    "/documents", "/documents?type=invoice", "/documents/1",
    "/partners", "/partners?kind=supplier", "/partners/new", "/partners/1", "/partners/1/edit",
    "/stock", "/stock?zero=1", "/stock?warehouse=1", "/stock/units",
    "/stock/units/1", "/stock/moves", "/stock/receive", "/stock/writeoff",
    "/stock/transfer", "/stock/inventory", "/stock/inventory?warehouse=1", "/stock/export",
    "/assembly", "/assembly/new", "/assembly/1",
    "/purchases", "/purchases?status=open", "/purchases/new", "/purchases/1",
    "/purchases/receipts", "/purchases/receipts/new", "/purchases/receipts/1",
    "/catalog", "/catalog?q=xeon", "/catalog/new", "/catalog/refs", "/catalog/1", "/catalog/1/edit",
    "/reports", "/reports/margin", "/reports/dead-stock", "/reports/export",
    "/settings",
    "/kyc", "/kyc/rules",
    "/integrations", "/integrations/queue", "/integrations/stock",
    "/marketing", "/marketing/news", "/marketing/articles", "/marketing/suggestions",
    "/marketing/new?kind=news", "/marketing/new?kind=article",
    "/feed/news.json", "/feed/articles.json", "/feed/all.json", "/feed/rss.xml",
    "/no-such-page",
]


def check_pages() -> None:
    print("\n=== Страницы ===")
    for path in PAGES:
        expected = 404 if path == "/no-such-page" else 200
        try:
            with urllib.request.urlopen(BASE + urllib.parse.quote(path, safe="/?=&"), timeout=40) as r:
                status, body = r.status, r.read()
        except urllib.error.HTTPError as exc:
            status, body = exc.code, exc.read()

        text = body.decode("utf-8", "replace") if b"<" in body[:200] else ""
        broken = next((m for m in ("Undefined", "Traceback", "jinja2.exceptions") if m in text), "")
        check(f"{path}", status == expected and not broken,
              f"статус {status}, ожидался {expected}{'; в шаблоне: ' + broken if broken else ''}")


# --------------------------------------------------------------------------
# 2. Сквозной бизнес-цикл
# --------------------------------------------------------------------------


def check_flow() -> None:
    print("\n=== Справочники ===")
    url, _ = request("/catalog/refs/warehouse",
                     {"code": "ТЕСТ", "name": "Тестовый склад", "is_active": "1"})
    expect_ok("создан склад", url, "Тестовый склад")
    url, _ = request("/catalog/refs/category",
                     {"name": "Тест-серверы", "is_assemblable": "1", "serial_by_default": "1"})
    expect_ok("создана категория", url)
    url, _ = request("/catalog/refs/manufacturer", {"name": "ТестБренд"})
    expect_ok("создан производитель", url)
    url, _ = request("/catalog/refs/category", {"name": "Тест-серверы"})
    expect_err("дубль категории отклонён", url, "уже есть")

    _, html = request("/stock")
    warehouses = options_of(html, "warehouse")
    warehouse_id = next((k for k, v in warehouses.items() if "Тестовый" in v), None)
    main_id = next((k for k, v in warehouses.items() if "Основной" in v), None)
    check("склад найден в фильтрах", warehouse_id is not None, str(warehouses))

    print("\n=== Номенклатура ===")
    url, _ = request("/catalog/new", {
        "name": "Тестовый сервер в сборе", "sku": "T-SRV", "track_serial": "1",
        "unit": "шт", "sale_price": "500000", "min_stock": "1",
    })
    expect_ok("создана позиция-сервер", url)
    srv_id = entity_id(url, "позиция-сервер")

    url, _ = request("/catalog/new", {
        "name": "Тестовый CPU", "sku": "T-CPU", "track_serial": "1",
        "unit": "шт", "sale_price": "100000",
    })
    cpu_id = entity_id(url, "позиция-CPU")
    expect_ok("создана позиция-CPU", url)

    url, _ = request("/catalog/new", {"name": "Тестовый кабель", "sku": "T-CBL",
                                      "unit": "шт", "sale_price": "1000"})
    cbl_id = entity_id(url, "позиция-кабель")
    expect_ok("создана позиция без S/N", url)

    url, _ = request("/catalog/new", {"name": "Дубль", "sku": "T-CPU"})
    expect_err("дубль артикула отклонён", url, "занят")

    print("\n=== Приход ===")
    url, _ = request("/stock/receive", {
        "product_id": cpu_id, "warehouse_id": warehouse_id, "qty": "3", "cost": "60000",
        "condition": "new", "warranty_months": "12", "date": TODAY,
        "serials": "TCPU-1\nTCPU-2\nTCPU-3", "comment": "тест",
    })
    expect_ok("оприходовано 3 CPU по S/N", url, "Оприходовано 3")

    url, _ = request("/stock/receive", {
        "product_id": cpu_id, "warehouse_id": warehouse_id, "qty": "2",
        "cost": "60000", "date": TODAY, "serials": "TCPU-9",
    })
    expect_err("несовпадение числа S/N отклонено", url, "нужно 2 S/N")

    url, _ = request("/stock/receive", {
        "product_id": cpu_id, "warehouse_id": warehouse_id, "qty": "1",
        "cost": "60000", "date": TODAY, "serials": "TCPU-1",
    })
    expect_err("дубль S/N отклонён", url, "уже заведён")

    url, _ = request("/stock/receive", {
        "product_id": cbl_id, "warehouse_id": warehouse_id, "qty": "10",
        "cost": "500", "date": TODAY,
    })
    expect_ok("оприходовано 10 кабелей количественно", url, "Оприходовано 10")

    _, html = request(f"/catalog/{cpu_id}")
    check("S/N видны в карточке", "TCPU-1" in html and "TCPU-2" in html)

    print("\n=== Сборка сервера ===")
    url, _ = request("/assembly/new", {
        "result_product_id": srv_id, "result_serial": "T-BUILD-1",
        "result_condition": "refurb", "warehouse_id": warehouse_id,
        "date": TODAY, "labor_cost": "5000",
        "item_product_id": [cpu_id, cpu_id, cbl_id],
        "item_serial": ["TCPU-1", "TCPU-2", ""],
        "item_qty": ["1", "1", "2"],
    })
    expect_ok("черновик сборки создан", url, "создана")
    asm_id = entity_id(url, "сборка")

    url, _ = request(f"/assembly/{asm_id}/build", {})
    text = expect_ok("сервер собран", url, "T-BUILD-1")
    check("себестоимость = 2×60000 + 2×500 + 5000 = 126000",
          "126000" in text.replace(" ", ""), text)

    _, html = request("/stock/units?status=in_assembly")
    check("компоненты помечены «в составе сборки»", "TCPU-1" in html and "TCPU-2" in html)

    url, _ = request(f"/assembly/{asm_id}/build", {})
    expect_err("повторная сборка отклонена", url, "уже в статусе")

    print("\n=== Сделка: резерв и отгрузка ===")
    url, _ = request("/partners/new", {"name": "ООО Тест-Клиент", "kind": "client",
                                       "inn": "7700000001"})
    expect_ok("создан клиент", url)
    partner_id = entity_id(url, "клиент")

    url, _ = request("/deals/new", {
        "partner_id": partner_id, "title": "Тестовая поставка", "stage": "new",
        "manager": "Тест", "warehouse_id": warehouse_id,
        "item_product_id": [srv_id, cbl_id], "item_qty": ["1", "4"],
        "item_price": ["500000", "1000"], "item_discount": ["10", "0"],
    })
    expect_ok("сделка создана", url, "создана")
    deal_id = entity_id(url, "сделка 1")

    _, html = request(f"/deals/{deal_id}")
    check("сумма = 500000×0.9 + 4×1000 = 454 000", "454 000" in html)

    url, _ = request(f"/deals/{deal_id}/reserve", {})
    expect_ok("товар зарезервирован", url, "зарезервирован")

    _, html = request("/stock/units?status=reserved")
    check("собранный сервер в резерве", "T-BUILD-1" in html)

    url, _ = request("/stock/writeoff", {
        "product_id": srv_id, "warehouse_id": warehouse_id,
        "serials": "T-BUILD-1", "comment": "попытка", "date": TODAY,
    })
    expect_err("зарезервированное нельзя списать", url, "недоступен")

    url, _ = request("/deals/new", {
        "partner_id": partner_id, "title": "Конкурирующая", "stage": "new",
        "warehouse_id": warehouse_id,
        "item_product_id": [srv_id], "item_qty": ["1"], "item_price": ["500000"],
    })
    deal2_id = entity_id(url, "сделка 2")
    url, _ = request(f"/deals/{deal2_id}/reserve", {})
    expect_err("двойной резерв отклонён", url, "не хватает остатка")

    url, _ = request(f"/deals/{deal_id}/ship", {})
    expect_ok("сделка отгружена", url, "Отгружено")

    _, html = request(f"/deals/{deal_id}")
    check("отгруженная сделка показывает S/N", "T-BUILD-1" in html)

    url, _ = request(f"/deals/{deal_id}/ship", {})
    expect_err("повторная отгрузка отклонена", url, "уже отгружена")

    print("\n=== Документы ===")
    for doc_type, label, needs_serial in [
        ("quote", "КП", False), ("invoice", "Счёт", False),
        ("upd", "УПД", True), ("warranty", "Гарантийный талон", True),
    ]:
        url, _ = request("/documents/create", {"deal_id": deal_id, "doc_type": doc_type})
        expect_ok(f"сформирован: {label}", url)
        doc_id = entity_id(url, label)
        _, html = request(f"/documents/{doc_id}")
        check(f"{label} рендерится", "paper" in html and "ООО Тест-Клиент" in html)
        if needs_serial:
            check(f"{label} содержит серийный номер", "T-BUILD-1" in html)
        if doc_type == "invoice":
            check("сумма прописью присутствует", "рубл" in html and "етыреста" in html)

    url, _ = request("/documents/create", {"deal_id": deal2_id, "doc_type": "upd"})
    expect_err("УПД до отгрузки отклонён", url, "после отгрузки")

    print("\n=== Разборка ===")
    url, _ = request(f"/assembly/{asm_id}/disassemble", {})
    expect_err("проданный сервер не разобрать", url, "sold")

    url, _ = request("/stock/receive", {
        "product_id": cpu_id, "warehouse_id": warehouse_id, "qty": "2",
        "cost": "70000", "date": TODAY, "serials": "TCPU-20\nTCPU-21",
    })
    expect_ok("оприходованы CPU под вторую сборку", url)

    url, _ = request("/assembly/new", {
        "result_product_id": srv_id, "result_serial": "T-BUILD-2",
        "result_condition": "refurb", "warehouse_id": warehouse_id,
        "date": TODAY, "labor_cost": "0",
        "item_product_id": [cpu_id, cpu_id],
        "item_serial": ["TCPU-20", "TCPU-21"], "item_qty": ["1", "1"],
    })
    asm2_id = entity_id(url, "сборка 2")
    url, _ = request(f"/assembly/{asm2_id}/build", {})
    expect_ok("вторая сборка собрана", url, "T-BUILD-2")

    url, _ = request(f"/assembly/{asm2_id}/disassemble", {})
    expect_ok("сборка разобрана", url, "разобран")

    _, html = request("/stock/units?status=in_stock")
    check("TCPU-20 снова свободен", "TCPU-20" in html)
    check("TCPU-21 снова свободен", "TCPU-21" in html)
    _, html = request("/stock/units?status=written_off")
    check("разобранный сервер списан", "T-BUILD-2" in html)

    url, _ = request(f"/assembly/{asm2_id}/disassemble", {})
    expect_err("повторная разборка отклонена", url, "только собранный")

    print("\n=== Закупки ===")
    url, _ = request("/partners/new", {"name": "ООО Тест-Поставщик", "kind": "supplier"})
    supplier_id = entity_id(url, "поставщик")
    expect_ok("создан поставщик", url)

    url, _ = request("/purchases/new", {
        "supplier_id": supplier_id, "warehouse_id": warehouse_id, "date": TODAY,
        "expected_date": TODAY, "status": "sent",
        "item_product_id": [cpu_id, cbl_id], "item_qty": ["2", "5"],
        "item_price": ["58000", "480"],
    })
    expect_ok("заказ поставщику создан", url, "создан")
    po_id = entity_id(url, "заказ")

    url, _ = request(f"/purchases/{po_id}/receive", {
        "warehouse_id": warehouse_id, "date": TODAY, "note": "накладная 1",
        "item_product_id": [cpu_id, cbl_id], "item_qty": ["2", "5"],
        "item_price": ["58000", "480"], "item_condition": ["new", "new"],
        "item_warranty": ["24", "0"], "item_serials": ["TCPU-10\nTCPU-11", ""],
    })
    expect_ok("поступление проведено", url, "проведено")

    _, html = request(f"/purchases/{po_id}")
    check("заказ закрылся как полученный", "Получен" in html)
    _, html = request(f"/catalog/{cpu_id}")
    check("новые S/N на складе", "TCPU-10" in html and "TCPU-11" in html)

    print("\n=== Перемещение, списание, инвентаризация ===")
    url, _ = request("/stock/transfer", {
        "product_id": cpu_id, "from_warehouse_id": warehouse_id,
        "to_warehouse_id": main_id, "serials": "TCPU-10", "date": TODAY,
    })
    expect_ok("экземпляр перемещён", url, "Перемещено 1")

    url, _ = request("/stock/transfer", {
        "product_id": cpu_id, "from_warehouse_id": warehouse_id,
        "to_warehouse_id": main_id, "serials": "TCPU-10", "date": TODAY,
    })
    expect_err("повторное перемещение отклонено", url, "другом складе")

    url, _ = request("/stock/writeoff", {
        "product_id": cpu_id, "warehouse_id": warehouse_id,
        "serials": "TCPU-11", "comment": "брак", "date": TODAY,
    })
    expect_ok("экземпляр списан", url, "Списано 1")

    url, _ = request("/stock/inventory", {
        "warehouse_id": warehouse_id, "product_id": [cbl_id], "fact": ["7"],
    })
    expect_ok("инвентаризация проведена", url, "скорректировано")

    _, html = request(f"/catalog/{cbl_id}")
    check("остаток кабеля скорректирован до 7", ">7<" in html.replace(" ", ""))

    print("\n=== Защита от разрушающих действий ===")
    url, _ = request(f"/deals/{deal_id}/delete", {})
    expect_err("отгруженную сделку не удалить", url, "удалять нельзя")
    url, _ = request(f"/catalog/{cpu_id}/archive", {})
    expect_err("позицию с остатком не архивировать", url, "остатком")


# --------------------------------------------------------------------------
# 3. Проверка контрагентов, обмен с 1С, публикации
# --------------------------------------------------------------------------


def get_json(path: str):
    with urllib.request.urlopen(BASE + path, timeout=40) as response:
        return json.loads(response.read().decode("utf-8"))


def _valid_inn(prefix9: str) -> str:
    """Достраивает контрольную цифру, иначе проверка отсеет ИНН как опечатку."""
    weights = [2, 4, 10, 3, 5, 9, 4, 6, 8]
    return prefix9 + str(sum(w * int(d) for w, d in zip(weights, prefix9)) % 11 % 10)


def _stub_bucket(inn: str) -> int:
    """Повторяет логику заглушки Фокуса, чтобы подобрать нужный сценарий."""
    return int(hashlib.sha256(inn.encode()).hexdigest()[:2], 16) % 10


def _find_inn(buckets: set[int]) -> str:
    for number in range(100000000, 100200000):
        inn = _valid_inn(str(number))
        if _stub_bucket(inn) in buckets:
            return inn
    raise RuntimeError("не удалось подобрать ИНН под сценарий заглушки")


def check_integrations() -> None:
    print("\n=== Проверка контрагентов (KYC) ===")
    clean = _find_inn({4, 5, 6, 7, 8, 9})
    rejected = _find_inn({0})

    url, _ = request("/partners/new", {"name": "ООО Проверка-Чистый", "kind": "client", "inn": clean})
    good_id = entity_id(url, "чистый контрагент")
    url, _ = request("/partners/new", {"name": "ООО Проверка-Отказ", "kind": "client", "inn": rejected})
    bad_id = entity_id(url, "отклонённый контрагент")
    url, _ = request("/partners/new", {"name": "ООО Кривой ИНН", "kind": "client", "inn": "1234567890"})
    broken_id = entity_id(url, "кривой ИНН")

    url, _ = request(f"/kyc/check/{good_id}", {})
    expect_ok("чистый контрагент проходит проверку", url, "Проверка пройдена")

    url, _ = request(f"/kyc/check/{bad_id}", {})
    expect_ok("ликвидированный контрагент отклонён", url, "не рекомендована")

    url, _ = request(f"/kyc/check/{broken_id}", {})
    expect_err("ИНН с неверной контрольной цифрой отклонён", url, "контрольных цифр")

    _, html = request(f"/partners/{good_id}")
    check("реквизиты подтянулись из реестра", "Действующее" in html or "директор" in html.lower())

    url, _ = request("/kyc/rules", {
        "code": "analytics.q4002", "title": "Тестовое правило", "level": "warning",
        "condition": "lt", "threshold": "999999", "is_active": "1",
    })
    expect_ok("правило проверки добавлено", url, "сохранено")
    url, _ = request("/kyc/rules", {"code": "analytics.q4002", "title": "Дубль"})
    expect_err("дубль кода правила отклонён", url, "уже есть")

    print("\n=== Обмен с 1С ===")
    url, _ = request("/integrations/enqueue/partners", {})
    expect_ok("контрагенты поставлены в очередь", url, "поставлено")
    url, _ = request("/integrations/queue/process", {})
    check("очередь обработана", "Обработано" in flash(url)[1], flash(url)[1])

    _, html = request(f"/partners/{good_id}")
    check("проверенный контрагент выгружен в 1С", "в 1С" in html)
    _, html = request(f"/partners/{bad_id}")
    check("отклонённый контрагент в 1С не попал", "заблокирована проверкой" in html)

    url, _ = request("/integrations/enqueue/products", {})
    expect_ok("номенклатура поставлена в очередь", url, "поставлено")
    url, _ = request("/integrations/queue/process", {})
    check("номенклатура обработана", "Обработано" in flash(url)[1], flash(url)[1])

    print("\n=== Публикации ===")
    url, _ = request("/marketing/new", {
        "kind": "news", "title": "Тестовая новость о поставке",
        "body": "Пришли **серверы**.\n\n- позиция один\n- позиция два\n\n[каталог](https://example.ru)",
        "targets": ["site"],
    })
    news_id = entity_id(url, "новость")

    feed = get_json("/feed/news.json")
    check("черновик в фид не попадает",
          all("Тестовая новость" not in i["title"] for i in feed["items"]))

    url, _ = request(f"/marketing/{news_id}/publish", {})
    expect_ok("новость опубликована", url, "Опубликовано")

    feed = get_json("/feed/news.json")
    item = next((i for i in feed["items"] if i["title"].startswith("Тестовая новость")), None)
    check("новость появилась в фиде", item is not None)
    if item:
        check("разметка отрендерена", "<strong>серверы</strong>" in item["html"])
        check("список отрендерен", "<li>позиция один</li>" in item["html"])
        check("slug транслитерирован", re.fullmatch(r"[a-z0-9-]+", item["slug"]) is not None, item["slug"])

    future = (dt.datetime.now() + dt.timedelta(days=2)).strftime("%Y-%m-%dT%H:%M")
    past = (dt.datetime.now() - dt.timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M")
    url, _ = request("/marketing/new", {"kind": "news", "title": "Отложенная публикация",
                                        "body": "Текст", "targets": ["site"]})
    later_id = entity_id(url, "отложенная")
    url, _ = request(f"/marketing/{later_id}/schedule", {"publish_at": past})
    expect_err("время публикации в прошлом отклонено", url, "уже прошло")
    url, _ = request(f"/marketing/{later_id}/schedule", {"publish_at": future})
    expect_ok("публикация запланирована", url, "Запланировано")
    feed = get_json("/feed/news.json")
    check("запланированное в фид не отдаётся",
          all("Отложенная" not in i["title"] for i in feed["items"]))

    url, _ = request("/marketing/new", {
        "kind": "article", "title": "Тестовая аналитическая статья",
        "category": "Аналитика рынка", "tags": "тест, серверы",
        "body": "## Раздел\n\nТекст.\n\n> Цитата", "targets": ["site"],
    })
    article_id = entity_id(url, "статья")
    url, _ = request(f"/marketing/{article_id}/publish", {})
    expect_ok("статья опубликована", url, "Опубликовано")

    articles = get_json("/feed/articles.json")
    found = next((i for i in articles["items"] if i["title"].startswith("Тестовая аналит")), None)
    check("статья в своём фиде", found is not None)
    if found:
        check("теги отданы массивом", found["tags"] == ["тест", "серверы"], str(found["tags"]))
        check("цитата отрендерена", "<blockquote>" in found["html"])
        check("отдаётся отдельный материал",
              get_json(f"/feed/item/{found['slug']}.json")["title"] == found["title"])

    news = get_json("/feed/news.json")
    check("статья не смешалась с новостями",
          all("аналит" not in i["title"].lower() for i in news["items"]))

    print("\n=== Безопасность редактора ===")
    url, _ = request("/marketing/new", {
        "kind": "news", "title": "Экранирование разметки",
        "body": "<script>alert(1)</script>\n\n[клик](javascript:alert(2))\n\n"
                "<img src=x onerror=alert(3)>",
        "targets": ["site"],
    })
    xss_id = entity_id(url, "экранирование")
    request(f"/marketing/{xss_id}/publish", {})
    feed = get_json("/feed/news.json")
    xss = next((i for i in feed["items"] if i["title"] == "Экранирование разметки"), None)
    check("публикация с разметкой отдана", xss is not None)
    if xss:
        check("сырых html-тегов из текста не появилось",
              not re.search(r"<(script|img|iframe|svg|object|embed)\b", xss["html"], re.I),
              xss["html"][:160])
        check("javascript-ссылка обезврежена", "javascript:alert" not in xss["html"])

    with urllib.request.urlopen(BASE + "/feed/rss.xml", timeout=30) as response:
        rss = response.read().decode("utf-8")
    check("RSS отдаётся и корректно закрыт",
          rss.startswith("<?xml") and rss.rstrip().endswith("</rss>"))
    check("RSS содержит публикации", rss.count("<item>") >= 2, f"items={rss.count('<item>')}")


def main() -> int:
    global BASE
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8013",
                        help="адрес запущенного приложения")
    parser.add_argument("--pages-only", action="store_true",
                        help="только обход страниц, без записи в базу")
    args = parser.parse_args()
    BASE = args.url.rstrip("/")

    check_pages()
    if not args.pages_only:
        check_flow()
        check_integrations()

    print("\n" + "=" * 62)
    if failures:
        print(f"ПРОВАЛЕНО {len(failures)} из {checks} проверок:")
        for label, detail in failures:
            print(f"  · {label}: {detail}")
        return 1
    print(f"Все {checks} проверок пройдены.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
