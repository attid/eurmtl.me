"""Операции над чтениями вопроса d2: создание, публикация, правка, перенос.

Единственное место оркестрации Grist + Telegram + лога версий — для веба
(routers/decision.py) и MCP (routers/mcp.py). Права и окно правки — чистые
предикаты (тестируются фиксированным временем); операции поднимают
QuestionOpError с кодом — маршруты переводят его в свой текст (flash /
ToolError).

Хелперы поста и доступа к таблицам живут в routers/decision.py и берутся
лениво внутри функций — без цикла импортов (тот же приём, что в
routers/mcp.py); patch("routers.decision.<хелпер>") в тестах действует.
"""

import uuid as uuid_lib
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from loguru import logger

EDIT_WINDOW = timedelta(days=7)
AUTO_STATUS_FROM = "❗️ #active"
AUTO_STATUS_TO = "☑️ #next"
SOURCE_WEB = "web"
SOURCE_MCP = "mcp"


@dataclass(frozen=True)
class Actor:
    """Кто делает операцию: сессия веба или владелец токена MCP."""

    tg_id: int
    username: str  # без '@', любой регистр
    source: str  # SOURCE_WEB | SOURCE_MCP — колонка SOURCE в логе

    @property
    def by(self) -> str:
        """«@username» — CREATED_BY новой строки и EDITED_BY в логе."""
        return "@" + normalize_username(self.username)


class QuestionOpError(Exception):
    """Отказ операции: маршруты переводят code в своё сообщение."""

    def __init__(self, code: str, **details: Any):
        super().__init__(code)
        self.code = code
        self.details = details


# ------------------------------------------------ Права и окно (чистые)


def normalize_username(value: Any) -> str:
    return str(value or "").strip().lstrip("@").strip().lower()


def is_owner(row: dict | None, username: Any) -> bool:
    """Автор строки QUESTION_DATA — по CREATED_BY (username, без '@' и регистра)."""
    created_by = normalize_username((row or {}).get("CREATED_BY"))
    return bool(created_by) and created_by == normalize_username(username)


def can_edit_row(
    *, is_secretary: bool, row: dict | None, username: Any, is_delegate: bool = False
) -> bool:
    """Право правки в вебе: секретарь орги, автор строки или его доверенное
    лицо в этой орге (решение владельца 2026-12-01, доверенные — 2026-12-30:
    у доверенного те же права, что у автора). is_delegate считает маршрут —
    активная пара D2_DELEGATES (ORG, CREATED_BY, telegram_id). Чужое для
    не-секретаря — как несуществующее."""
    return bool(is_secretary) or is_owner(row, username) or bool(is_delegate)


def can_publish_web(
    *,
    is_secretary: bool,
    row: dict | None,
    username: Any,
    is_delegate: bool = False,
) -> bool:
    """Публикация в вебе (как было): секретарь — всегда, в том числе
    републикация удалённого поста; автор и его доверенное лицо — только
    свой черновик (републикация — не авторское право)."""
    if is_secretary:
        return True
    return (is_owner(row, username) or bool(is_delegate)) and not _is_published(row)


def can_publish_mcp(
    row: dict | None, username: Any, *, is_delegate: bool = False
) -> tuple[bool, str]:
    """MCP: публикует автор черновика или его доверенное лицо. Опубликованное
    не републикуется — это секретарская операция, через веб.
    Возвращает (можно, причина отказа)."""
    if not (is_owner(row, username) or is_delegate):
        return False, "not_owner"
    if _is_published(row):
        return False, "already_published"
    return True, ""


def can_open_next_mcp(
    row: dict | None, username: Any, *, is_delegate: bool = False
) -> tuple[bool, str]:
    """Перенос чтения через MCP — своего вопроса (автор или доверенное лицо)."""
    if not (is_owner(row, username) or is_delegate):
        return False, "not_owner"
    return True, ""


def next_reading_owner(
    row: dict | None, username: Any, is_delegate: bool
) -> str | None:
    """CREATED_BY нового чтения, когда его открывает доверенное лицо: сам
    автор вопроса — вопрос со всеми чтениями остаётся его (решение владельца
    2026-12-30: у доверенного права автора). Автору и секретарю — None, как
    раньше: новое чтение на том, кто его открыл."""
    if is_delegate and not is_owner(row, username):
        return (row or {}).get("CREATED_BY") or None
    return None


