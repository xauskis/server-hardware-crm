"""Доменная модель CRM серверного оборудования.

Ключевые решения:
  * Количества — целые (штуки). Серверное железо дискретно, дробных единиц нет.
  * Деньги — Decimal через тип Money (хранятся копейками).
  * Товар может учитываться поэкземплярно (track_serial) или количественно.
    Первое — для серверов, CPU, дисков; второе — для расходников и мелочи.
  * Состав собранного сервера живёт в AssemblyComponent, а не в SerialUnit —
    один источник правды на комплектацию.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base, Money

# --------------------------------------------------------------------------
# Справочные значения
# --------------------------------------------------------------------------

PARTNER_KINDS = {
    "client": "Клиент",
    "supplier": "Поставщик",
    "both": "Клиент и поставщик",
}

CONDITIONS = {
    "new": "Новое",
    "refurb": "Refurbished",
    "used": "Б/У",
    "defective": "Неисправное",
}

UNIT_STATUSES = {
    "in_stock": "На складе",
    "reserved": "В резерве",
    "in_assembly": "В составе сборки",
    "sold": "Продано",
    "written_off": "Списано",
}

MOVE_TYPES = {
    "in": "Приход",
    "out": "Расход",
    "transfer": "Перемещение",
    "adjust": "Корректировка",
    "assembly_consume": "Списание в сборку",
    "assembly_produce": "Выпуск из сборки",
}

DEAL_STAGES = {
    "new": "Новая",
    "qualified": "Квалифицирована",
    "proposal": "КП отправлено",
    "invoiced": "Счёт выставлен",
    "shipped": "Отгружено",
    "won": "Выиграна",
    "lost": "Проиграна",
}

OPEN_DEAL_STAGES = ("new", "qualified", "proposal", "invoiced", "shipped")

PO_STATUSES = {
    "draft": "Черновик",
    "sent": "Отправлен",
    "partial": "Частично получен",
    "received": "Получен",
    "cancelled": "Отменён",
}

ASSEMBLY_STATUSES = {
    "draft": "Черновик",
    "assembled": "Собран",
    "disassembled": "Разобран",
}

DOC_TYPES = {
    "quote": "Коммерческое предложение",
    "invoice": "Счёт на оплату",
    "upd": "УПД",
    "warranty": "Гарантийный талон",
}

FORM_FACTORS = ["1U", "2U", "3U", "4U", "Tower", "Blade", "Mini-ITX", "—"]

KYC_STATUSES = {
    "not_checked": "Не проверялся",
    "passed": "Проверка пройдена",
    "warning": "Есть замечания",
    "rejected": "Отказано",
    "error": "Ошибка проверки",
}

# Контрагент уходит в 1С только с этими статусами
KYC_ALLOWED_FOR_1C = ("passed", "warning")

RISK_LEVELS = {"low": "Низкий", "medium": "Средний", "high": "Высокий"}

RULE_LEVELS = {
    "info": "Информация",
    "warning": "Замечание",
    "critical": "Стоп-фактор",
}

SYNC_STATUSES = {
    "pending": "В очереди",
    "sent": "Выгружено",
    "error": "Ошибка",
    "skipped": "Пропущено",
}

SYNC_ENTITIES = {
    "partner": "Контрагент",
    "product": "Номенклатура",
    "stock": "Остатки",
}

PUBLICATION_KINDS = {"news": "Новость", "article": "Статья"}

PUBLICATION_STATUSES = {
    "draft": "Черновик",
    "scheduled": "Запланирована",
    "published": "Опубликована",
    "archived": "В архиве",
}

CHANNELS = {"site": "Сайт", "telegram": "Telegram", "vk": "ВКонтакте"}

CHANNEL_STATUSES = {
    "pending": "Ожидает",
    "sent": "Отправлено",
    "error": "Ошибка",
    "disabled": "Канал выключен",
}

ARTICLE_CATEGORIES = [
    "Аналитика рынка",
    "Обзор оборудования",
    "Инструкции",
    "Кейсы",
    "Новости отрасли",
]

# Пресеты имён объектов OData под разные конфигурации 1С.
# Точный состав зависит от конфигурации, поэтому имена вынесены в настройки,
# а не зашиты в код — переключение не требует правки приложения.
ONEC_PRESETS = {
    "accounting": {
        "title": "1С:Бухгалтерия",
        "partners": "Catalog_Контрагенты",
        "products": "Catalog_Номенклатура",
        "partner_fields": {
            "name": "Description",
            "full_name": "НаименованиеПолное",
            "inn": "ИНН",
            "kpp": "КПП",
            "is_supplier": "ЮридическоеФизическоеЛицо",
        },
        "product_fields": {"name": "Description", "sku": "Артикул"},
    },
    "trade": {
        "title": "1С:Управление торговлей",
        "partners": "Catalog_Партнеры",
        "products": "Catalog_Номенклатура",
        "partner_fields": {
            "name": "Description",
            "full_name": "НаименованиеПолное",
            "inn": "ИНН",
            "kpp": "КПП",
        },
        "product_fields": {"name": "Description", "sku": "Артикул"},
    },
    "unf": {
        "title": "1С:УНФ",
        "partners": "Catalog_Контрагенты",
        "products": "Catalog_Номенклатура",
        "partner_fields": {
            "name": "Description",
            "full_name": "НаименованиеПолное",
            "inn": "ИНН",
            "kpp": "КПП",
        },
        "product_fields": {"name": "Description", "sku": "Артикул"},
    },
    "erp": {
        "title": "1С:ERP / КОРП",
        "partners": "Catalog_Партнеры",
        "products": "Catalog_Номенклатура",
        "partner_fields": {
            "name": "Description",
            "full_name": "НаименованиеПолное",
            "inn": "ИНН",
            "kpp": "КПП",
        },
        "product_fields": {"name": "Description", "sku": "Артикул"},
    },
}


# --------------------------------------------------------------------------
# Настройки организации (для печатных форм)
# --------------------------------------------------------------------------


class Company(Base):
    __tablename__ = "company"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200), default="Моя компания")
    full_name: Mapped[str] = mapped_column(String(400), default="")
    inn: Mapped[str] = mapped_column(String(20), default="")
    kpp: Mapped[str] = mapped_column(String(20), default="")
    ogrn: Mapped[str] = mapped_column(String(20), default="")
    legal_address: Mapped[str] = mapped_column(String(400), default="")
    phone: Mapped[str] = mapped_column(String(60), default="")
    email: Mapped[str] = mapped_column(String(120), default="")
    site: Mapped[str] = mapped_column(String(120), default="")
    director_name: Mapped[str] = mapped_column(String(120), default="")
    accountant_name: Mapped[str] = mapped_column(String(120), default="")
    bank_name: Mapped[str] = mapped_column(String(200), default="")
    bank_bik: Mapped[str] = mapped_column(String(20), default="")
    bank_account: Mapped[str] = mapped_column(String(40), default="")
    corr_account: Mapped[str] = mapped_column(String(40), default="")
    vat_rate: Mapped[int] = mapped_column(Integer, default=20)
    quote_valid_days: Mapped[int] = mapped_column(Integer, default=14)
    warranty_months: Mapped[int] = mapped_column(Integer, default=12)


class Counter(Base):
    """Сквозная нумерация документов по годам."""

    __tablename__ = "counter"
    __table_args__ = (UniqueConstraint("key", "year", name="uq_counter_key_year"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(40))
    year: Mapped[int] = mapped_column(Integer)
    value: Mapped[int] = mapped_column(Integer, default=0)


# --------------------------------------------------------------------------
# Справочники номенклатуры
# --------------------------------------------------------------------------


class Manufacturer(Base):
    __tablename__ = "manufacturer"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    note: Mapped[str] = mapped_column(Text, default="")

    products: Mapped[list["Product"]] = relationship(back_populates="manufacturer")


class Category(Base):
    __tablename__ = "category"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    # Серверы можно собирать, комплектующие — ставить в сборку.
    is_assemblable: Mapped[bool] = mapped_column(Boolean, default=False)
    serial_by_default: Mapped[bool] = mapped_column(Boolean, default=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=100)

    products: Mapped[list["Product"]] = relationship(back_populates="category")


class Product(Base):
    __tablename__ = "product"

    id: Mapped[int] = mapped_column(primary_key=True)
    sku: Mapped[str] = mapped_column(String(60), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(300), index=True)
    category_id: Mapped[int | None] = mapped_column(ForeignKey("category.id"))
    manufacturer_id: Mapped[int | None] = mapped_column(ForeignKey("manufacturer.id"))

    part_number: Mapped[str] = mapped_column(String(80), default="", index=True)
    form_factor: Mapped[str] = mapped_column(String(20), default="")
    specs: Mapped[str] = mapped_column(Text, default="")

    unit: Mapped[str] = mapped_column(String(20), default="шт")
    track_serial: Mapped[bool] = mapped_column(Boolean, default=True)
    min_stock: Mapped[int] = mapped_column(Integer, default=0)
    sale_price: Mapped[Decimal] = mapped_column(Money, default=Decimal("0.00"))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.now)

    onec_ref: Mapped[str] = mapped_column(String(60), default="", index=True)
    onec_synced_at: Mapped[dt.datetime | None] = mapped_column(DateTime)

    category: Mapped["Category | None"] = relationship(back_populates="products")
    manufacturer: Mapped["Manufacturer | None"] = relationship(back_populates="products")

    @property
    def display(self) -> str:
        brand = self.manufacturer.name + " " if self.manufacturer else ""
        return f"{brand}{self.name}"


class Warehouse(Base):
    __tablename__ = "warehouse"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(20), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    address: Mapped[str] = mapped_column(String(300), default="")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


# --------------------------------------------------------------------------
# Контрагенты
# --------------------------------------------------------------------------


class Partner(Base):
    __tablename__ = "partner"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200), index=True)
    full_name: Mapped[str] = mapped_column(String(400), default="")
    kind: Mapped[str] = mapped_column(String(20), default="client")

    inn: Mapped[str] = mapped_column(String(20), default="", index=True)
    kpp: Mapped[str] = mapped_column(String(20), default="")
    ogrn: Mapped[str] = mapped_column(String(20), default="")
    legal_address: Mapped[str] = mapped_column(String(400), default="")
    actual_address: Mapped[str] = mapped_column(String(400), default="")

    bank_name: Mapped[str] = mapped_column(String(200), default="")
    bank_bik: Mapped[str] = mapped_column(String(20), default="")
    bank_account: Mapped[str] = mapped_column(String(40), default="")
    corr_account: Mapped[str] = mapped_column(String(40), default="")

    phone: Mapped[str] = mapped_column(String(60), default="")
    email: Mapped[str] = mapped_column(String(120), default="")
    site: Mapped[str] = mapped_column(String(120), default="")
    note: Mapped[str] = mapped_column(Text, default="")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.now)

    # Результат последней проверки в Контур.Фокусе
    kyc_status: Mapped[str] = mapped_column(String(20), default="not_checked", index=True)
    kyc_risk: Mapped[str] = mapped_column(String(10), default="")
    kyc_checked_at: Mapped[dt.datetime | None] = mapped_column(DateTime)
    kyc_summary: Mapped[str] = mapped_column(Text, default="")
    focus_href: Mapped[str] = mapped_column(String(400), default="")
    ogrn_status: Mapped[str] = mapped_column(String(60), default="")
    registration_date: Mapped[dt.date | None] = mapped_column(Date)
    director: Mapped[str] = mapped_column(String(200), default="")

    # Связь с 1С
    onec_ref: Mapped[str] = mapped_column(String(60), default="", index=True)
    onec_synced_at: Mapped[dt.datetime | None] = mapped_column(DateTime)

    contacts: Mapped[list["Contact"]] = relationship(
        back_populates="partner", cascade="all, delete-orphan"
    )

    @property
    def is_client(self) -> bool:
        return self.kind in ("client", "both")

    @property
    def is_supplier(self) -> bool:
        return self.kind in ("supplier", "both")

    @property
    def kyc_ok(self) -> bool:
        """Можно ли выгружать контрагента в 1С."""
        return self.kyc_status in KYC_ALLOWED_FOR_1C

    @property
    def in_onec(self) -> bool:
        return bool(self.onec_ref)


class Contact(Base):
    __tablename__ = "contact"

    id: Mapped[int] = mapped_column(primary_key=True)
    partner_id: Mapped[int] = mapped_column(ForeignKey("partner.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(160))
    position: Mapped[str] = mapped_column(String(120), default="")
    phone: Mapped[str] = mapped_column(String(60), default="")
    email: Mapped[str] = mapped_column(String(120), default="")
    note: Mapped[str] = mapped_column(Text, default="")

    partner: Mapped["Partner"] = relationship(back_populates="contacts")


# --------------------------------------------------------------------------
# Склад
# --------------------------------------------------------------------------


class SerialUnit(Base):
    """Конкретный физический экземпляр с серийным номером."""

    __tablename__ = "serial_unit"
    __table_args__ = (
        UniqueConstraint("product_id", "serial_number", name="uq_unit_product_serial"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("product.id"), index=True)
    serial_number: Mapped[str] = mapped_column(String(120), index=True)
    condition: Mapped[str] = mapped_column(String(20), default="new")
    status: Mapped[str] = mapped_column(String(20), default="in_stock", index=True)
    warehouse_id: Mapped[int | None] = mapped_column(ForeignKey("warehouse.id"))

    cost: Mapped[Decimal] = mapped_column(Money, default=Decimal("0.00"))
    warranty_until: Mapped[dt.date | None] = mapped_column(Date)
    received_at: Mapped[dt.date | None] = mapped_column(Date)
    # Сборка, в результате которой появился этот экземпляр (для собранных серверов)
    produced_by_id: Mapped[int | None] = mapped_column(ForeignKey("assembly.id"))
    note: Mapped[str] = mapped_column(Text, default="")

    product: Mapped["Product"] = relationship()
    warehouse: Mapped["Warehouse | None"] = relationship()

    @property
    def label(self) -> str:
        return f"{self.product.display} · S/N {self.serial_number}"


class StockBalance(Base):
    """Остаток по товарам без поэкземплярного учёта."""

    __tablename__ = "stock_balance"
    __table_args__ = (
        UniqueConstraint("product_id", "warehouse_id", name="uq_balance_product_wh"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("product.id"), index=True)
    warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouse.id"), index=True)
    qty: Mapped[int] = mapped_column(Integer, default=0)
    avg_cost: Mapped[Decimal] = mapped_column(Money, default=Decimal("0.00"))

    product: Mapped["Product"] = relationship()
    warehouse: Mapped["Warehouse"] = relationship()


class StockMove(Base):
    """Журнал движений — единственная история склада."""

    __tablename__ = "stock_move"

    id: Mapped[int] = mapped_column(primary_key=True)
    doc_date: Mapped[dt.date] = mapped_column(Date, default=dt.date.today, index=True)
    move_type: Mapped[str] = mapped_column(String(24), index=True)

    product_id: Mapped[int] = mapped_column(ForeignKey("product.id"), index=True)
    serial_unit_id: Mapped[int | None] = mapped_column(ForeignKey("serial_unit.id"))
    qty: Mapped[int] = mapped_column(Integer, default=1)
    cost: Mapped[Decimal] = mapped_column(Money, default=Decimal("0.00"))

    warehouse_from_id: Mapped[int | None] = mapped_column(ForeignKey("warehouse.id"))
    warehouse_to_id: Mapped[int | None] = mapped_column(ForeignKey("warehouse.id"))

    ref_type: Mapped[str] = mapped_column(String(24), default="")
    ref_id: Mapped[int | None] = mapped_column(Integer)
    comment: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.now)

    product: Mapped["Product"] = relationship()
    serial_unit: Mapped["SerialUnit | None"] = relationship()
    warehouse_from: Mapped["Warehouse | None"] = relationship(
        foreign_keys=[warehouse_from_id]
    )
    warehouse_to: Mapped["Warehouse | None"] = relationship(foreign_keys=[warehouse_to_id])


# --------------------------------------------------------------------------
# Сборка серверов
# --------------------------------------------------------------------------


class Assembly(Base):
    """Сборка сервера из комплектующих: списывает компоненты, выпускает изделие."""

    __tablename__ = "assembly"

    id: Mapped[int] = mapped_column(primary_key=True)
    number: Mapped[str] = mapped_column(String(40), unique=True)
    date: Mapped[dt.date] = mapped_column(Date, default=dt.date.today)
    status: Mapped[str] = mapped_column(String(20), default="draft", index=True)

    result_product_id: Mapped[int] = mapped_column(ForeignKey("product.id"))
    result_serial: Mapped[str] = mapped_column(String(120), default="")
    result_condition: Mapped[str] = mapped_column(String(20), default="refurb")
    warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouse.id"))

    labor_cost: Mapped[Decimal] = mapped_column(Money, default=Decimal("0.00"))
    total_cost: Mapped[Decimal] = mapped_column(Money, default=Decimal("0.00"))
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.now)

    result_product: Mapped["Product"] = relationship()
    warehouse: Mapped["Warehouse"] = relationship()
    components: Mapped[list["AssemblyComponent"]] = relationship(
        back_populates="assembly", cascade="all, delete-orphan"
    )


class AssemblyComponent(Base):
    __tablename__ = "assembly_component"

    id: Mapped[int] = mapped_column(primary_key=True)
    assembly_id: Mapped[int] = mapped_column(
        ForeignKey("assembly.id", ondelete="CASCADE"), index=True
    )
    product_id: Mapped[int] = mapped_column(ForeignKey("product.id"))
    serial_unit_id: Mapped[int | None] = mapped_column(ForeignKey("serial_unit.id"))
    qty: Mapped[int] = mapped_column(Integer, default=1)
    cost: Mapped[Decimal] = mapped_column(Money, default=Decimal("0.00"))

    assembly: Mapped["Assembly"] = relationship(back_populates="components")
    product: Mapped["Product"] = relationship()
    serial_unit: Mapped["SerialUnit | None"] = relationship()


# --------------------------------------------------------------------------
# Продажи
# --------------------------------------------------------------------------


class Deal(Base):
    __tablename__ = "deal"

    id: Mapped[int] = mapped_column(primary_key=True)
    number: Mapped[str] = mapped_column(String(40), unique=True)
    title: Mapped[str] = mapped_column(String(300), default="")
    partner_id: Mapped[int] = mapped_column(ForeignKey("partner.id"), index=True)
    stage: Mapped[str] = mapped_column(String(20), default="new", index=True)
    manager: Mapped[str] = mapped_column(String(120), default="")

    warehouse_id: Mapped[int | None] = mapped_column(ForeignKey("warehouse.id"))
    expected_close: Mapped[dt.date | None] = mapped_column(Date)
    closed_at: Mapped[dt.date | None] = mapped_column(Date)
    shipped_at: Mapped[dt.date | None] = mapped_column(Date)
    paid: Mapped[bool] = mapped_column(Boolean, default=False)
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.now)

    partner: Mapped["Partner"] = relationship()
    warehouse: Mapped["Warehouse | None"] = relationship()
    items: Mapped[list["DealItem"]] = relationship(
        back_populates="deal", cascade="all, delete-orphan"
    )

    @property
    def amount(self) -> Decimal:
        return sum((i.total for i in self.items), Decimal("0.00"))

    @property
    def cost_amount(self) -> Decimal:
        return sum((i.cost * i.qty for i in self.items), Decimal("0.00"))

    @property
    def margin(self) -> Decimal:
        return self.amount - self.cost_amount

    @property
    def margin_pct(self) -> Decimal:
        if not self.amount:
            return Decimal("0.00")
        return (self.margin / self.amount * 100).quantize(Decimal("0.1"))

    @property
    def is_open(self) -> bool:
        return self.stage in OPEN_DEAL_STAGES


class DealItem(Base):
    __tablename__ = "deal_item"

    id: Mapped[int] = mapped_column(primary_key=True)
    deal_id: Mapped[int] = mapped_column(ForeignKey("deal.id", ondelete="CASCADE"), index=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("product.id"))
    qty: Mapped[int] = mapped_column(Integer, default=1)
    price: Mapped[Decimal] = mapped_column(Money, default=Decimal("0.00"))
    # Себестоимость фиксируется в момент резерва/отгрузки
    cost: Mapped[Decimal] = mapped_column(Money, default=Decimal("0.00"))
    discount_pct: Mapped[int] = mapped_column(Integer, default=0)

    deal: Mapped["Deal"] = relationship(back_populates="items")
    product: Mapped["Product"] = relationship()

    @property
    def total(self) -> Decimal:
        gross = self.price * self.qty
        if self.discount_pct:
            gross -= gross * Decimal(self.discount_pct) / 100
        return gross.quantize(Decimal("0.01"))


class Reservation(Base):
    """Бронь товара под сделку. Снимается при отгрузке или отмене."""

    __tablename__ = "reservation"

    id: Mapped[int] = mapped_column(primary_key=True)
    deal_id: Mapped[int] = mapped_column(ForeignKey("deal.id", ondelete="CASCADE"), index=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("product.id"), index=True)
    warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouse.id"))
    serial_unit_id: Mapped[int | None] = mapped_column(ForeignKey("serial_unit.id"))
    qty: Mapped[int] = mapped_column(Integer, default=1)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.now)

    deal: Mapped["Deal"] = relationship()
    product: Mapped["Product"] = relationship()
    serial_unit: Mapped["SerialUnit | None"] = relationship()


# --------------------------------------------------------------------------
# Закупки
# --------------------------------------------------------------------------


class PurchaseOrder(Base):
    __tablename__ = "purchase_order"

    id: Mapped[int] = mapped_column(primary_key=True)
    number: Mapped[str] = mapped_column(String(40), unique=True)
    date: Mapped[dt.date] = mapped_column(Date, default=dt.date.today)
    supplier_id: Mapped[int] = mapped_column(ForeignKey("partner.id"), index=True)
    warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouse.id"))
    status: Mapped[str] = mapped_column(String(20), default="draft", index=True)
    expected_date: Mapped[dt.date | None] = mapped_column(Date)
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.now)

    supplier: Mapped["Partner"] = relationship()
    warehouse: Mapped["Warehouse"] = relationship()
    items: Mapped[list["PurchaseOrderItem"]] = relationship(
        back_populates="order", cascade="all, delete-orphan"
    )

    @property
    def amount(self) -> Decimal:
        return sum((i.price * i.qty for i in self.items), Decimal("0.00"))

    @property
    def is_fully_received(self) -> bool:
        return all(i.qty_received >= i.qty for i in self.items)


class PurchaseOrderItem(Base):
    __tablename__ = "purchase_order_item"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(
        ForeignKey("purchase_order.id", ondelete="CASCADE"), index=True
    )
    product_id: Mapped[int] = mapped_column(ForeignKey("product.id"))
    qty: Mapped[int] = mapped_column(Integer, default=1)
    qty_received: Mapped[int] = mapped_column(Integer, default=0)
    price: Mapped[Decimal] = mapped_column(Money, default=Decimal("0.00"))

    order: Mapped["PurchaseOrder"] = relationship(back_populates="items")
    product: Mapped["Product"] = relationship()

    @property
    def qty_pending(self) -> int:
        return max(0, self.qty - self.qty_received)


class Receipt(Base):
    """Поступление на склад: приходует экземпляры и остатки."""

    __tablename__ = "receipt"

    id: Mapped[int] = mapped_column(primary_key=True)
    number: Mapped[str] = mapped_column(String(40), unique=True)
    date: Mapped[dt.date] = mapped_column(Date, default=dt.date.today)
    supplier_id: Mapped[int | None] = mapped_column(ForeignKey("partner.id"))
    order_id: Mapped[int | None] = mapped_column(ForeignKey("purchase_order.id"))
    warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouse.id"))
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.now)

    supplier: Mapped["Partner | None"] = relationship()
    order: Mapped["PurchaseOrder | None"] = relationship()
    warehouse: Mapped["Warehouse"] = relationship()
    items: Mapped[list["ReceiptItem"]] = relationship(
        back_populates="receipt", cascade="all, delete-orphan"
    )

    @property
    def amount(self) -> Decimal:
        return sum((i.price * i.qty for i in self.items), Decimal("0.00"))


class ReceiptItem(Base):
    __tablename__ = "receipt_item"

    id: Mapped[int] = mapped_column(primary_key=True)
    receipt_id: Mapped[int] = mapped_column(
        ForeignKey("receipt.id", ondelete="CASCADE"), index=True
    )
    product_id: Mapped[int] = mapped_column(ForeignKey("product.id"))
    qty: Mapped[int] = mapped_column(Integer, default=1)
    price: Mapped[Decimal] = mapped_column(Money, default=Decimal("0.00"))
    condition: Mapped[str] = mapped_column(String(20), default="new")
    warranty_months: Mapped[int] = mapped_column(Integer, default=0)
    serials_raw: Mapped[str] = mapped_column(Text, default="")

    receipt: Mapped["Receipt"] = relationship(back_populates="items")
    product: Mapped["Product"] = relationship()


# --------------------------------------------------------------------------
# Документы
# --------------------------------------------------------------------------


class Document(Base):
    """Печатная форма со снимком позиций — чтобы задним числом не «поехала»."""

    __tablename__ = "document"

    id: Mapped[int] = mapped_column(primary_key=True)
    doc_type: Mapped[str] = mapped_column(String(20), index=True)
    number: Mapped[str] = mapped_column(String(40))
    date: Mapped[dt.date] = mapped_column(Date, default=dt.date.today)
    deal_id: Mapped[int | None] = mapped_column(ForeignKey("deal.id", ondelete="SET NULL"))
    partner_id: Mapped[int] = mapped_column(ForeignKey("partner.id"))
    total: Mapped[Decimal] = mapped_column(Money, default=Decimal("0.00"))
    vat_rate: Mapped[int] = mapped_column(Integer, default=20)
    payload: Mapped[str] = mapped_column(Text, default="{}")
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.now)

    deal: Mapped["Deal | None"] = relationship()
    partner: Mapped["Partner"] = relationship()


# --------------------------------------------------------------------------
# Проверка контрагентов (KYC, Контур.Фокус)
# --------------------------------------------------------------------------


class KycCheck(Base):
    """Одна проверка контрагента со снимком ответа сервиса.

    Снимок нужен, чтобы через год можно было показать, на основании чего
    контрагента допустили к работе, — даже если в ЕГРЮЛ с тех пор всё поменялось.
    """

    __tablename__ = "kyc_check"

    id: Mapped[int] = mapped_column(primary_key=True)
    partner_id: Mapped[int] = mapped_column(
        ForeignKey("partner.id", ondelete="CASCADE"), index=True
    )
    inn: Mapped[str] = mapped_column(String(20), index=True)
    checked_at: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.now)
    provider: Mapped[str] = mapped_column(String(30), default="focus")
    is_stub: Mapped[bool] = mapped_column(Boolean, default=False)

    status: Mapped[str] = mapped_column(String(20), default="not_checked", index=True)
    risk: Mapped[str] = mapped_column(String(10), default="low")
    summary: Mapped[str] = mapped_column(Text, default="")
    findings: Mapped[str] = mapped_column(Text, default="[]")
    payload: Mapped[str] = mapped_column(Text, default="{}")
    operator: Mapped[str] = mapped_column(String(120), default="")
    error: Mapped[str] = mapped_column(Text, default="")

    partner: Mapped["Partner"] = relationship()


class KycRule(Base):
    """Правило оценки: код маркера Фокуса → уровень риска.

    Расшифровка кодов аналитики приходит вместе с ключом API, поэтому правила
    редактируются в интерфейсе — добавить новый маркер можно без правки кода.
    """

    __tablename__ = "kyc_rule"
    __table_args__ = (UniqueConstraint("code", name="uq_kyc_rule_code"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(40), index=True)
    title: Mapped[str] = mapped_column(String(300))
    level: Mapped[str] = mapped_column(String(12), default="warning")
    # Как трактовать значение маркера: наличие / больше порога / равно значению
    condition: Mapped[str] = mapped_column(String(12), default="truthy")
    threshold: Mapped[str] = mapped_column(String(60), default="")
    hint: Mapped[str] = mapped_column(Text, default="")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=100)


# --------------------------------------------------------------------------
# Интеграции
# --------------------------------------------------------------------------


class IntegrationSettings(Base):
    """Единственная строка с настройками внешних сервисов."""

    __tablename__ = "integration_settings"

    id: Mapped[int] = mapped_column(primary_key=True)

    # Контур.Фокус
    focus_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    focus_api_key: Mapped[str] = mapped_column(String(200), default="")
    focus_base_url: Mapped[str] = mapped_column(
        String(200), default="https://focus-api.kontur.ru/api3"
    )
    focus_recheck_days: Mapped[int] = mapped_column(Integer, default=180)

    # Облачная 1С через стандартный интерфейс OData
    onec_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    onec_base_url: Mapped[str] = mapped_column(String(400), default="")
    onec_username: Mapped[str] = mapped_column(String(120), default="")
    onec_password: Mapped[str] = mapped_column(String(200), default="")
    onec_preset: Mapped[str] = mapped_column(String(20), default="accounting")
    onec_partners_entity: Mapped[str] = mapped_column(String(120), default="")
    onec_products_entity: Mapped[str] = mapped_column(String(120), default="")
    onec_stock_entity: Mapped[str] = mapped_column(
        String(160), default="AccumulationRegister_ТоварыНаСкладах/Balance"
    )
    onec_auto_push: Mapped[bool] = mapped_column(Boolean, default=True)

    # Каналы публикации
    telegram_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    telegram_bot_token: Mapped[str] = mapped_column(String(200), default="")
    telegram_chat_id: Mapped[str] = mapped_column(String(60), default="")

    vk_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    vk_access_token: Mapped[str] = mapped_column(String(300), default="")
    vk_group_id: Mapped[str] = mapped_column(String(40), default="")

    site_base_url: Mapped[str] = mapped_column(String(200), default="")
    feed_enabled: Mapped[bool] = mapped_column(Boolean, default=True)

    def onec_entity(self, kind: str) -> str:
        """Имя объекта OData: настроенное вручную либо из пресета конфигурации."""
        preset = ONEC_PRESETS.get(self.onec_preset, ONEC_PRESETS["accounting"])
        override = self.onec_partners_entity if kind == "partners" else self.onec_products_entity
        return (override or preset[kind]).strip()

    @property
    def preset_title(self) -> str:
        return ONEC_PRESETS.get(self.onec_preset, {}).get("title", self.onec_preset)


class SyncTask(Base):
    """Очередь выгрузки в 1С. Обмен идёт не в момент нажатия кнопки,
    а через очередь — иначе недоступная 1С блокировала бы работу в CRM."""

    __tablename__ = "sync_task"

    id: Mapped[int] = mapped_column(primary_key=True)
    entity_type: Mapped[str] = mapped_column(String(20), index=True)
    entity_id: Mapped[int] = mapped_column(Integer, index=True)
    operation: Mapped[str] = mapped_column(String(20), default="upsert")
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str] = mapped_column(Text, default="")
    external_ref: Mapped[str] = mapped_column(String(60), default="")
    payload: Mapped[str] = mapped_column(Text, default="{}")
    is_stub: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.now)
    processed_at: Mapped[dt.datetime | None] = mapped_column(DateTime)


# --------------------------------------------------------------------------
# Маркетинг: новости и статьи
# --------------------------------------------------------------------------


class Publication(Base):
    """Новость или статья. Отличаются процессом, а не структурой:
    новости уходят на сайт по расписанию, статьи публикуются руками."""

    __tablename__ = "publication"
    __table_args__ = (UniqueConstraint("slug", name="uq_publication_slug"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(12), default="news", index=True)
    title: Mapped[str] = mapped_column(String(300))
    slug: Mapped[str] = mapped_column(String(220), index=True)
    summary: Mapped[str] = mapped_column(Text, default="")
    body: Mapped[str] = mapped_column(Text, default="")
    cover_url: Mapped[str] = mapped_column(String(500), default="")
    category: Mapped[str] = mapped_column(String(120), default="")
    tags: Mapped[str] = mapped_column(String(300), default="")
    author: Mapped[str] = mapped_column(String(120), default="")

    status: Mapped[str] = mapped_column(String(16), default="draft", index=True)
    publish_at: Mapped[dt.datetime | None] = mapped_column(DateTime, index=True)
    published_at: Mapped[dt.datetime | None] = mapped_column(DateTime)

    # Каналы, выбранные автором: строка вида "site,telegram"
    targets: Mapped[str] = mapped_column(String(80), default="site")
    views: Mapped[int] = mapped_column(Integer, default=0)
    source_event: Mapped[str] = mapped_column(String(80), default="")

    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.now)
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime, default=dt.datetime.now, onupdate=dt.datetime.now
    )

    deliveries: Mapped[list["PublicationChannel"]] = relationship(
        back_populates="publication", cascade="all, delete-orphan"
    )

    @property
    def target_list(self) -> list[str]:
        return [t for t in (self.targets or "").split(",") if t]

    @property
    def is_public(self) -> bool:
        return self.status == "published"

    @property
    def reading_minutes(self) -> int:
        words = len((self.body or "").split())
        return max(1, round(words / 180))


class PublicationChannel(Base):
    """Факт доставки публикации в конкретный канал."""

    __tablename__ = "publication_channel"

    id: Mapped[int] = mapped_column(primary_key=True)
    publication_id: Mapped[int] = mapped_column(
        ForeignKey("publication.id", ondelete="CASCADE"), index=True
    )
    channel: Mapped[str] = mapped_column(String(16), index=True)
    status: Mapped[str] = mapped_column(String(16), default="pending")
    external_id: Mapped[str] = mapped_column(String(120), default="")
    error: Mapped[str] = mapped_column(Text, default="")
    is_stub: Mapped[bool] = mapped_column(Boolean, default=False)
    sent_at: Mapped[dt.datetime | None] = mapped_column(DateTime)

    publication: Mapped["Publication"] = relationship(back_populates="deliveries")
