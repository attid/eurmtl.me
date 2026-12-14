"""Автоматические пометки хода подписания в тексте чтения D2.

После ссылки на Sign Tools система ставит пометку и владеет только ею:
🟡 (35/54) · 🟡 (35/54, 41/54) · 🟡 (35/54 × 6) · 🟢 (60/54) · ✅ (done) · 🔴 (failed).
Остальной текст автора не трогается; функция идемпотентна — сколько бы раз
ни вызывалась, при неизменных подписях результат одинаков (решение треда
«Редизайн интерфейса управления вопросами», шаг 6 сводного плана).

Ручной путь (предпросмотр, сохранение, публикация) считает пометки перед
записью; фоновый путь — после события по транзакции (подпись, отправка,
появление в цепочке) с накоплением за config.d2_marks_debounce секунд.
Запись в Grist идёт под серверной блокировкой на UUID чтения: автоматика
перечитывает текст уже внутри блокировки, ручное сохранение считается в той же
блокировке. Закрытые чтения автоматика не трогает.
"""

import asyncio
import re
from typing import Any

from loguru import logger

MARK_NUMBERS = r"\d+/\d+(?:\s*,\s*\d+/\d+)*(?:\s*×\s*\d+)?|—"
MARK_RE = r"(?:🟡|🟢|✅|🔴)\s*\((?:done|failed|" + MARK_NUMBERS + r")\)"
_KEY = r"(?:[0-9a-f]{64}|[0-9a-f]{32})"
# Ссылка (якорь или голый URL), затем — только если есть — наша пометка
# (пробелы и <br> перед ней поглощаются вместе с ней).
LINK_RE = re.compile(
    r"(?P<link><a\b[^>]*href=\"https?://(?:www\.)?eurmtl\.me/sign_tools/(?P<key1>"
    + _KEY
    + r")\"[^>]*>.*?</a>|https?://(?:www\.)?eurmtl\.me/sign_tools/(?P<key2>"
    + _KEY
    + r"))"
    r"(?P<mark>(?:\s|&nbsp;)*(?:(?P<br><br\s*/?>)(?:\s|&nbsp;)*)?\s*" + MARK_RE + r")?",
    re.IGNORECASE | re.DOTALL,
)

TASKS: dict[str, asyncio.Task] = {}
LOCKS: dict[str, asyncio.Lock] = {}


def format_mark(status: dict[str, Any]) -> str:
    """Пометка по статусу транзакции (как в TransactionService.reading_transactions)."""
    if status["state"] == 2:
        return "✅ (done)"
    if status["state"] in (3, 10):
        return "🔴 (failed)"
    weights = [f"{has}/{threshold}" for _, has, threshold in status["weights"]]
    if not weights:
        numbers = "—"
    elif len(set(weights)) == 1:
        numbers = f"{weights[0]} × {len(weights)}" if len(weights) > 1 else weights[0]
    else:
        numbers = ", ".join(weights)
    return ("🟢" if status["ready"] else "🟡") + f" ({numbers})"


def refresh_marks(body: str, statuses: dict[str, dict[str, Any]]) -> str:
    """Заменяет автоматические пометки после ссылок на Sign Tools по статусам
    (ключ — хеш или uuid транзакции); неизвестной транзакции пометку снимает.
    <br> между ссылкой и старой пометкой сохраняется, остальной текст не трогается."""

    def replace(match: re.Match) -> str:
        key = match.group("key1") or match.group("key2")
        after = match.group("br") or ""
        status = statuses.get(key)
        if status is None:
            return match.group("link") + after
        return f"{match.group('link')} {format_mark(status)}{after}"

    return LINK_RE.sub(replace, body or "")


def link_keys(body: str) -> list[str]:
    return [m.group("key1") or m.group("key2") for m in LINK_RE.finditer(body or "")]


async def apply_marks(body: str) -> str:
    """Пометки по актуальным данным БД: для предпросмотра и записи чтения."""
    from quart import current_app

    from services.transaction_service import TransactionService

    keys = link_keys(body)
    if not keys:
        return body
    async with current_app.db_pool() as db_session:
        statuses = await TransactionService(db_session).transactions_by_keys(keys)
    return refresh_marks(body, statuses)


def lock_for(reading_uuid: str) -> asyncio.Lock:
    return LOCKS.setdefault(reading_uuid, asyncio.Lock())


def schedule_refresh(reading_uuid: str | None) -> None:
    """Событие по транзакции: актуализировать чтение через debounce-окно.
    Повторные события в окне не плодят задачи."""
    if not reading_uuid:
        return
    task = TASKS.get(reading_uuid)
    if task and not task.done():
        return
    from quart import current_app

    from other.config_reader import config

    TASKS[reading_uuid] = asyncio.create_task(
        _refresh_later(
            reading_uuid, current_app._get_current_object(), config.d2_marks_debounce
        )
    )


async def pending() -> None:
    """Дождаться фоновых актуализаций (тесты)."""
    if TASKS:
        await asyncio.gather(*list(TASKS.values()), return_exceptions=True)


async def _refresh_later(reading_uuid: str, app, delay: float) -> None:
    try:
        if delay > 0:
            await asyncio.sleep(delay)
        async with app.app_context():
            await refresh_reading(reading_uuid)
    except Exception as e:
        logger.error(f"D2 marks: актуализация чтения {reading_uuid} не удалась: {e}")
    finally:
        TASKS.pop(reading_uuid, None)


async def refresh_reading(reading_uuid: str) -> bool:
    """Фоновая актуализация опубликованного открытого чтения: свежий текст из
    Grist, пометки, запись BODY и правка поста. True — текст изменился."""
    from other.grist_tools import grist_manager, MTLGrist

    from services import d2_readings

    async with lock_for(reading_uuid):
        try:
            row, question = await d2_readings._reload(reading_uuid)
        except d2_readings.QuestionOpError:
            return False
        if not d2_readings.reading_is_open(row.get("STATUS") or ""):
            return False
        body = row.get("BODY") or ""
        fresh = await apply_marks(body)
        if fresh == body:
            return False
        # Автоматика не меняет автора, UPDATED_AT и историю ручных правок.
        await grist_manager.patch_data(
            MTLGrist.QUESTION_DATA,
            {"records": [{"id": row["id"], "fields": {"BODY": fresh}}]},
        )
        d2_readings._web()._d2_invalidate_cache()
        logger.info(f"D2 marks: чтение {reading_uuid} актуализировано")
        if d2_readings._is_published(row):
            await d2_readings.refresh_post(row, question, fresh)
        return True