def parse_clock(value: Any) -> datetime | None:
    """Ячейка с ISO-временем → UTC; наивное время считается UTC; битая — None."""
    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def clock_of(row: dict | None) -> datetime | None:
    """Часы окна правки: UPDATED_AT, у строк до колонки — CREATED_AT."""
    row = row or {}
    return parse_clock(row.get("UPDATED_AT")) or parse_clock(row.get("CREATED_AT"))


def editable_until(row: dict | None) -> datetime | None:
    """Конец окна правки опубликованного чтения. None — черновик (правится
    без окна) либо нет часов (окно считается закрытым, см. can_update_mcp)."""
    if not _is_published(row):
        return None
    start = clock_of(row)
    return start + EDIT_WINDOW if start else None


def can_update_mcp(
    row: dict | None,
    username: Any,
    now: datetime | None = None,
    *,
    is_secretary: bool = False,
    is_delegate: bool = False,
) -> tuple[bool, str, datetime | None]:
    """MCP: правит автор, его доверенное лицо и секретарь орги (решение
    владельца 2026-12-30; для секретаря это только правка — публикация чужого
    черновика остаётся в вебе); опубликованное — в окне EDIT_WINDOW от
    последнего сохранения (любого — веба и агента). Возвращает
    (можно, причина отказа, конец окна)."""
    if not (is_owner(row, username) or is_secretary or is_delegate):
        return False, "not_owner", None
    if not _is_published(row):
        return True, "", None
    until = editable_until(row)
    if until is None or (now or datetime.now(timezone.utc)) >= until:
        return False, "window_closed", until
    return True, "", until


def question_rows(question_id: Any, question_data: list[dict]) -> list[dict]:
    """Строки QUESTION_DATA одного вопроса."""
    return [r for r in question_data if str(r.get("QUESTION_ID")) == str(question_id)]


def latest_published_below(
    question_id: Any, question_data: list[dict], below: int
) -> dict | None:
    """Опубликованное чтение вопроса с наибольшим номером ниже `below` —
    предыдущее чтение для автостатуса ☑️ #next."""
    web = _web()
    best: dict | None = None
    for r in question_rows(question_id, question_data):
        reading = web._readings_int(r)
        if reading is None or reading >= below or not web._row_is_published(r):
            continue
        if best is None or reading > (web._readings_int(best) or 0):
            best = r
    return best


# ----------------------------------------------------- Операции


@dataclass
class CreateResult:
    uuid: str
    number: int
    question_id: int
    message_id: int | None  # None — черновик или Telegram не принял
    telegram_link: str | None


@dataclass
class PublishResult:
    message_id: int | None  # None — Telegram не принял, строка осталась черновиком
    telegram_link: str | None
    republished: bool  # пост уже был: обновлён на месте или отправлен заново
    previous: dict | None  # чтение, переведённое в ☑️ #next
    previous_post_updated: bool


@dataclass
class SaveResult:
    changed: list[str]  # из body, status, tags, title
    telegram_updated: (
        bool | None
    )  # None — черновик (TG не звался); False — TG не принял


@dataclass
class NextResult:
    uuid: str
    message_id: int | None
    telegram_link: str | None
    previous: dict | None
    as_draft: bool
    previous_post_updated: bool
    reused: bool  # опубликован существовавший черновик этого чтения


def _web():
    from routers import decision

    return decision


def _org_of(question: dict | None) -> str:
    from other.grist_tools import DEFAULT_ORG_NAME

    return (question or {}).get("ORG") or DEFAULT_ORG_NAME


def _is_published(row: dict | None) -> bool:
    return _web()._row_is_published(row)


async def _marked(body: str) -> str:
    """Автоматические пометки после ссылок на Sign Tools (перед постом и записью)."""
    from services.d2_marks import apply_marks

    return await apply_marks(body)


async def refresh_post(
    row: dict,
    question: dict,
    body: str,
    *,
    reading: int | None = None,
    status: str | None = None,
    tags: list[str] | None = None,
    links_url: tuple | None = None,
) -> bool | None:
    """Правка поста опубликованного чтения новым текстом — та же сборка,
    что при ручной правке; для фоновой актуализации пометок."""
    web = _web()
    if reading is None:
        reading = web._readings_int(row) or 1
    if status is None:
        status = row.get("STATUS") or ""
    if tags is None:
        tags = web.tags_from_cell(row.get("TAGS"))
    if links_url is None:
        _questions, question_data, _ = await web._load_question_tables()
        links_url = web._question_links(question["id"], question_data)
    return await _edit_post(
        question,
        reading=reading,
        status=status,
        body=body,
        tags=tags,
        links_url=links_url,
        uuid_url=row.get("UUID") or "",
        username=row.get("CREATED_BY") or "",
        message_id=web._row_telegram_link(row).rsplit("/", 1)[-1],
    )


