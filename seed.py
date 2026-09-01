"""Демонстрационное наполнение базы: реальная номенклатура серверного железа.

Запуск:
    .venv\\Scripts\\python.exe seed.py          — наполнить пустую базу
    .venv\\Scripts\\python.exe seed.py --reset  — стереть всё и наполнить заново
"""

from __future__ import annotations

import datetime as dt
import sys
from decimal import Decimal

from sqlalchemy import select

from app.db import Base, SessionLocal, engine, init_db
from app.models import (
    Assembly,
    AssemblyComponent,
    Category,
    Company,
    Contact,
    Deal,
    DealItem,
    Manufacturer,
    Partner,
    Product,
    PurchaseOrder,
    PurchaseOrderItem,
    Receipt,
    ReceiptItem,
    Warehouse,
)
from app.services import assembly as assembly_service
from app.services import documents as doc_service
from app.services import purchase as purchase_service
from app.services import sales as sales_service
from app.services.numbering import next_number

TODAY = dt.date.today()


def D(value: str) -> Decimal:
    return Decimal(value)


def ago(days: int) -> dt.date:
    return TODAY - dt.timedelta(days=days)


# --------------------------------------------------------------------------
# Справочники
# --------------------------------------------------------------------------

CATEGORIES = [
    # (название, собирается ли из неё сервер, учёт по S/N, порядок)
    ("Серверы в сборе", True, True, 10),
    ("Шасси и платформы", False, True, 20),
    ("Процессоры", False, True, 30),
    ("Оперативная память", False, True, 40),
    ("Накопители", False, True, 50),
    ("RAID-контроллеры", False, True, 60),
    ("Сетевые адаптеры", False, True, 70),
    ("Блоки питания", False, True, 80),
    ("Комплектующие и расходники", False, False, 90),
]

MANUFACTURERS = [
    "Dell", "HPE", "Supermicro", "Lenovo", "Intel",
    "Samsung", "Kingston", "Seagate", "Broadcom", "NVIDIA",
]

