"""Схема БД при старте: create_all и датированные правки существующих таблиц.

create_all создаёт только отсутствующие таблицы и никогда не меняет
существующие, поэтому новая колонка в старой таблице — отдельная правка
в PATCHES («свой маленький alembic»: один прод-сервер, перезапуск раз в неделю).

Регламент: новая правка добавляется в конец PATCHES. Правки старше месяца
считаются применёнными на сервере и вырезаются; при сомнении — спросить
оператора. Каждая правка выполняется в своей транзакции и сама проверяет,
что уже применено (по рефлексии БД, без полагания на текст ошибки драйвера):
«применена ранее» — одна строка в лог; иная ошибка — строка с текстом ошибки
и продолжение старта (следующая правка не блокируется, повторный старт
повторит попытку).
"""

from collections.abc import Awaitable, Callable
from datetime import date

from loguru import logger
from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.sql.ddl import CreateColumn, CreateIndex

from db.sql_models import ApiToken, Base, Transactions

# Возвращает список применённых выражений; пусто — всё уже было применено.
Patch = Callable[[AsyncEngine], Awaitable[list[str]]]


async def add_d2_uuid(engine: AsyncEngine) -> list[str]:
    """t_transactions.d2_uuid — привязка транзакции к чтению D2."""
    table = Transactions.__table__
    index = next(i for i in table.indexes if i.name == "ix_t_transactions_d2_uuid")
    done: list[str] = []
    async with engine.begin() as conn:
        columns = await conn.run_sync(
            lambda c: [c["name"] for c in inspect(c).get_columns(table.name)]
        )
        if "d2_uuid" not in columns:
            # Тип колонки компилируем под диалект движка: VARCHAR(32) и в Firebird, и в SQLite.
            column = str(CreateColumn(table.c.d2_uuid).compile(dialect=conn.dialect))
            await conn.execute(text(f"ALTER TABLE {table.name} ADD {column}"))
            done.append("column")
        indexes = await conn.run_sync(
            lambda c: [i["name"] for i in inspect(c).get_indexes(table.name)]
        )
        if index.name not in indexes:
            await conn.execute(CreateIndex(index))
            done.append("index")
    return done


async def add_api_token_columns(engine: AsyncEngine) -> list[str]:
    """t_api_tokens.label, orgs — несколько токенов на человека, привязка к орге.
    Существующие строки получают NULL = «все орги», полный доступ как раньше."""
    table = ApiToken.__table__
    done: list[str] = []
    async with engine.begin() as conn:
        columns = await conn.run_sync(
            lambda c: [c["name"] for c in inspect(c).get_columns(table.name)]
        )
        for name in ("label", "orgs"):
            if name in columns:
                continue
            column = str(CreateColumn(table.c[name]).compile(dialect=conn.dialect))
            await conn.execute(text(f"ALTER TABLE {table.name} ADD {column}"))
            done.append(name)
    return done


# (дата добавления, название, правка) — новые в конец списка.
PATCHES: list[tuple[date, str, Patch]] = [
    (date(2026, 12, 13), "t_transactions.d2_uuid", add_d2_uuid),
    (date(2026, 12, 27), "t_api_tokens.label, orgs", add_api_token_columns),
]


async def ensure_schema(
    engine: AsyncEngine, patches: list[tuple[date, str, Patch]] | None = None
) -> None:
    """create_all + правки; ошибка одной правки не прерывает старт."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    for added, name, patch in PATCHES if patches is None else patches:
        try:
            done = await patch(engine)
        except Exception as e:
            logger.error(f"Schema {added} {name}: не применена — {e}")
        else:
            state = "применена (" + ", ".join(done) + ")" if done else "применена ранее"
            logger.info(f"Schema {added} {name}: {state}")