async def question_backlink(reading_uuid: str | None) -> dict | None:
    """Вопрос чтения для страницы Sign Tools: организация, номер, тема, чтение,
    ссылка на пост. Только если текущий пользователь видит организацию вопроса;
    иначе None — без намёка на привязку."""
    if not reading_uuid:
        return None
    web = _web()
    questions, question_data, _ = await web._load_question_tables()
    reading = next((r for r in question_data if r.get("UUID") == reading_uuid), None)
    if reading is None:
        return None
    question = next(
        (q for q in questions if q.get("id") == reading.get("QUESTION_ID")), None
    )
    if question is None or _org_of(question) not in await web._user_visible_orgs():
        return None
    return {
        "org": _org_of(question),
        "number": question.get("NUMBER"),
        "title": question.get("TITLE") or "",
        "reading": reading.get("READING"),
        "uuid": reading_uuid,
        "telegram_link": reading.get("TELEGRAM_LINK") or "",
    }


def reading_is_open(status: str) -> bool:
    """Открытое чтение: статус содержит #active или #control."""
    return any(mark in (status or "") for mark in ("#active", "#control"))


async def _link_transactions(row_uuid: str, status: str, body: str) -> None:
    """Привязка транзакций чтения (t_transactions.d2_uuid) по ссылкам sign_tools
    в BODY. Только для открытых чтений; закрытые не трогаем. Сбой привязки
    не мешает публикации — в лог."""
    if not row_uuid or not reading_is_open(status):
        return
    from quart import current_app

    from services.transaction_service import TransactionService

    try:
        async with current_app.db_pool() as db_session:
            linked = await TransactionService(db_session).link_reading_transactions(
                row_uuid, body
            )
    except Exception as e:
        logger.error(f"D2: привязка транзакций чтения {row_uuid} не удалась: {e}")
    else:
        logger.info(f"D2: транзакции чтения {row_uuid}: привязано {len(linked)}")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


async def write_log(
    row: dict, question: dict, *, old_body: str, old_title: str, actor: Actor
) -> None:
    """Старая версия текста — в D2_QUESTION_LOG (ручное восстановление,
    если текст уничтожен). Лог пишется до правки строки."""
    from other.grist_tools import grist_manager, MTLGrist

    fields = {
        "UUID": row.get("UUID") or "",
        "QUESTION_ID": question["id"],
        "BODY": old_body,
        "TITLE": old_title,
        "EDITED_BY": actor.by,
        "EDITED_AT": utc_now_iso(),
        "SOURCE": actor.source,
    }
    await grist_manager.post_data(
        MTLGrist.D2_QUESTION_LOG, {"records": [{"fields": fields}]}
    )
    logger.info(
        f"D2 log: старая версия uuid={fields['UUID']} [{_org_of(question)}] "
        f"№{question.get('NUMBER')} by={actor.by} source={actor.source}"
    )


async def _send_post(
    question: dict,
    *,
    reading: int,
    status: str,
    body: str,
    tags: list[str],
    links_url: tuple,
    uuid_url: str,
    username: str,
) -> tuple[int | None, str | None]:
    """Новый пост чтения: rich, фолбэк — legacy. Канал не настроен —
    QuestionOpError(channel_missing). Возвращает (message_id, ссылка);
    message_id None — Telegram не принял."""
    web = _web()
    org = _org_of(question)
    channel = await web.resolve_channel(org, reading)
    if channel is None:
        raise QuestionOpError(
            "channel_missing", uuid=uuid_url, org=org, reading=reading
        )
    message_id = await web._d2_send_rich(
        channel,
        status,
        body,
        org=org,
        reading=reading,
        question_number=question.get("NUMBER"),
        links_url=links_url,
        uuid_url=uuid_url,
        username=username,
        tags=tags,
    )
    if message_id is None:
        text = web.get_full_text(
            status, body, links_url, uuid_url, username, reading, tags=tags
        )
        message_id = await web._d2_send_legacy(channel, text)
    if message_id is None:
        return None, None
    return message_id, f"https://t.me/c/{channel}/{message_id}"