# sku, название, категория, производитель, part number, форм-фактор,
# характеристики, по S/N, мин. остаток, цена продажи
PRODUCTS = [
    ("SRV-R740", "Сервер PowerEdge R740 (конфигурация)", "Серверы в сборе", "Dell", "R740-CFG", "2U",
     "Собирается под заказ: 2× CPU, до 24 планок DDR4, 8×2.5\" SFF", True, 0, "690000.00"),
    ("SRV-DL380G10", "Сервер ProLiant DL380 Gen10 (конфигурация)", "Серверы в сборе", "HPE", "DL380-CFG", "2U",
     "Собирается под заказ: 2× CPU, 24 слота DDR4, 8×2.5\" SFF", True, 0, "640000.00"),

    ("CHS-R740-8SFF", "Шасси PowerEdge R740 8SFF", "Шасси и платформы", "Dell", "210-AKZR", "2U",
     "Backplane 8×2.5\", iDRAC9 Enterprise, без CPU/RAM/дисков", True, 2, "185000.00"),
    ("CHS-R640-10SFF", "Шасси PowerEdge R640 10SFF", "Шасси и платформы", "Dell", "210-AKWU", "1U",
     "Backplane 10×2.5\", iDRAC9 Express", True, 1, "168000.00"),
    ("CHS-DL380G10", "Шасси ProLiant DL380 Gen10 8SFF", "Шасси и платформы", "HPE", "868703-B21", "2U",
     "iLO5, 8×2.5\" SFF, без CPU/RAM", True, 1, "172000.00"),
    ("CHS-SYS6029P", "Платформа SYS-6029P-TRT", "Шасси и платформы", "Supermicro", "SYS-6029P-TRT", "2U",
     "X11DPi-NT, 2× 10GbE RJ45, 8×3.5\"", True, 0, "158000.00"),

    ("CPU-6248R", "Xeon Gold 6248R 3.0 GHz 24C", "Процессоры", "Intel", "SRGZG", "",
     "24 ядра / 48 потоков, 35.75 МБ кэш, 205 Вт, LGA3647", True, 4, "148000.00"),
    ("CPU-5218", "Xeon Gold 5218 2.3 GHz 16C", "Процессоры", "Intel", "SRF8T", "",
     "16 ядер / 32 потока, 22 МБ кэш, 125 Вт, LGA3647", True, 4, "72000.00"),
    ("CPU-4210R", "Xeon Silver 4210R 2.4 GHz 10C", "Процессоры", "Intel", "SRG24", "",
     "10 ядер / 20 потоков, 13.75 МБ кэш, 100 Вт, LGA3647", True, 6, "39000.00"),

    ("RAM-32G-2933", "32 ГБ DDR4-2933 ECC RDIMM", "Оперативная память", "Samsung", "M393A4K40CB2-CVF", "",
     "Registered ECC, 2Rx4, 1.2 В", True, 8, "18500.00"),
    ("RAM-64G-3200", "64 ГБ DDR4-3200 ECC RDIMM", "Оперативная память", "Samsung", "M393A8G40AB2-CWE", "",
     "Registered ECC, 2Rx4, 1.2 В", True, 4, "36000.00"),
    ("RAM-16G-2666", "16 ГБ DDR4-2666 ECC RDIMM", "Оперативная память", "Kingston", "KSM26RS8/16MEI", "",
     "Registered ECC, 1Rx8", True, 8, "9200.00"),

    ("HDD-8T-SAS", "Exos 7E8 8 ТБ SAS 12Gb 7.2K", "Накопители", "Seagate", "ST8000NM0075", "3.5\"",
     "512e, 256 МБ кэш, MTBF 2 млн ч", True, 6, "42000.00"),
    ("SSD-1920-SAS", "PM1643a 1.92 ТБ SAS SSD", "Накопители", "Samsung", "MZILT1T9HBJR", "2.5\"",
     "12 Гбит/с, 1 DWPD, чтение 2100 МБ/с", True, 4, "78000.00"),
    ("SSD-960-SATA", "D3-S4610 960 ГБ SATA SSD", "Накопители", "Intel", "SSDSC2KG960G8", "2.5\"",
     "6 Гбит/с, 3 DWPD, 3D TLC", True, 6, "31000.00"),

    ("RAID-H730P", "PERC H730P Mini 2 ГБ NV", "RAID-контроллеры", "Dell", "405-AAMY", "",
     "SAS 12 Гбит/с, RAID 0/1/5/6/10/50/60, кэш 2 ГБ с защитой", True, 2, "34000.00"),
    ("RAID-9361-8I", "MegaRAID 9361-8i 1 ГБ", "RAID-контроллеры", "Broadcom", "05-25420-08", "",
     "8 портов SAS3, PCIe 3.0 x8", True, 1, "29000.00"),

    ("NET-X710DA2", "X710-DA2 2×10GbE SFP+", "Сетевые адаптеры", "Intel", "X710DA2", "",
     "PCIe 3.0 x8, low profile", True, 2, "27000.00"),
    ("NET-CX4LX", "ConnectX-4 Lx 2×25GbE SFP28", "Сетевые адаптеры", "NVIDIA", "MCX4121A-ACAT", "",
     "PCIe 3.0 x8, RoCE v2", True, 2, "44000.00"),

    ("PSU-750-DELL", "Блок питания 750 Вт Platinum", "Блоки питания", "Dell", "0Y26KX", "",
     "Hot-plug, 80 PLUS Platinum", True, 4, "14500.00"),
    ("PSU-800-HPE", "Блок питания 800 Вт Flex Slot", "Блоки питания", "HPE", "720479-B21", "",
     "Hot-plug, 80 PLUS Platinum", True, 2, "16000.00"),

    ("ACC-RAILS-2U", "Салазки ReadyRails 2U", "Комплектующие и расходники", "Dell", "770-BBBQ", "2U",
     "Комплект направляющих для монтажа в стойку", False, 4, "6800.00"),
    ("ACC-DAC-3M", "Кабель DAC SFP+ 10G, 3 м", "Комплектующие и расходники", "Intel", "XDACBL3M", "",
     "Пассивный медный кабель прямого подключения", False, 10, "3400.00"),
    ("ACC-PWR-C13", "Кабель питания C13-C14, 1.8 м", "Комплектующие и расходники", "Dell", "450-AAGL", "",
     "10 А, 250 В", False, 20, "650.00"),
    ("ACC-BLANK-25", "Заглушка отсека 2.5\"", "Комплектующие и расходники", "Dell", "TX9C1", "",
     "Пластиковая заглушка для незанятого слота", False, 16, "480.00"),
]

