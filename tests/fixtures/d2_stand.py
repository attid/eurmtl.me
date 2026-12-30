"""
Стенд D2 без моков: настоящий Grist-двойник (other/dev_stand.py) по HTTP.

Двойник рассчитан на приложение, слушающее :8000 (ENVIRONMENT=test). В pytest
приложение живёт в процессе, поэтому двойник поднимается своим uvicorn на
свободном порту, а base_url D2-таблиц на время теста указывает на него.
Код сайта исполняется целиком: grist_manager → HTTP → двойник → Grist-формат.

Кроме D2-таблиц двойник отдаёт Users/Accounts/Secretaries того же документа:
гейт правок D2 в тест-режиме (routers/decision.py, _secretaries_by_account)
читает их через grist_manager — сессия секретаря проходит настоящим путём;
подписантства (user_org_names) — через индекс grist_cache, как после
initialize_cache в start.py.

Telegram — двойник того же стенда (register_tg_mock, /dev/tg-log в
приложении :8000): сессия skynet_bot на время теста ходит на него, журнал
вызовов (sendMessage / editMessageText / sendRichMessage) — D2Stand.tg_calls.
Публикация и правки постов исполняются целиком, без моков.
"""

import asyncio
import contextlib
import json
import time
from pathlib import Path

import pytest_asyncio
import uvicorn
from quart import Quart

from other.grist_tools import MTLGrist, grist_manager
from tests.fixtures.horizon import get_free_port

SEED_PATH = Path(__file__).with_name("d2_stand_seed.json")
STAND_TABLES = (
    "QUESTIONS",
    "QUESTION_DATA",
    "QUESTION_TEMPLATES",
    # Лог версий текста: сервис пишет старую версию перед правкой.
    "D2_QUESTION_LOG",
    # Гейт правок: секретари счетов (тест-режим читает через grist_manager).
    "EURMTL_users",
    "EURMTL_accounts",
    "EURMTL_secretaries",
    # Доверенные лица авторов (пары «кому доверяю»), сид — пустая таблица.
    "D2_DELEGATES",
)
START_TIMEOUT_SECONDS = 10.0
STOP_TIMEOUT_SECONDS = 5.0


class D2Stand:
    """Доступ теста к данным двойника и журналу Telegram-двойника."""

    def __init__(self):
        self.doc_id = MTLGrist.QUESTIONS.access_id

    def rows(self, table: str) -> list[dict]:
        """Строки таблицы (атрибут MTLGrist) в виде, какой возвращает fetch_data."""
        from other.dev_stand import _TABLES

        table_name = getattr(MTLGrist, table).table_name
        stand_rows = _TABLES.get(self.doc_id, {}).get(table_name, [])
        return [{"id": row["id"], **row["fields"]} for row in stand_rows]

    def row(self, table: str, uuid: str) -> dict | None:
        return next((r for r in self.rows(table) if r.get("UUID") == uuid), None)

    def tg_calls(self, method: str | None = None) -> list[dict]:
        """Вызовы Telegram API, пойманные двойником: [{'method', 'payload'}];
        payload — поля запроса (chat_id, text, message_id, rich_message…)."""
        from other.dev_stand import TG_CALL_LOG

        return [
            {"method": entry["method"], "payload": json.loads(entry["payload"])}
            for entry in TG_CALL_LOG
            if method is None or entry["method"] == method
        ]


def _clear_caches() -> None:
    from other.grist_tools import org_signers_cache
    from routers.decision import (
        delegates_cache,
        question_tables_cache,
        secretary_ids_cache,
    )

    for cache in (
        question_tables_cache,
        org_signers_cache,
        secretary_ids_cache,
        delegates_cache,
    ):
        cache.cache.clear()


async def _wait_started(server, serve_task, port: int) -> None:
    """Ждёт, пока двойник начнёт слушать; зависание старта — ошибка, не вечное ожидание."""
    deadline = time.monotonic() + START_TIMEOUT_SECONDS
    while not server.started:
        if serve_task.done():
            # В т.ч. SystemExit: uvicorn так завершается, если порт не занялся.
            try:
                serve_task.result()
            except (Exception, SystemExit) as exc:
                raise RuntimeError(
                    f"Grist-двойник не поднялся на порту {port}: {exc!r}"
                ) from exc
            raise RuntimeError(f"Grist-двойник не поднялся на порту {port}")
        if time.monotonic() > deadline:
            raise RuntimeError(
                f"Grist-двойник не поднялся за {START_TIMEOUT_SECONDS} с (порт {port})"
            )
        await asyncio.sleep(0.05)