async def _edit_post(
    question: dict,
    *,
    reading: int,
    status: str,
    body: str,
    tags: list[str],
    links_url: tuple,
    uuid_url: str,
    username: str,
    message_id: Any,
) -> bool:
    """Правка опубликованного поста: rich, фолбэк — обычный editMessageText.
    Никогда не отправляет новое сообщение. False — не получилось."""
    web = _web()
    channel = await web.resolve_channel(_org_of(question), reading)
    if channel is None:
        return False
    if await web._d2_edit_rich(
        channel,
        message_id,
        status,
        body,
        org=_org_of(question),
        reading=reading,
        question_number=question.get("NUMBER"),
        links_url=links_url,
        uuid_url=uuid_url,
        username=username,
        tags=tags,
    ):
        return True
    try:
        await web.skynet_bot.edit_message_text(
            chat_id=int(f"-100{channel}"),
            text=web.get_full_text(
                status, body, links_url, uuid_url, username, reading, tags=tags
            ),
            parse_mode=web.SULGUK_PARSE_MODE,
            disable_web_page_preview=True,
            message_id=int(message_id),
        )
        return True
    except Exception as e:
        logger.info(f"Error with telegram publishing: {e}")
        return False


async def _close_previous(
    question: dict,
    question_data: list[dict],
    *,
    reading: int,
    new_link: str | None,
) -> tuple[dict | None, bool]:
    """Прошлое чтение (решение владельца 2026-10-10): ❗️ #active → ☑️ #next
    в Grist и в его посте, со ссылкой на новое чтение в подвале. В чтениях
    1–2 #done не бывает, 🔇 #canceled и 🔂 #resign не трогаем.
    Возвращает (строка прошлого чтения — только если автостатус применён,
    обновлён ли его пост)."""
    web = _web()
    from other.grist_tools import grist_manager, MTLGrist

    previous = latest_published_below(question["id"], question_data, reading)
    if previous is None or previous.get("STATUS") != AUTO_STATUS_FROM:
        # Не #active (canceled, resign, next) — не трогаем; «предыдущего» для
        # вызывающего нет: предыдущее возвращается только когда автостатус
        # применён, иначе flash «не удалось обновить старый пост» врал бы.
        return None, False
    await grist_manager.patch_data(
        MTLGrist.QUESTION_DATA,
        {"records": [{"id": previous["id"], "fields": {"STATUS": AUTO_STATUS_TO}}]},
    )
    web._d2_invalidate_cache()
    logger.info(
        f"D2 reading change: autostatus id={previous['id']} "
        f"[{_org_of(question)}] №{question.get('NUMBER')} "
        f"{AUTO_STATUS_FROM} -> {AUTO_STATUS_TO}"
    )
    if not new_link:
        return previous, False
    previous_reading = web._readings_int(previous) or 1
    previous_channel = await web.resolve_channel(_org_of(question), previous_reading)
    if previous_channel is None:
        return previous, False
    links_url = list(web._question_links(question["id"], question_data))
    if 1 <= reading <= len(links_url):
        links_url[reading - 1] = (new_link,)
    edited = await web._d2_edit_rich(
        previous_channel,
        web._row_telegram_link(previous).rsplit("/", 1)[-1],
        AUTO_STATUS_TO,
        previous.get("BODY") or "",
        org=_org_of(question),
        reading=previous_reading,
        question_number=question.get("NUMBER"),
        links_url=tuple(links_url),
        uuid_url=previous.get("UUID") or "",
        username=previous.get("CREATED_BY") or "",
        # Пост прошлого чтения — со своими тегами.
        tags=web.tags_from_cell(previous.get("TAGS")),
    )
    logger.info(
        f"D2 reading change: правка поста прошлого чтения r={previous_reading} "
        f"message_id={web._row_telegram_link(previous).rsplit('/', 1)[-1]} -> "
        f"{AUTO_STATUS_TO}, ok={edited}"
    )
    return previous, edited


async def _reload(uuid: str) -> tuple[dict, dict]:
    """Свежие (строка чтения, вопрос) из Grist после записей."""
    row, question = await _web()._find_question_row(uuid)
    if row is None or question is None:
        raise QuestionOpError("question_not_found", uuid=uuid)
    return row, question


async def _patch_question(question: dict, fields: dict) -> None:
    from other.grist_tools import grist_manager, MTLGrist

    await grist_manager.patch_data(
        MTLGrist.QUESTIONS, {"records": [{"id": question["id"], "fields": fields}]}
    )
    _web()._d2_invalidate_cache()