WAREHOUSES = [
    ("ОСН", "Основной склад", "Москва, ул. Складская, 12, корп. 3"),
    ("СЕРВ", "Сервис и сборка", "Москва, ул. Складская, 12, корп. 1"),
]

# ИНН подобраны так, чтобы проходить проверку контрольной цифры: иначе
# KYC отсеет их как опечатку ещё до обращения к сервису.
PARTNERS = [
    ("ООО «Дата-Центр Норд»", "Общество с ограниченной ответственностью «Дата-Центр Норд»",
     "client", "7734567893", "773401001", "г. Москва, Ленинградское ш., 39, стр. 6",
     "+7 495 120-45-67", "procurement@dc-nord.ru",
     [("Смирнов Пётр", "Руководитель инфраструктуры", "+7 916 220-11-04", "smirnov@dc-nord.ru")]),
    ("АО «Промтех-Инжиниринг»", "Акционерное общество «Промтех-Инжиниринг»",
     "client", "7716094524", "771601001", "г. Москва, ул. Верхняя, 34",
     "+7 495 771-09-22", "it@promteh-eng.ru",
     [("Ковалёва Анна", "Начальник ИТ-отдела", "+7 903 118-77-30", "kovaleva@promteh-eng.ru")]),
    ("ООО «Ритейл Софт»", "", "client", "5024118875", "502401001",
     "Московская обл., г. Красногорск, ул. Ленина, 4",
     "+7 498 602-33-11", "hello@retailsoft.ru", []),
    ("ИП Тарасов В. Н.", "", "client", "504705512231", "",
     "Московская обл., г. Мытищи", "+7 926 500-14-88", "tarasov.it@mail.ru", []),
    # Контрагент, на котором видно, как проверка блокирует выгрузку в 1С
    ("ООО «Техно-Снаб»", "", "client", "7705123438", "770501001",
     "г. Москва, ул. Новая, 7", "+7 495 000-11-22", "info@tehno-snab.example", []),

    ("ООО «Сервер Импорт»", "Общество с ограниченной ответственностью «Сервер Импорт»",
     "supplier", "7726412208", "772601001", "г. Москва, Каширское ш., 61",
     "+7 495 640-77-10", "sales@serverimport.ru",
     [("Литвинов Игорь", "Менеджер по продажам", "+7 985 330-21-45", "litvinov@serverimport.ru")]),
    ("ООО «АйТи-Ресурс»", "", "supplier", "7811330098", "781101001",
     "г. Санкт-Петербург, пр. Обуховской Обороны, 120",
     "+7 812 415-60-02", "opt@it-resurs.spb.ru", []),
    ("ООО «Рефаб Технолоджис»", "", "both", "7743889022", "774301001",
     "г. Москва, ул. Складочная, 1, стр. 18",
     "+7 495 989-14-70", "info@refab-tech.ru",
     [("Гусев Дмитрий", "Директор", "+7 909 771-00-55", "gusev@refab-tech.ru")]),
]


def wipe() -> None:
    Base.metadata.drop_all(engine)
    print("База очищена.")


