"""Правки схемы при старте (db/schema.py): настоящий SQLite, без моков.

Существующая таблица без колонки имитируется снятием колонки и индекса,
созданных create_all; DDL для прода проверяется компиляцией под Firebird.
"""

from datetime import date

import pytest
from loguru import logger
from sqlalchemy import text
from sqlalchemy.dialects.sqlite import dialect as sqlite_dialect
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.inspection import inspect
from sqlalchemy.sql.ddl import CreateColumn, CreateIndex
from sqlalchemy_firebird_async.firebird_driver import AsyncFirebirdDialect

from db.schema import PATCHES, ensure_schema
from db.sql_models import ApiToken, Transactions


async def _drop_d2_uuid(engine: AsyncEngine):
    async with engine.begin() as conn:
        await conn.execute(text("DROP INDEX ix_t_transactions_d2_uuid"))
        await conn.execute(text("ALTER TABLE t_transactions DROP COLUMN d2_uuid"))


async def _schema(engine: AsyncEngine):
    async with engine.connect() as conn:
        columns = await conn.run_sync(
            lambda c: [col["name"] for col in inspect(c).get_columns("t_transactions")]
        )
        indexes = await conn.run_sync(
            lambda c: [i["name"] for i in inspect(c).get_indexes("t_transactions")]
        )
    return columns, indexes


def _logged():
    messages: list[str] = []
    return messages, logger.add(
        lambda m: messages.append(m.rstrip("\n")), format="{message}"
    )


@pytest.mark.asyncio
async def test_patch_adds_column_and_index_then_reports_applied_earlier(async_engine):
    await _drop_d2_uuid(async_engine)
    messages, handler = _logged()
    try:
        await ensure_schema(async_engine)
        columns, indexes = await _schema(async_engine)
        assert columns.count("d2_uuid") == 1 and "ix_t_transactions_d2_uuid" in indexes
        assert (
            f"Schema {PATCHES[0][0]} t_transactions.d2_uuid: применена (column, index)"
            in messages
        )

        messages.clear()
        await ensure_schema(async_engine)
        columns, indexes = await _schema(async_engine)
        assert columns.count("d2_uuid") == 1 and "ix_t_transactions_d2_uuid" in indexes
        assert any("t_transactions.d2_uuid: применена ранее" in m for m in messages)
    finally:
        logger.remove(handler)


@pytest.mark.asyncio
async def test_failed_patch_does_not_block_later_ones(async_engine):
    async def broken(engine: AsyncEngine) -> list[str]:
        raise RuntimeError("boom")

    await _drop_d2_uuid(async_engine)
    messages, handler = _logged()
    try:
        await ensure_schema(
            async_engine,
            [(date(2026, 12, 13), "broken", broken), PATCHES[0]],
        )
    finally:
        logger.remove(handler)
    assert "Schema 2026-12-13 broken: не применена — boom" in messages
    assert "t_transactions.d2_uuid: применена (column, index)" in messages[-1]


async def _drop_api_token_columns(engine: AsyncEngine):
    async with engine.begin() as conn:
        for name in ("label", "orgs"):
            await conn.execute(text(f"ALTER TABLE t_api_tokens DROP COLUMN {name}"))


async def _token_columns(engine: AsyncEngine) -> list[str]:
    async with engine.connect() as conn:
        return await conn.run_sync(
            lambda c: [col["name"] for col in inspect(c).get_columns("t_api_tokens")]
        )


@pytest.mark.asyncio
async def test_patch_adds_api_token_columns_then_reports_applied_earlier(async_engine):
    """Старая таблица без label/orgs (существующий токен = все орги, как раньше)
    получает колонки при старте; повторный старт — «применена ранее»."""
    await _drop_api_token_columns(async_engine)
    messages, handler = _logged()
    try:
        await ensure_schema(async_engine)
        columns = await _token_columns(async_engine)
        assert columns.count("label") == 1 and columns.count("orgs") == 1
        assert (
            f"Schema {PATCHES[-1][0]} t_api_tokens.label, orgs: применена (label, orgs)"
            in messages
        )

        messages.clear()
        await ensure_schema(async_engine)
        assert (await _token_columns(async_engine)).count("label") == 1
        assert "t_api_tokens.label, orgs: применена ранее" in messages[-1]
    finally:
        logger.remove(handler)


def test_ddl_compiles_for_firebird():
    table = Transactions.__table__
    index = next(i for i in table.indexes if i.name == "ix_t_transactions_d2_uuid")
    column = str(CreateColumn(table.c.d2_uuid).compile(dialect=AsyncFirebirdDialect()))
    assert column == "d2_uuid VARCHAR(32)"
    assert str(CreateIndex(index).compile(dialect=AsyncFirebirdDialect())) == (
        "CREATE INDEX ix_t_transactions_d2_uuid ON t_transactions (d2_uuid)"
    )
    assert str(CreateColumn(table.c.d2_uuid).compile(dialect=sqlite_dialect())) == (
        "d2_uuid VARCHAR(32)"
    )


def test_api_token_columns_ddl_compiles_for_firebird():
    table = ApiToken.__table__
    for name, length in (("label", 64), ("orgs", 255)):
        column = str(
            CreateColumn(table.c[name]).compile(dialect=AsyncFirebirdDialect())
        )
        assert column == f"{name} VARCHAR({length})"