async def _sync_question_reading(question: dict, reading: int) -> None:
    """D2_QUESTIONS.READING — текущее чтение вопроса: двигаем только вперёд
    (публикация чтения младше текущего его не понижает)."""
    web = _web()
    if reading > (web._readings_int(question) or 0):
        await _patch_question(question, {"READING": reading})


async def create_question(
    org: str,
    *,
    title: str,
    body: str,
    status: str,
    tags: list[str],
    reading: int,
    actor: Actor,
    number: int | None = None,
    as_draft: bool = False,
) -> CreateResult:
    """Новый вопрос: строка QUESTIONS + чтение QUESTION_DATA (CREATED_BY и
    UPDATED_AT — actor). Не черновик — сначала пост, затем строка со ссылкой;
    Telegram не принял — строка остаётся черновиком (как было в /d2/add).
    Ошибки: number_taken, reading_range, question_not_found."""
    web = _web()
    from other.grist_tools import grist_manager, MTLGrist, DEFAULT_ORG_NAME

    questions, question_data, _ = await web._load_question_tables()
    if number is None:
        number = web._org_next_number(questions, org)
    body = await _marked(body)
    same_numbers = {
        q["id"]
        for q in questions
        if str(q.get("NUMBER")) == str(number)
        and (q.get("ORG") or DEFAULT_ORG_NAME) == org
    }
    if same_numbers:
        existing = next(
            (r for r in question_data if r.get("QUESTION_ID") in same_numbers), None
        )
        raise QuestionOpError(
            "number_taken", number=number, uuid=(existing or {}).get("UUID") or ""
        )
    max_reading = web._org_readings(org) or 1
    if not 1 <= reading <= max_reading:
        raise QuestionOpError("reading_range", reading=reading, max=max_reading)

    new_uuid = uuid_lib.uuid4().hex
    created_at = utc_now_iso()
    message_id: int | None = None
    new_link: str | None = None
    if not as_draft:
        try:
            message_id, new_link = await _send_post(
                {"ORG": org, "NUMBER": number},
                reading=reading,
                status=status,
                body=body,
                tags=tags,
                links_url=(),
                uuid_url=new_uuid,
                username=actor.by,
            )
        except QuestionOpError as e:
            if e.code != "channel_missing":
                raise
            # Как в /d2/add: канал не настроен — вопрос сохраняется без поста.
            message_id = None

    await grist_manager.post_data(
        MTLGrist.QUESTIONS,
        {
            "records": [
                {
                    "fields": {
                        "NUMBER": number,
                        "TITLE": title,
                        "READING": reading,
                        "ORG": org,
                    }
                }
            ]
        },
    )
    web._d2_invalidate_cache()
    questions, question_data, _ = await web._load_question_tables()
    question = next(
        (
            q
            for q in questions
            if str(q.get("NUMBER")) == str(number)
            and (q.get("ORG") or DEFAULT_ORG_NAME) == org
        ),
        None,
    )
    if question is None:
        raise QuestionOpError("question_not_found", number=number)
    logger.info(
        f"D2 add: вопрос №{number} [{org}] создан, QUESTION_ID={question['id']}, "
        f"draft={bool(as_draft)} by={actor.by}"
    )

    fields: dict[str, Any] = {
        "QUESTION_ID": question["id"],
        "READING": reading,
        "UUID": new_uuid,
        "BODY": body,
        "EXTRA": "",
        "STATUS": status,
        "TAGS": web.tags_cell(tags),
        "CREATED_BY": actor.by,
        "CREATED_AT": created_at,
        "UPDATED_AT": created_at,
    }
    if message_id is not None and new_link is not None:
        fields["TELEGRAM_LINK"] = new_link
    await grist_manager.post_data(
        MTLGrist.QUESTION_DATA, {"records": [{"fields": fields}]}
    )
    web._d2_invalidate_cache()
    logger.info(
        f"D2 add: чтение reading={reading} uuid={new_uuid} "
        f"QUESTION_ID={question['id']} [{org}], "
        f"telegram_link={fields.get('TELEGRAM_LINK')!r}"
    )
    return CreateResult(new_uuid, number, question["id"], message_id, new_link)