def seed() -> None:
    init_db()
    session = SessionLocal()

    if session.scalar(select(Product).limit(1)) is not None:
        print("В базе уже есть номенклатура. Запустите с --reset, чтобы пересоздать.")
        session.close()
        return

    # ---------------------------------------------------------- организация
    company = session.scalar(select(Company).limit(1))
    if company is None:
        company = Company()
        session.add(company)
    company.name = "ООО «Сервер Профи»"
    company.full_name = "Общество с ограниченной ответственностью «Сервер Профи»"
    company.inn = "7728445569"
    company.kpp = "772801001"
    company.ogrn = "1197746332211"
    company.legal_address = "117218, г. Москва, ул. Кржижановского, 14, корп. 3, офис 210"
    company.phone = "+7 495 118-22-90"
    company.email = "sales@serverprofi.ru"
    company.site = "serverprofi.ru"
    company.director_name = "Белов А. С."
    company.accountant_name = "Наумова Е. В."
    company.bank_name = "ПАО «Сбербанк», г. Москва"
    company.bank_bik = "044525225"
    company.bank_account = "40702810400000123456"
    company.corr_account = "30101810400000000225"
    company.vat_rate = 20
    company.warranty_months = 12

    # ------------------------------------------------------------ справочники
    warehouses = {}
    for code, name, address in WAREHOUSES:
        warehouse = session.scalar(select(Warehouse).where(Warehouse.code == code))
        if warehouse is None:
            warehouse = Warehouse(code=code, name=name, address=address)
            session.add(warehouse)
        warehouses[code] = warehouse

    categories = {}
    for name, assemblable, serial, order in CATEGORIES:
        category = Category(
            name=name, is_assemblable=assemblable, serial_by_default=serial, sort_order=order
        )
        session.add(category)
        categories[name] = category

    manufacturers = {}
    for name in MANUFACTURERS:
        manufacturer = Manufacturer(name=name)
        session.add(manufacturer)
        manufacturers[name] = manufacturer

    session.flush()

    products = {}
    for sku, name, category, manufacturer, part, form, specs, serial, minimum, price in PRODUCTS:
        product = Product(
            sku=sku,
            name=name,
            category_id=categories[category].id,
            manufacturer_id=manufacturers[manufacturer].id,
            part_number=part,
            form_factor=form,
            specs=specs,
            track_serial=serial,
            min_stock=minimum,
            sale_price=D(price),
        )
        session.add(product)
        products[sku] = product

    partners = {}
    for name, full, kind, inn, kpp, address, phone, email, contacts in PARTNERS:
        partner = Partner(
            name=name, full_name=full, kind=kind, inn=inn, kpp=kpp,
            legal_address=address, phone=phone, email=email,
        )
        session.add(partner)
        session.flush()
        for cname, position, cphone, cemail in contacts:
            session.add(
                Contact(
                    partner_id=partner.id, name=cname, position=position,
                    phone=cphone, email=cemail,
                )
            )
        partners[name] = partner

    session.flush()
    print(f"Справочники: {len(products)} позиций, {len(partners)} контрагентов.")

    # -------------------------------------------------------------- закупки
    main = warehouses["ОСН"].id
    service_wh = warehouses["СЕРВ"].id

    def serials(prefix: str, count: int, start: int = 1) -> str:
        return "\n".join(f"{prefix}{index:04d}" for index in range(start, start + count))

    # Поступление 1 — платформы и процессоры
    receipt1 = Receipt(
        number=next_number(session, "receipt"),
        date=ago(64),
        supplier_id=partners["ООО «Сервер Импорт»"].id,
        warehouse_id=main,
        note="УПД № 4412 от " + ago(64).strftime("%d.%m.%Y"),
    )
    session.add(receipt1)
    session.flush()
    for sku, qty, price, condition, months, prefix in [
        ("CHS-R740-8SFF", 4, "138000.00", "refurb", 12, "CN74C"),
        ("CHS-R640-10SFF", 2, "126000.00", "refurb", 12, "CN64C"),
        ("CHS-DL380G10", 2, "129000.00", "used", 6, "HP38C"),
        ("CPU-6248R", 6, "104000.00", "new", 36, "SRGZ"),
        ("CPU-5218", 6, "48000.00", "refurb", 12, "SRF8"),
        ("CPU-4210R", 8, "26000.00", "refurb", 12, "SRG2"),
    ]:
        session.add(
            ReceiptItem(
                receipt_id=receipt1.id, product_id=products[sku].id, qty=qty,
                price=D(price), condition=condition, warranty_months=months,
                serials_raw=serials(prefix, qty),
            )
        )
    session.flush()
    purchase_service.post_receipt(session, receipt1)

    # Поступление 2 — память, диски, обвязка
    receipt2 = Receipt(
        number=next_number(session, "receipt"),
        date=ago(41),
        supplier_id=partners["ООО «АйТи-Ресурс»"].id,
        warehouse_id=main,
        note="УПД № 887 от " + ago(41).strftime("%d.%m.%Y"),
    )
    session.add(receipt2)
    session.flush()
    for sku, qty, price, condition, months, prefix in [
        ("RAM-32G-2933", 24, "12800.00", "new", 36, "S32G"),
        ("RAM-64G-3200", 8, "26500.00", "new", 36, "S64G"),
        ("RAM-16G-2666", 12, "6300.00", "refurb", 12, "K16G"),
        ("SSD-1920-SAS", 8, "56000.00", "new", 36, "PM19"),
        ("SSD-960-SATA", 10, "21500.00", "new", 36, "S46A"),
        ("HDD-8T-SAS", 8, "29500.00", "refurb", 6, "EXOS"),
        ("RAID-H730P", 5, "22000.00", "refurb", 12, "H73P"),
        ("RAID-9361-8I", 2, "19500.00", "new", 24, "M936"),
        ("NET-X710DA2", 4, "18000.00", "new", 24, "X710"),
        ("NET-CX4LX", 3, "31000.00", "new", 24, "CX4L"),
        ("PSU-750-DELL", 8, "9200.00", "refurb", 12, "PS75"),
        ("PSU-800-HPE", 4, "10500.00", "refurb", 12, "PS80"),
    ]:
        session.add(
            ReceiptItem(
                receipt_id=receipt2.id, product_id=products[sku].id, qty=qty,
                price=D(price), condition=condition, warranty_months=months,
                serials_raw=serials(prefix, qty),
            )
        )
    # Расходники — количественный учёт, серийники не нужны
    for sku, qty, price in [
        ("ACC-RAILS-2U", 12, "4100.00"),
        ("ACC-DAC-3M", 30, "1900.00"),
        ("ACC-PWR-C13", 60, "290.00"),
        ("ACC-BLANK-25", 48, "180.00"),
    ]:
        session.add(
            ReceiptItem(
                receipt_id=receipt2.id, product_id=products[sku].id, qty=qty,
                price=D(price), condition="new", warranty_months=0,
            )
        )
    session.flush()
    purchase_service.post_receipt(session, receipt2)
    print("Проведено 2 поступления.")

    # Открытый заказ поставщику — «в пути»
    order = PurchaseOrder(
        number=next_number(session, "po"),
        date=ago(6),
        supplier_id=partners["ООО «Рефаб Технолоджис»"].id,
        warehouse_id=main,
        status="sent",
        expected_date=TODAY + dt.timedelta(days=9),
        note="Довоз под проект Дата-Центр Норд",
    )
    session.add(order)
    session.flush()
    for sku, qty, price in [
        ("CHS-R740-8SFF", 3, "136000.00"),
        ("CPU-6248R", 6, "102000.00"),
        ("RAM-64G-3200", 12, "25800.00"),
    ]:
        session.add(
            PurchaseOrderItem(
                order_id=order.id, product_id=products[sku].id, qty=qty, price=D(price)
            )
        )
    session.flush()

    # --------------------------------------------------------------- сборка
    def take(sku: str, count: int, warehouse_id: int = main):
        """Свободные экземпляры под сборку."""
        from app.services.stock import free_units

        units = free_units(session, products[sku].id, warehouse_id)[:count]
        if len(units) != count:
            raise RuntimeError(f"Не хватает свободных {sku}: {len(units)} из {count}")
        return units

    # Комплектующие переезжают в цех сборки
    from app.services import stock as stock_service

    for sku, count in [("CHS-R740-8SFF", 1), ("CPU-6248R", 2), ("RAM-32G-2933", 8),
                       ("SSD-1920-SAS", 2), ("RAID-H730P", 1), ("PSU-750-DELL", 2),
                       ("NET-X710DA2", 1)]:
        stock_service.transfer(
            session, products[sku], main, service_wh, count,
            units=take(sku, count), date=ago(30), comment="В цех под сборку",
        )
    stock_service.transfer(
        session, products["ACC-RAILS-2U"], main, service_wh, 1, date=ago(30),
        comment="В цех под сборку",
    )
    session.flush()

    build = Assembly(
        number=next_number(session, "assembly"),
        date=ago(29),
        status="draft",
        result_product_id=products["SRV-R740"].id,
        result_serial="SP-R740-0001",
        result_condition="refurb",
        warehouse_id=service_wh,
        labor_cost=D("8000.00"),
        note="Конфигурация под виртуализацию: 2× 6248R, 256 ГБ, 2× 1.92 ТБ SAS SSD",
    )
    session.add(build)
    session.flush()

    for sku, count in [("CHS-R740-8SFF", 1), ("CPU-6248R", 2), ("RAM-32G-2933", 8),
                       ("SSD-1920-SAS", 2), ("RAID-H730P", 1), ("PSU-750-DELL", 2),
                       ("NET-X710DA2", 1)]:
        for unit in take(sku, count, service_wh):
            session.add(
                AssemblyComponent(
                    assembly_id=build.id, product_id=products[sku].id,
                    serial_unit_id=unit.id, qty=1, cost=unit.cost,
                )
            )
    session.add(
        AssemblyComponent(
            assembly_id=build.id, product_id=products["ACC-RAILS-2U"].id, qty=1
        )
    )
    session.flush()
    assembled = assembly_service.build(session, build)
    print(f"Собран сервер {assembled.serial_number}, себестоимость {build.total_cost} ₽.")

    # --------------------------------------------------------------- сделки
    def make_deal(partner_name, title, stage, manager, lines, warehouse_id=main,
                  created_days=10, expected_days=14):
        deal = Deal(
            number=next_number(session, "deal"),
            title=title,
            partner_id=partners[partner_name].id,
            stage=stage,
            manager=manager,
            warehouse_id=warehouse_id,
            expected_close=TODAY + dt.timedelta(days=expected_days),
            created_at=dt.datetime.combine(ago(created_days), dt.time(11, 20)),
        )
        session.add(deal)
        session.flush()
        for sku, qty, price, discount in lines:
            session.add(
                DealItem(
                    deal_id=deal.id, product_id=products[sku].id, qty=qty,
                    price=D(price), discount_pct=discount,
                    cost=stock_service.unit_cost(session, products[sku]),
                )
            )
        session.flush()
        return deal

    # 1. Отгруженная сделка — с документами и историей
    shipped = make_deal(
        "АО «Промтех-Инжиниринг»", "Апгрейд двух узлов кластера", "invoiced",
        "Белов А.", [
            ("CPU-5218", 4, "72000.00", 5),
            ("RAM-32G-2933", 8, "18500.00", 0),
            ("SSD-960-SATA", 4, "31000.00", 0),
            ("ACC-DAC-3M", 4, "3400.00", 0),
        ], created_days=34, expected_days=-20,
    )
    sales_service.ship(session, shipped, date=ago(22))
    shipped.paid = True
    shipped.stage = "won"
    shipped.closed_at = ago(20)
    session.flush()
    for doc_type in ("quote", "invoice", "upd", "warranty"):
        doc_service.create(session, shipped, doc_type)
    shipped.stage = "won"

    # 2. Ещё одна закрытая — для статистики прошлого месяца
    shipped2 = make_deal(
        "ООО «Ритейл Софт»", "Дисковая подсистема под 1С", "invoiced", "Наумова Е.",
        [("HDD-8T-SAS", 4, "42000.00", 0), ("RAID-9361-8I", 1, "29000.00", 0)],
        created_days=16, expected_days=-5,
    )
    sales_service.ship(session, shipped2, date=ago(9))
    shipped2.paid = True
    shipped2.stage = "won"
    shipped2.closed_at = ago(8)
    session.flush()
    doc_service.create(session, shipped2, "invoice")

    # 3. Крупная сделка с зарезервированным собранным сервером
    reserved = make_deal(
        "ООО «Дата-Центр Норд»", "Сервер виртуализации + сетевые карты", "proposal",
        "Белов А.", [
            ("SRV-R740", 1, "690000.00", 3),
            ("NET-CX4LX", 2, "44000.00", 0),
            ("ACC-DAC-3M", 4, "3400.00", 0),
        ], warehouse_id=service_wh, created_days=5,
    )
    # Собранный сервер лежит в цехе — переносим сопутствующее туда же
    stock_service.transfer(
        session, products["NET-CX4LX"], main, service_wh, 2, date=ago(4),
        comment="Под сделку " + reserved.number,
    )
    stock_service.transfer(
        session, products["ACC-DAC-3M"], main, service_wh, 4, date=ago(4),
        comment="Под сделку " + reserved.number,
    )
    session.flush()
    sales_service.reserve(session, reserved)
    doc_service.create(session, reserved, "quote")

    # 4-6. Сделки на ранних стадиях
    make_deal("ИП Тарасов В. Н.", "Бюджетный сервер под файловое хранилище", "new", "Наумова Е.",
              [("CHS-R640-10SFF", 1, "168000.00", 0), ("CPU-4210R", 2, "39000.00", 0),
               ("RAM-16G-2666", 4, "9200.00", 0)], created_days=3)

    make_deal("ООО «Ритейл Софт»", "Расширение памяти на 4 узлах", "qualified", "Белов А.",
              [("RAM-64G-3200", 8, "36000.00", 5)], created_days=8)

    make_deal("ООО «Рефаб Технолоджис»", "Партия refurb-платформ", "proposal", "Наумова Е.",
              [("CHS-DL380G10", 2, "172000.00", 8), ("PSU-800-HPE", 4, "16000.00", 0)],
              created_days=12)

    lost = make_deal("АО «Промтех-Инжиниринг»", "Сетевое оборудование 25G", "proposal",
                     "Белов А.", [("NET-CX4LX", 1, "44000.00", 0)], created_days=45)
    lost.stage = "lost"
    lost.closed_at = ago(30)

    # ------------------------------------------------- проверка и интеграции
    from app.models import IntegrationSettings
    from app.services import kyc as kyc_service
    from app.services import onec as onec_service

    if session.scalar(select(IntegrationSettings).limit(1)) is None:
        session.add(IntegrationSettings())
        session.flush()
    kyc_service.seed_rules(session)

    verdicts = {"passed": 0, "warning": 0, "rejected": 0, "error": 0}
    for partner in partners.values():
        check = kyc_service.check_partner(session, partner, operator="Демо")
        verdicts[check.status] = verdicts.get(check.status, 0) + 1
        if partner.kyc_ok:
            onec_service.enqueue(session, "partner", partner.id)
    session.flush()

    # Часть очереди разбираем — остальное останется видимым «в очереди»
    onec_service.process_queue(session, limit=4)
    print(
        f"KYC (на заглушке): пройдено {verdicts['passed']}, "
        f"с замечаниями {verdicts['warning']}, отказано {verdicts['rejected']}."
    )

    # ------------------------------------------------------------ маркетинг
    from app.models import Publication
    from app.services import marketing as marketing_service

    def add_publication(kind, title, body, status, summary="", category="",
                        tags="", targets="site", days_ago=0, days_ahead=0):
        publication = Publication(
            kind=kind,
            title=title,
            slug=marketing_service.unique_slug(session, title),
            summary=summary,
            body=body,
            category=category,
            tags=tags,
            targets=targets,
            author="Наумова Е.",
            status="draft",
        )
        session.add(publication)
        session.flush()
        if status == "published":
            publication.published_at = dt.datetime.now() - dt.timedelta(days=days_ago)
            marketing_service.publish(session, publication)
            publication.published_at = dt.datetime.now() - dt.timedelta(days=days_ago)
        elif status == "scheduled":
            publication.status = "scheduled"
            publication.publish_at = dt.datetime.now() + dt.timedelta(days=days_ahead)
        session.flush()
        return publication

    add_publication(
        "news", "Пополнили склад платформами Dell PowerEdge R740",
        "На склад поступила партия платформ **Dell PowerEdge R740** в форм-факторе 2U.\n\n"
        "- шасси на 8 дисков 2.5\"\n"
        "- iDRAC9 Enterprise\n"
        "- состояние refurbished, гарантия 12 месяцев\n\n"
        "Собираем конфигурации под задачу — от файлового хранилища до узла "
        "виртуализации. [Смотреть каталог](https://example.ru/catalog)",
        status="published", days_ago=9, targets="site,telegram",
        summary="Четыре платформы 2U в наличии, собираем под заказ.",
    )

    add_publication(
        "news", "Собрали сервер виртуализации на 2× Xeon Gold 6248R",
        "Собрали и протестировали узел виртуализации на базе R740:\n\n"
        "- 2× Intel Xeon Gold 6248R, 48 ядер суммарно\n"
        "- 256 ГБ DDR4-2933 ECC\n"
        "- 2× SAS SSD 1.92 ТБ\n"
        "- PERC H730P, два блока питания\n\n"
        "> Сборка занимает 2–3 рабочих дня с прогоном тестов.",
        status="published", days_ago=3, targets="site",
        summary="Готовая конфигурация под виртуализацию — в наличии.",
    )

    add_publication(
        "news", "Расширяем ассортимент сетевых адаптеров 25G",
        "В ближайшую поставку добавляем адаптеры **NVIDIA ConnectX-4 Lx 25GbE** "
        "и совместимые кабели DAC.\n\nПодробности — после поступления на склад.",
        status="scheduled", days_ahead=2, targets="site,telegram",
        summary="25G-адаптеры появятся в наличии на следующей неделе.",
    )

    add_publication(
        "article", "Refurbished или новый сервер: что выбрать бизнесу",
        "## Коротко\n\nRefurbished-оборудование даёт экономию 40–60% при "
        "сопоставимой надёжности, если поставщик проверяет каждую единицу.\n\n"
        "## Чем refurb отличается от б/у\n\n"
        "Refurbished — это оборудование, прошедшее восстановление и тестирование:\n\n"
        "1. Полная диагностика компонентов\n"
        "2. Замена изношенных частей\n"
        "3. Обновление прошивок\n"
        "4. Прогон под нагрузкой\n\n"
        "Б/у продаётся «как есть», без проверки и без гарантии.\n\n"
        "## На что смотреть при покупке\n\n"
        "- **Серийные номера.** Каждая единица должна отслеживаться: "
        "поставщик обязан сказать, откуда пришёл конкретный сервер.\n"
        "- **Гарантия.** Реальный срок, а не «гарантия на подмену».\n"
        "- **Комплектация.** Салазки, кабели и заглушки часто продают отдельно.\n\n"
        "> Мы ведём поэкземплярный учёт: по серийному номеру видно всю историю "
        "оборудования — от поступления до отгрузки.\n\n"
        "## Когда refurb не подходит\n\n"
        "Если нужна поддержка вендора на 5 лет или сертификация под конкретное "
        "ПО — берите новое оборудование.",
        status="published", days_ago=6,
        category="Аналитика рынка", tags="refurb, серверы, закупки",
        summary="Разбираем разницу между refurb и б/у и что проверять перед покупкой.",
    )

    add_publication(
        "article", "Как подобрать конфигурацию сервера под 1С",
        "## Черновик\n\nПлан статьи:\n\n- сколько ядер нужно на пользователя\n"
        "- почему важна частота, а не количество ядер\n"
        "- дисковая подсистема под файловую базу и под SQL\n"
        "- типовые ошибки при выборе\n\n"
        "Дописать после согласования с техническим отделом.",
        status="draft", category="Инструкции", tags="1С, конфигурации",
    )

    session.commit()

    from app.services.reports import stock_valuation

    valuation, positions = stock_valuation(session)
    deals_count = len(list(session.scalars(select(Deal))))
    print(f"Сделок: {deals_count}. Склад: {positions} ед. на {valuation} ₽.")
    session.close()
    print("\nГотово. Запустите run.bat и откройте http://127.0.0.1:8000")


if __name__ == "__main__":
    if "--reset" in sys.argv:
        wipe()
    seed()