def _reset_users_index() -> None:
    """Индекс EURMTL_users в grist_cache — только на время теста (как таблицы
    двойника): другой тест мог бы увидеть подписантов чужого сида."""
    from other.grist_cache import grist_cache

    grist_cache.caches.pop("EURMTL_users", None)
    grist_cache.index_caches.pop("EURMTL_users", None)
    grist_cache.index_caches.pop("EURMTL_users_telegram_id", None)


@pytest_asyncio.fixture
async def d2_stand():
    """Поднимает Grist-двойник стенда по HTTP (с Telegram-двойником того же
    стенда) и подводит под него D2-таблицы и сессию skynet_bot."""
    from aiogram.client.session.aiohttp import AiohttpSession
    from aiogram.client.telegram import TelegramAPIServer
    from other.dev_stand import TG_CALL_LOG, _TABLES, load_seed, register_tg_mock
    from other.dev_stand import blueprint as stand_blueprint
    from other.grist_cache import grist_cache
    from other.telegram_tools import skynet_bot

    port = get_free_port()
    stand_app = Quart(__name__)
    stand_app.register_blueprint(stand_blueprint)
    register_tg_mock(stand_app)
    server = uvicorn.Server(
        uvicorn.Config(
            stand_app, host="127.0.0.1", port=port, log_level="warning", lifespan="off"
        )
    )
    serve_task = asyncio.create_task(server.serve())

    saved_base_urls = {name: getattr(MTLGrist, name).base_url for name in STAND_TABLES}
    saved_bot_session = skynet_bot.session
    tg_session = None  # закроется в teardown, если успела создаться
    TG_CALL_LOG.clear()
    stand = D2Stand()
    try:
        await _wait_started(server, serve_task, port)
        for name in STAND_TABLES:
            getattr(MTLGrist, name).base_url = f"http://127.0.0.1:{port}/api/docs"
        _TABLES.pop(stand.doc_id, None)  # чистый двойник для детерминизма
        load_seed(str(SEED_PATH))
        _clear_caches()
        _reset_users_index()
        # Сессия aiohttp у grist_manager одна на процесс и привязана к loop
        # теста, где её создали. Тесты без этого фикстура её не закрывают —
        # «мёртвая» сессия ломала бы первый запрос к двойнику («Event loop
        # is closed»). Сбрасываем; закроем в teardown, пока loop жив.
        stale = grist_manager.session_manager.session
        grist_manager.session_manager.session = None
        if stale is not None and not stale.closed:
            # Закрыть её не выйдет: transport зовёт закрытый loop.
            with contextlib.suppress(RuntimeError):
                await stale.close()
        # Подписантства в тест-режиме — индекс grist_cache по Users двойника
        # (в приложении его заполняет initialize_cache при старте).
        await grist_cache.load_table_to_cache("EURMTL_users")
        # Telegram: сессия бота — на двойник (как activate_stand); aiohttp
        # привязана к loop теста — закроем в teardown, пока loop жив.
        tg_session = AiohttpSession(
            api=TelegramAPIServer.from_base(f"http://127.0.0.1:{port}/bot-api")
        )
        skynet_bot.session = tg_session
        yield stand
    finally:
        skynet_bot.session = saved_bot_session
        if tg_session is not None:
            with contextlib.suppress(Exception):
                await tg_session.close()
        TG_CALL_LOG.clear()
        _reset_users_index()
        for name, base_url in saved_base_urls.items():
            getattr(MTLGrist, name).base_url = base_url
        _clear_caches()
        # Сессия aiohttp привязана к loop теста — закрываем, пока loop жив.
        await grist_manager.session_manager.close()
        _TABLES.pop(stand.doc_id, None)  # не оставляем данные двойника другим тестам
        server.should_exit = True
        if not serve_task.done():
            await asyncio.wait_for(serve_task, timeout=STOP_TIMEOUT_SECONDS)