async def publish_reading(row: dict, question: dict, actor: Actor) -> PublishResult:
    """Опубликовать существующее чтение. Черновик → пост; уже
    опубликованное (републикация — веб, секретарь) → правка поста, при
    сбое отправка заново. Успех → TELEGRAM_LINK и UPDATED_AT (публикация
    запускает окно правки). Предыдущему опубликованному чтению в
    ❗️ #active — ☑️ #next и ссылка на новое в подвале его поста — и при
    публикации черновика следующего чтения кнопкой (решение владельца
    2026-12-01), и при мгновенном переносе. Канал не настроен —
    QuestionOpError(channel_missing)."""
    web = _web()
    from other.grist_tools import grist_manager, MTLGrist

    org = _org_of(question)
    reading = web._readings_int(row) or 1
    row_uuid = row.get("UUID") or ""
    _questions, question_data, _ = await web._load_question_tables()
    links_url = web._question_links(question["id"], question_data)
    status = row.get("STATUS") or ""
    raw_body = row.get("BODY") or ""
    from services.d2_marks import lock_for

    async with lock_for(row_uuid):
        # Пометки после ссылок на Sign Tools: тот же текст уходит в пост и в Grist.
        body = await _marked(raw_body)
        if body != raw_body:
            await grist_manager.patch_data(
                MTLGrist.QUESTION_DATA,
                {"records": [{"id": row["id"], "fields": {"BODY": body}}]},
            )
            web._d2_invalidate_cache()
    tags = web.tags_from_cell(row.get("TAGS"))
    username = row.get("CREATED_BY") or ""
    old_link = web._row_telegram_link(row)
    was_published = web._row_is_published(row)
    logger.info(
        f"D2 publish: uuid={row_uuid} [{org}] №{question.get('NUMBER')} "
        f"r{reading} old_link={old_link!r} status={status!r} by={actor.by}"
    )

    if was_published:
        # Републикация: только rich-правка на месте (как раньше в /publish);
        # не вышло — пост мёртв или был не rich, отправка заново ниже.
        old_message_id = old_link.rsplit("/", 1)[-1]
        previous_channel = await web.resolve_channel(org, reading)
        edited = previous_channel is not None and await web._d2_edit_rich(
            previous_channel,
            old_message_id,
            status,
            body,
            org=org,
            reading=reading,
            question_number=question.get("NUMBER"),
            links_url=links_url,
            uuid_url=row_uuid,
            username=username,
            tags=tags,
        )
        if edited:
            await grist_manager.patch_data(
                MTLGrist.QUESTION_DATA,
                {
                    "records": [
                        {"id": row["id"], "fields": {"UPDATED_AT": utc_now_iso()}}
                    ]
                },
            )
            web._d2_invalidate_cache()
            await _link_transactions(row_uuid, status, body)
            return PublishResult(int(old_message_id), old_link, True, None, False)

    message_id, new_link = await _send_post(
        question,
        reading=reading,
        status=status,
        body=body,
        tags=tags,
        links_url=links_url,
        uuid_url=row_uuid,
        username=username,
    )
    if message_id is None:
        return PublishResult(None, None, was_published, None, False)

    fields: dict[str, Any] = {"UPDATED_AT": utc_now_iso()}
    if new_link != old_link:
        fields["TELEGRAM_LINK"] = new_link
    await grist_manager.patch_data(
        MTLGrist.QUESTION_DATA, {"records": [{"id": row["id"], "fields": fields}]}
    )
    web._d2_invalidate_cache()
    if new_link != old_link:
        logger.info(
            f"D2 publish: TELEGRAM_LINK обновлён id={row['id']}: "
            f"{old_link!r} -> {new_link!r}"
        )
    previous: dict | None = None
    previous_post_updated = False
    if not was_published:
        previous, previous_post_updated = await _close_previous(
            question, question_data, reading=reading, new_link=new_link
        )
        await _sync_question_reading(question, reading)
    await _link_transactions(row_uuid, status, body)
    return PublishResult(
        message_id, new_link, was_published, previous, previous_post_updated
    )


