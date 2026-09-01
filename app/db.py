"""Подключение к базе данных и базовые типы."""

from __future__ import annotations

import os
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Awaitable, Callable, Iterator

from fastapi import Request, Response
from fastapi.routing import APIRoute
from sqlalchemy import Integer, create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.types import TypeDecorator

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(exist_ok=True)

# CRM_DB позволяет держать несколько баз — например, рабочую и тренировочную.
DB_PATH = Path(os.environ.get("CRM_DB") or DATA_DIR / "crm.db")
DB_PATH.parent.mkdir(parents=True, exist_ok=True)

engine = create_engine(
    f"sqlite:///{DB_PATH}",
    echo=False,
    connect_args={"check_same_thread": False},
)

SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


@event.listens_for(Engine, "connect")
def _sqlite_pragmas(dbapi_connection, connection_record):
    """Включаем внешние ключи и WAL — иначе SQLite молча игнорирует FK."""
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.close()


class Money(TypeDecorator):
    """Деньги хранятся в копейках (INTEGER), в Python приходят как Decimal.

    Так суммы не плывут: SQLite не умеет NUMERIC без потерь и свёл бы всё
    к float, а на партионном учёте себестоимости это вылезает копейками.
    """

    impl = Integer
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if not isinstance(value, Decimal):
            value = Decimal(str(value))
        return int((value * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        return (Decimal(value) / 100).quantize(Decimal("0.01"))


class Base(DeclarativeBase):
    pass


def get_session(request: Request) -> Iterator[Session]:
    """FastAPI-зависимость: сессия на запрос.

    Коммит здесь не делаем: код после yield выполняется уже ПОСЛЕ отправки
    ответа, и браузер, перейдя по редиректу, успевал бы прочитать базу до
    фиксации транзакции. Фиксирует TransactionalRoute — до отдачи ответа.
    """
    session = SessionLocal()
    request.state.db = session
    try:
        yield session
    finally:
        session.close()  # незафиксированное откатывается автоматически


class TransactionalRoute(APIRoute):
    """Фиксирует транзакцию до того, как ответ уйдёт клиенту."""

    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        handler = super().get_route_handler()

        async def transactional(request: Request) -> Response:
            try:
                response = await handler(request)
                session = getattr(request.state, "db", None)
                if session is not None:
                    # Коммит внутри try: ограничения БД срабатывают именно здесь,
                    # и их должен увидеть обработчик ошибок, а не пользователь.
                    session.commit()
                return response
            except Exception:
                session = getattr(request.state, "db", None)
                if session is not None:
                    session.rollback()
                raise

        return transactional


def _sql_default(column) -> str:
    """Литерал DEFAULT для ALTER TABLE — SQLite требует его на непустых таблицах."""
    default = getattr(column, "default", None)
    if default is None or not getattr(default, "is_scalar", False):
        return ""
    value = default.arg
    if isinstance(value, bool):
        return f" DEFAULT {1 if value else 0}"
    if isinstance(value, (int, float)):
        return f" DEFAULT {value}"
    if isinstance(value, Decimal):
        return f" DEFAULT {int(value * 100)}"
    if isinstance(value, str):
        escaped = value.replace("'", "''")
        return f" DEFAULT '{escaped}'"
    return ""


def ensure_schema() -> None:
    """Досоздаёт недостающие колонки и индексы в уже существующих таблицах.

    Полноценные миграции для однопользовательского приложения избыточны, но
    терять данные при обновлении нельзя: новые поля добавляются на месте.
    """
    from sqlalchemy import inspect, text

    inspector = inspect(engine)
    existing = set(inspector.get_table_names())
    added: list[str] = []

    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            if table.name not in existing:
                continue

            present = {c["name"] for c in inspector.get_columns(table.name)}
            for column in table.columns:
                if column.name in present:
                    continue
                ddl_type = column.type.compile(engine.dialect)
                conn.execute(
                    text(
                        f'ALTER TABLE "{table.name}" '
                        f'ADD COLUMN "{column.name}" {ddl_type}{_sql_default(column)}'
                    )
                )
                added.append(f"{table.name}.{column.name}")

            known_indexes = {i["name"] for i in inspector.get_indexes(table.name)}
            for index in table.indexes:
                if index.name not in known_indexes:
                    index.create(bind=conn, checkfirst=True)

    if added:
        print("Схема обновлена, добавлены поля: " + ", ".join(added))


def init_db() -> None:
    from app import models  # noqa: F401  — регистрация моделей в metadata

    Base.metadata.create_all(engine)
    ensure_schema()