async def save_reading(
    row: dict,
    question: dict,
    *,
    body: str,
    status: str,
    tags: list[str],
    title: str,
    actor: Actor,
) -> SaveResult:
    """Правка того же чтения (черновик или опубликованное): старая версия
    текста — в лог (если тело или тема изменились), строка и UPDATED_AT —
    в Grist, опубликованное — правка поста в Telegram (без нового поста)."""
    web = _web()
    from other.grist_tools import grist_manager, MTLGrist

    org = _org_of(question)
    reading = web._readings_int(row) or 1
    old_body = row.get("BODY") or ""
    old_title = question.get("TITLE") or ""
    from services.d2_marks import lock_for

    async with lock_for(row.get("UUID") or ""):
        body = await _marked(body)
        changed = [
            name
            for name, old, new in (
                ("body", old_body, body),
                ("status", row.get("STATUS") or "", status),
                ("tags", web.tags_from_cell(row.get("TAGS")), list(tags)),
                ("title", old_title, title),
            )
            if old != new
        ]
        if "body" in changed or "title" in changed:
            await write_log(
                row, question, old_body=old_body, old_title=old_title, actor=actor
            )
        await grist_manager.patch_data(
            MTLGrist.QUESTION_DATA,
            {
                "records": [
                    {
                        "id": row["id"],
                        "fields": {
                            "BODY": body,
                            "STATUS": status,
                            "TAGS": web.tags_cell(tags),
                            "UPDATED_AT": utc_now_iso(),
                        },
                    }
                ]
            },
        )
        web._d2_invalidate_cache()
        if "title" in changed:
            await _patch_question(question, {"TITLE": title})
        await _sync_question_reading(question, reading)

    telegram_updated: bool | None = None
    if web._row_is_published(row) and not {"body", "status", "tags"} & set(changed):
        # Пост не менялся (правка только темы): Telegram не зови — он ответил
        # бы «message is not modified», а флеш «не прошла» врал бы.
        telegram_updated = True
    elif web._row_is_published(row):
        logger.info(
            f"D2 edit: uuid={row.get('UUID')} [{org}] №{question.get('NUMBER')} "
            f"r{reading} by={actor.by} source={actor.source} changed={changed}"
        )
        _questions, question_data, _ = await web._load_question_tables()
        links_url = web._question_links(question["id"], question_data)
        telegram_updated = await refresh_post(
            row,
            question,
            body,
            reading=reading,
            status=status,
            tags=tags,
            links_url=links_url,
        )
        await _link_transactions(row.get("UUID") or "", status, body)
    return SaveResult(changed, telegram_updated)


async def create_next_reading_draft(
    row: dict,
    question: dict,
    *,
    body: str,
    status: str,
    tags: list[str],
    title: str,
    reading: int,
    actor: Actor,
    owner: str | None = None,
) -> str:
    """Черновик следующего чтения того же вопроса (тот же номер). Автор
    нового чтения — actor; owner — когда перенос делает доверенное лицо
    автора (решение 2026-12-30): новое чтение остаётся на авторе вопроса,
    иначе автор терял бы права на него. Ошибки: reading_range, reading_exists
    (там уже опубликовано), draft_exists (черновик этого чтения уже есть —
    details ['row']). Тема вопроса меняется сразу, как в вебе. Возвращает uuid."""
    web = _web()
    from other.grist_tools import grist_manager, MTLGrist

    org = _org_of(question)
    max_reading = web._org_readings(org) or 1
    if not 1 <= reading <= max_reading:
        raise QuestionOpError("reading_range", reading=reading, max=max_reading)
    _, question_data, _ = await web._load_question_tables()
    siblings = question_rows(question["id"], question_data)
    if any(
        web._readings_int(r) == reading and web._row_is_published(r) for r in siblings
    ):
        raise QuestionOpError("reading_exists", reading=reading)
    draft = next(
        (
            r
            for r in siblings
            if web._readings_int(r) == reading and not web._row_is_published(r)
        ),
        None,
    )
    if draft is not None:
        raise QuestionOpError("draft_exists", reading=reading, row=draft)

    new_uuid = uuid_lib.uuid4().hex
    created_at = utc_now_iso()
    await grist_manager.post_data(
        MTLGrist.QUESTION_DATA,
        {
            "records": [
                {
                    "fields": {
                        "QUESTION_ID": question["id"],
                        "READING": reading,
                        "UUID": new_uuid,
                        "BODY": body,
                        "EXTRA": "",
                        "STATUS": status,
                        "TAGS": web.tags_cell(tags),
                        "CREATED_BY": owner or actor.by,
                        "CREATED_AT": created_at,
                        "UPDATED_AT": created_at,
                    }
                }
            ]
        },
    )
    web._d2_invalidate_cache()
    if title and title != (question.get("TITLE") or ""):
        await write_log(
            row,
            question,
            old_body=row.get("BODY") or "",
            old_title=question.get("TITLE") or "",
            actor=actor,
        )
        await _patch_question(question, {"TITLE": title})
    logger.info(
        f"D2 reading change: черновик-чтение r={reading} uuid={new_uuid} "
        f"создан QUESTION_ID={question['id']} [{org}] №{question.get('NUMBER')} "
        f"by={actor.by}"
    )
    return new_uuid


async def open_next_reading(
    row: dict,
    question: dict,
    *,
    body: str,
    status: str,
    tags: list[str],
    title: str,
    reading: int,
    as_draft: bool,
    actor: Actor,
    owner: str | None = None,
) -> NextResult:
    """Перенос вопроса в следующее чтение: черновик этого чтения уже есть —
    обновляется и (не as_draft) публикуется, дубль не плодится; иначе —
    новая строка с автором actor (owner — перенос доверенным лицом автора:
    строка и подвал поста остаются на авторе вопроса, решение 2026-12-30).
    Не as_draft: сначала пост, затем строка
    со ссылкой, затем автостатус прошлого чтения (без публикации — автостатуса
    нет). Ошибки: reading_range, reading_exists, channel_missing."""
    web = _web()
    from other.grist_tools import grist_manager, MTLGrist

    org = _org_of(question)
    max_reading = web._org_readings(org) or 1
    if not 1 <= reading <= max_reading:
        raise QuestionOpError("reading_range", reading=reading, max=max_reading)
    _, question_data, _ = await web._load_question_tables()
    siblings = question_rows(question["id"], question_data)
    if any(
        web._readings_int(r) == reading and web._row_is_published(r) for r in siblings
    ):
        raise QuestionOpError("reading_exists", reading=reading)
    draft = next(
        (
            r
            for r in siblings
            if web._readings_int(r) == reading and not web._row_is_published(r)
        ),
        None,
    )
    if draft is not None:
        await save_reading(
            draft,
            question,
            body=body,
            status=status,
            tags=tags,
            title=title,
            actor=actor,
        )
        draft_uuid = draft.get("UUID") or ""
        if as_draft:
            return NextResult(draft_uuid, None, None, None, True, False, True)
        # Строка и вопрос перечитываются: publish_reading берёт текст, статус
        # и теги поста из строки — словарь draft ещё до правки.
        draft, question = await _reload(draft_uuid)
        published = await publish_reading(draft, question, actor)
        return NextResult(
            draft_uuid,
            published.message_id,
            published.telegram_link,
            published.previous,
            False,
            published.previous_post_updated,
            True,
        )

    new_uuid = uuid_lib.uuid4().hex
    created_at = utc_now_iso()
    message_id: int | None = None
    new_link: str | None = None
    if not as_draft:
        try:
            message_id, new_link = await _send_post(
                question,
                reading=reading,
                status=status,
                body=body,
                tags=tags,
                links_url=web._question_links(question["id"], question_data),
                uuid_url=new_uuid,
                username=owner or actor.by,
            )
        except QuestionOpError as e:
            if e.code != "channel_missing":
                raise
            # Как в вебе: канал не настроен — чтение сохраняется без поста.
            message_id = None
    fields: dict[str, Any] = {
        "QUESTION_ID": question["id"],
        "READING": reading,
        "UUID": new_uuid,
        "BODY": body,
        "EXTRA": "",
        "STATUS": status,
        "TAGS": web.tags_cell(tags),
        "CREATED_BY": owner or actor.by,
        "CREATED_AT": created_at,
        "UPDATED_AT": created_at,
    }
    if message_id is not None and new_link is not None:
        fields["TELEGRAM_LINK"] = new_link
    await grist_manager.post_data(
        MTLGrist.QUESTION_DATA, {"records": [{"fields": fields}]}
    )
    web._d2_invalidate_cache()
    logger.info(
        f"D2 reading change: новое чтение r={reading} uuid={new_uuid} "
        f"QUESTION_ID={question['id']} [{org}] №{question.get('NUMBER')}, "
        f"link={fields.get('TELEGRAM_LINK')!r}"
    )
    previous: dict | None = None
    previous_post_updated = False
    if as_draft:
        logger.info(
            f"D2 reading change: новое чтение r={reading} сохранено КАК ЧЕРНОВИК "
            f"(без публикации, без автостатуса прошлого) uuid={new_uuid} [{org}] "
            f"№{question.get('NUMBER')}"
        )
    elif message_id is not None:
        previous, previous_post_updated = await _close_previous(
            question, question_data, reading=reading, new_link=new_link
        )
    if title and title != (question.get("TITLE") or ""):
        await write_log(
            row,
            question,
            old_body=row.get("BODY") or "",
            old_title=question.get("TITLE") or "",
            actor=actor,
        )
        await _patch_question(question, {"TITLE": title})
    await _sync_question_reading(question, reading)
    return NextResult(
        new_uuid, message_id, new_link, previous, as_draft, previous_post_updated, False
    )
