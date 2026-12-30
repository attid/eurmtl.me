"""MCP-совместимый JSON-RPC эндпоинт для AI-агентов.

Stateless: один POST = один вызов (initialize / tools/list / tools/call),
ответ — обычный JSON. Auth — Bearer-токен из t_api_tokens (см. routers/token.py).
Идентичность берётся из токена, права — те же функции, что у веба d2;
орги — видимость владельца ∩ привязка токена (пустая = все видимые).
"""

import json
from datetime import datetime, timezone
from typing import Any, Callable

from loguru import logger
from quart import Blueprint, Response, jsonify, request

from other.grist_tools import DEFAULT_ORG_NAME
from routers.decision import statuses
from routers.token import authenticate_bearer, parse_orgs, scope_allows
from services.d2_readings import (
    AUTO_STATUS_TO,
    EDIT_WINDOW,
    SOURCE_MCP,
    Actor,
    QuestionOpError,
    can_open_next_mcp,
    can_publish_mcp,
    can_update_mcp,
    create_question,
    editable_until,
    is_owner,
    next_reading_owner,
    publish_reading,
)

blueprint = Blueprint("mcp", __name__)

MCP_PROTOCOL_VERSION = "2024-11-05"
MCP_SERVER_INFO = {"name": "eurmtl-me", "version": "1.0.0"}

# Заполнен внизу файла: {имя: (описание, json_schema, handler)}
TOOLS: dict[str, tuple[str, dict, Callable]] = {}


def _rpc_result(req_id, result: dict) -> Response:
    return jsonify({"jsonrpc": "2.0", "id": req_id, "result": result})


def _rpc_error(req_id, code: int, message: str) -> Response:
    return jsonify(
        {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}
    )


class ToolError(Exception):
    """Ошибка вызова tool — уходит как JSON-RPC error, не как 500."""


# ---------------------------------------------------------------- Grist


async def _load_question_tables():
    """(questions, question_data) — единый loader веба (decision.py:489):
    один кеш, мутации MCP видны вебу сразу и наоборот."""
    from routers.decision import _load_question_tables as web_loader

    questions, question_data, _ = await web_loader()
    return questions, question_data


def _invalidate_cache() -> None:
    from routers.decision import _d2_invalidate_cache

    _d2_invalidate_cache()


def _question_org(q: dict) -> str:
    return q.get("ORG") or DEFAULT_ORG_NAME


# --------------------------------------------------------- Лимиты MCP

MCP_PUBLISH_PER_DAY = 4  # новых постов в сутки: новый вопрос или перенос чтения
MCP_EDIT_PUBLISHED_PER_DAY = 10  # правок опубликованного чтения в сутки


class DailyCounter:
    """Суточный счётчик на токен. В памяти процесса, при ребуте
    сбрасывается (решение владельца 2026-12-01: ребут раз в месяц, лимит —
    защита от спама, а не бизнес-правило; 2026-12-27: счётчик на токен, а не
    на владельца — агенты одного человека друг друга не блокируют); сутки
    по UTC. now — параметр для тестов (смена суток без моков)."""

    def __init__(self) -> None:
        self._counts: dict[tuple[str, str, str], int] = {}

    @staticmethod
    def _day(now: datetime | None) -> str:
        current = (
            now.astimezone(timezone.utc)
            if now is not None
            else datetime.now(timezone.utc)
        )
        return current.date().isoformat()

    def used(self, token_hash: str, key: str, now: datetime | None = None) -> int:
        return self._counts.get((token_hash, key, self._day(now)), 0)

    def take(
        self, token_hash: str, key: str, limit: int, now: datetime | None = None
    ) -> bool:
        """Занять слот, если лимит не исчерпан. Проверка и запись — без await
        между ними: параллельные вызовы одного токена не обходят лимит."""
        day = self._day(now)
        for stale in [k for k in self._counts if k[2] != day]:
            del self._counts[stale]  # вчерашние не копятся
        counter = (token_hash, key, day)
        if self._counts.get(counter, 0) >= limit:
            return False
        self._counts[counter] = self._counts.get(counter, 0) + 1
        return True

    def undo(self, token_hash: str, key: str, now: datetime | None = None) -> None:
        """Вернуть слот, когда операция не состоялась (Telegram не принял)."""
        counter = (token_hash, key, self._day(now))
        self._counts[counter] = max(0, self._counts.get(counter, 0) - 1)


mcp_counters = DailyCounter()


# ------------------------------------------------------- Права (как в вебе)


async def _allowed_orgs(tg_id: int, token_orgs: str | None) -> set:
    """Орги этого токена: видимые владельцу (decision._identity_orgs —
    секретарь орги или подписант MAIN_ADDRESS) ∩ привязка токена; пустая
    привязка — все видимые. Считается один раз на tools/call, дальше в tools —
    `org in allowed_orgs` без обращений к Grist."""
    from routers.decision import _identity_orgs

    visible = await _identity_orgs(tg_id)
    wanted = parse_orgs(token_orgs)
    return visible & wanted if wanted else visible


# --------------------------------------------------------- Хештеги поста

TAGS_DESC = (
    "Хештеги поста одной строкой через пробел: «#technical membership» "
    "(«#» можно не писать); буквы, цифры и «_», до 32 символов на тег, до 5 "
    "тегов. Уходят в конец строки статуса поста — после тега чтения, если "
    "он есть у орги, иначе сразу после статуса. "
    "Рекомендуется брать уже существующие теги (tags в d2_list_orgs, "
    "d2_list_questions и d2_get_question), новые создавать не рекомендуется."
)


def _tags_arg(args: dict) -> list[str] | None:
    """Аргумент tags → список тегов (правила и текст ошибки — как в вебе,
    routers.decision.parse_tags). None — аргумента нет: create пишет пусто,
    update не трогает, preview берёт теги строки."""
    from routers.decision import TAG_MAX_COUNT, TAG_MAX_LEN, TagError, parse_tags

    raw = args.get("tags")
    if raw is None:
        return None
    if not isinstance(raw, str):
        # Схема объявляет строку: число молча стало бы тегом «#123», список —
        # невнятной ошибкой про «['#a',».
        raise ToolError("поле 'tags' должно быть строкой")
    try:
        return parse_tags(raw)
    except TagError as e:
        raise ToolError(
            f"Хештег «{e}» не подходит: буквы, цифры и «_», "
            f"до {TAG_MAX_LEN} символов, до {TAG_MAX_COUNT} тегов."
        )


# ----------------------------------------------------------------- Tools


async def tool_d2_list_orgs(
    args: dict, tg_id: int, username: str, allowed_orgs: set, token_hash: str
) -> dict:
    from other import orgs_config
    from routers.decision import _org_tag_hints

    orgs = []
    for org in orgs_config.ORGS:
        if org.name not in allowed_orgs:
            continue
        # Теги вопросов орги — тот же список, что подсказки поля в вебе:
        # агент видит существующие теги и не плодит новые.
        orgs.append(
            {
                "name": org.name,
                "can_edit": True,
                "tags": await _org_tag_hints(org.name),
            }
        )
    return {"orgs": orgs}


async def tool_d2_list_questions(
    args: dict, tg_id: int, username: str, allowed_orgs: set, token_hash: str
) -> dict:
    org = str(args.get("org") or "")
    if org not in allowed_orgs:
        raise ToolError(f"org '{org}' недоступна")
    from routers.decision import _readings_int, tags_from_cell

    questions, question_data = await _load_question_tables()

    data_by_qid: dict[int, list] = {}
    for r in question_data:
        try:
            data_by_qid.setdefault(int(r["QUESTION_ID"]), []).append(r)
        except (TypeError, ValueError):
            continue  # пустая/битая ячейка QUESTION_ID в Grist

    result = []
    for q in questions:
        if _question_org(q) != org:
            continue
        readings = sorted(
            (r for r in data_by_qid.get(q["id"], []) if _readings_int(r) is not None),
            key=_readings_int,
        )
        last = readings[-1] if readings else {}
        result.append(
            {
                "number": q.get("NUMBER"),
                "title": q.get("TITLE") or "",
                "uuid": last.get("UUID") or "",
                "status": last.get("STATUS") or "",
                "tags": tags_from_cell(last.get("TAGS")),
                "is_draft": not (last.get("TELEGRAM_LINK") or ""),
                "readings": [(_readings_int(r) or 0) for r in readings],
            }
        )

    def _number_sort_key(val):
        if val is None:
            return (1, 0)
        try:
            return (0, int(val))
        except (TypeError, ValueError):
            return (0, 0)

    result.sort(key=lambda x: _number_sort_key(x["number"]))
    return {"org": org, "questions": result}


async def _find_reading(uuid_: str, what: str = "чтение"):
    """(строка QUESTION_DATA, вопрос, question_data) по UUID чтения."""
    questions, question_data = await _load_question_tables()
    row = next((r for r in question_data if r.get("UUID") == uuid_), None)
    question = next(
        (
            q
            for q in questions
            if row is not None and str(q.get("id")) == str(row.get("QUESTION_ID"))
        ),
        None,
    )
    if row is None or question is None:
        raise ToolError(f"{what} с uuid '{uuid_}' не найдено")
    return row, question, question_data


def _latest_published_reading(question, question_data, exclude_uuid: str) -> int:
    """Номер наибольшего опубликованного чтения вопроса (0 — нет)."""
    from routers.decision import _readings_int, _row_is_published

    return max(
        (
            _readings_int(r) or 0
            for r in question_data
            if str(r.get("QUESTION_ID")) == str(question["id"])
            and r.get("UUID") != exclude_uuid
            and _row_is_published(r)
        ),
        default=0,
    )


def _publish_blocker(
    row: dict,
    question: dict,
    question_data: list,
    username: str,
    is_delegate: bool = False,
) -> str:
    """Почему чтение нельзя опубликовать через MCP: not_owner / already_published
    / reading_past (не старше опубликованного) / '' — можно. Один предикат для
    d2_get_question (can_publish) и d2_publish — права на слуху и в гейте
    не расходятся. Публикует автор или его доверенное лицо (2026-12-30)."""
    from routers.decision import _readings_int

    allowed, reason = can_publish_mcp(row, username, is_delegate=is_delegate)
    if not allowed:
        return reason
    reading = _readings_int(row) or 1
    latest = _latest_published_reading(
        question, question_data, exclude_uuid=row.get("UUID") or ""
    )
    if reading <= latest:
        return "reading_past"
    return ""


def _op_error_text(e: QuestionOpError, org: str) -> str:
    """QuestionOpError сервиса → текст ToolError (как раньше в MCP)."""
    if e.code == "number_taken":
        return f"номер {e.details['number']} в org '{org}' уже занят"
    if e.code == "reading_range":
        return (
            f"reading {e.details['reading']} вне диапазона org '{org}' "
            f"(max={e.details['max']})"
        )
    if e.code == "reading_exists":
        return f"чтение {e.details['reading']} у вопроса уже опубликовано"
    if e.code == "draft_exists":
        uuid_ = e.details["row"].get("UUID")
        return (
            f"черновик чтения {e.details['reading']} уже существует, uuid={uuid_} "
            f"— правьте его через d2_update_draft"
        )
    if e.code == "channel_missing":
        return "канал Telegram для этой организации и чтения не настроен"
    return e.code


def _int_arg(args: dict, name: str, default: int | None = None) -> int | None:
    raw = args.get(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except (TypeError, ValueError):
        raise ToolError(f"'{name}' должен быть целым числом, получено: {raw!r}")


async def tool_d2_get_question(
    args: dict, tg_id: int, username: str, allowed_orgs: set, token_hash: str
) -> dict:
    uuid_ = str(args.get("uuid") or "").strip()
    if not uuid_:
        raise ToolError("поле 'uuid' обязательно")
    row, question, question_data = await _find_reading(uuid_)
    org = _question_org(question)
    if org not in allowed_orgs:
        # Существование чужого вопроса не палим (как decision.py:565): текст
        # тот же, что у «нет такого uuid».
        raise ToolError(f"чтение с uuid '{uuid_}' не найдено")
    from routers.decision import (
        _is_delegate,
        _is_org_secretary_id,
        _org_readings,
        _readings_int,
        tags_from_cell,
    )

    # Все чтения вопроса (как readings_nav в вебе, decision.py:573-580):
    # при смене reading веб создаёт новую строку с новым UUID, старая остаётся.
    rows = [
        r for r in question_data if str(r.get("QUESTION_ID")) == str(question["id"])
    ]
    rows.sort(key=lambda r: _readings_int(r) or 0)
    # Секретарь — право на любую строку орги; доверенное лицо — на строки
    # своего автора (решение владельца 2026-12-30).
    is_secretary = await _is_org_secretary_id(org, tg_id)
    readings = []
    for r in rows:
        until = editable_until(r)
        is_delegate = await _is_delegate(org, r, tg_id)
        readings.append(
            {
                "uuid": r.get("UUID"),
                "reading": _readings_int(r),
                "body": r.get("BODY") or "",
                "status": r.get("STATUS") or "",
                "tags": tags_from_cell(r.get("TAGS")),
                "created_by": r.get("CREATED_BY") or "",
                "created_at": r.get("CREATED_AT") or "",
                "updated_at": r.get("UPDATED_AT") or "",
                "telegram_link": r.get("TELEGRAM_LINK") or "",
                "is_draft": not (r.get("TELEGRAM_LINK") or ""),
                # Права агенту заранее — меньше обречённых вызовов.
                "is_owner": is_owner(r, username),
                "can_update": can_update_mcp(
                    r, username, is_secretary=is_secretary, is_delegate=is_delegate
                )[0],
                "can_publish": _publish_blocker(
                    r, question, question_data, username, is_delegate
                )
                == "",
                # None — черновик (правится без окна) или нет часов.
                "editable_until": until.isoformat() if until else None,
            }
        )
    # Перенос: от последнего чтения; следующее существует только внутри
    # числа чтений орги.
    latest = rows[-1] if rows else None
    next_reading = (_readings_int(latest) or 0) + 1 if latest else None
    if next_reading is not None and next_reading > (_org_readings(org) or 1):
        next_reading = None
    return {
        "org": org,
        "number": question.get("NUMBER"),
        "title": question.get("TITLE") or "",
        "readings": readings,
        "next_reading": next_reading,
        "can_open_next_reading": bool(
            latest is not None
            and next_reading is not None
            and can_open_next_mcp(
                latest,
                username,
                is_delegate=await _is_delegate(org, latest, tg_id),
            )[0]
        ),
    }


async def tool_d2_create_draft(
    args: dict, tg_id: int, username: str, allowed_orgs: set, token_hash: str
) -> dict:
    parent_uuid = str(args.get("parent_uuid") or "").strip()
    if parent_uuid:
        return await _create_next_reading_draft(
            args, tg_id, username, allowed_orgs, parent_uuid
        )

    org = str(args.get("org") or "")
    title = str(args.get("title") or "").strip()
    body = str(args.get("body") or "")
    if not title:
        raise ToolError("поле 'title' обязательно")
    if org not in allowed_orgs:
        raise ToolError(f"org '{org}' недоступна")

    number = _int_arg(args, "number")
    if number is not None and number < 1:
        raise ToolError(f"номер вопроса должен быть >= 1, получено: {number}")
    reading = _int_arg(args, "reading", default=1)
    tags = _tags_arg(args) or []
    actor = Actor(tg_id, username, SOURCE_MCP)
    try:
        created = await create_question(
            org,
            title=title,
            body=body,
            status="❗️ #active",
            tags=tags,
            reading=reading,  # type: ignore[arg-type]
            actor=actor,
            number=number,
            as_draft=True,
        )
    except QuestionOpError as e:
        raise ToolError(_op_error_text(e, org))
    logger.info(
        f"MCP d2_create_draft: №{created.number} [{org}] r={reading} "
        f"uuid={created.uuid} by @{username} (tg_id={tg_id})"
    )
    return {
        "uuid": created.uuid,
        "number": created.number,
        "org": org,
        "reading": reading,
    }


async def _create_next_reading_draft(
    args: dict, tg_id: int, username: str, allowed_orgs: set, parent_uuid: str
) -> dict:
    """Черновик следующего чтения того же вопроса (перенос без публикации):
    d2_create_draft с parent_uuid — uuid текущего чтения. Вопрос тот же
    (номер, тема по умолчанию); автор нового чтения — владелец токена, кроме
    доверенного лица автора: то открывает чтение на авторе вопроса."""
    from routers.decision import _is_delegate, _readings_int, statuses
    from services.d2_readings import create_next_reading_draft

    if args.get("org") or args.get("number") is not None:
        raise ToolError(
            "с parent_uuid поля org и number не нужны: чтение создаётся в том же вопросе"
        )
    row, question, question_data = await _find_reading(parent_uuid)
    org = _question_org(question)
    is_delegate = await _is_delegate(org, row, tg_id)
    if (
        org not in allowed_orgs
        or not can_open_next_mcp(row, username, is_delegate=is_delegate)[0]
    ):
        # Существование чужого вопроса не палим (как decision.py:565).
        raise ToolError(f"чтение с uuid '{parent_uuid}' не найдено")
    body = str(args.get("body") or "")
    if not body:
        raise ToolError("поле 'body' обязательно")
    current = _readings_int(row) or 1
    reading = _int_arg(args, "reading")
    if reading is None:
        reading = current + 1
    latest = _latest_published_reading(question, question_data, exclude_uuid="")
    if latest > 0 and reading <= latest:
        raise ToolError(
            f"reading должен быть больше {latest}: у вопроса уже опубликовано чтение {latest}"
        )
    status = str(args["status"]) if args.get("status") is not None else "❗️ #active"
    if status not in statuses:
        raise ToolError(
            f"недопустимый статус '{status}', разрешены: {', '.join(statuses)}"
        )
    clean_title = (
        str(args["title"]).strip()
        if args.get("title") is not None
        else question.get("TITLE") or ""
    )
    if not clean_title:
        raise ToolError("поле 'title' не может быть пустым")
    tags = _tags_arg(args) or []
    try:
        new_uuid = await create_next_reading_draft(
            row,
            question,
            body=body,
            status=status,
            tags=tags,
            title=clean_title,
            reading=reading,  # type: ignore[arg-type]
            actor=Actor(tg_id, username, SOURCE_MCP),
            owner=next_reading_owner(row, username, is_delegate),
        )
    except QuestionOpError as e:
        raise ToolError(_op_error_text(e, org))
    logger.info(
        f"MCP d2_create_draft(parent): №{question.get('NUMBER')} [{org}] "
        f"r={reading} uuid={new_uuid} parent={parent_uuid} by @{username}"
    )
    return {
        "uuid": new_uuid,
        "number": question.get("NUMBER"),
        "org": org,
        "reading": reading,
    }


async def tool_d2_publish(
    args: dict, tg_id: int, username: str, allowed_orgs: set, token_hash: str
) -> dict:
    """Опубликовать свой черновик (или черновик автора, доверившего вам
    вопрос): новый вопрос → пост; следующее чтение →
    пост + прошлое чтение в ☑️ #next со ссылкой. Републикация удалённого
    поста — не здесь (секретарь, через веб)."""
    uuid_ = str(args.get("uuid") or "").strip()
    if not uuid_:
        raise ToolError("поле 'uuid' обязательно")
    from routers.decision import _is_delegate, _readings_int

    row, question, question_data = await _find_reading(uuid_)
    org = _question_org(question)
    reason = _publish_blocker(
        row,
        question,
        question_data,
        username,
        await _is_delegate(org, row, tg_id),
    )
    if org not in allowed_orgs or reason == "not_owner":
        # Существование чужого вопроса не палим (как decision.py:565).
        raise ToolError(f"чтение с uuid '{uuid_}' не найдено")
    if reason == "already_published":
        raise ToolError(
            "это чтение уже опубликовано; републикация удалённого поста — через веб"
        )
    reading = _readings_int(row) or 1
    if reason == "reading_past":
        latest = _latest_published_reading(question, question_data, exclude_uuid=uuid_)
        raise ToolError(
            f"чтение {reading} не старше опубликованного ({latest}) — опубликовать нельзя"
        )
    # Слот лимита занимает ДО сетевых вызовов (параллельные вызовы одного
    # токена не обходят лимит) и возвращается, если публикация не состоялась.
    if not mcp_counters.take(token_hash, "publish", MCP_PUBLISH_PER_DAY):
        raise ToolError(
            f"лимит публикаций исчерпан ({MCP_PUBLISH_PER_DAY} в сутки); "
            f"продолжите завтра или через веб"
        )
    try:
        result = await publish_reading(
            row, question, Actor(tg_id, username, SOURCE_MCP)
        )
    except Exception as e:
        # Слот возвращается при любом сбое (Grist, сеть, канал).
        mcp_counters.undo(token_hash, "publish")
        if isinstance(e, QuestionOpError):
            raise ToolError(_op_error_text(e, org))
        raise
    if result.message_id is None:
        mcp_counters.undo(token_hash, "publish")
        raise ToolError("Публикация в Telegram не прошла — чтение осталось черновиком")
    previous = None
    if result.previous is not None:
        previous = {
            "reading": _readings_int(result.previous),
            "status": AUTO_STATUS_TO,
            "post_updated": result.previous_post_updated,
        }
    logger.info(
        f"MCP d2_publish: uuid={uuid_} [{org}] r={reading} "
        f"message_id={result.message_id} by @{username} (tg_id={tg_id})"
    )
    return {
        "uuid": uuid_,
        "telegram_link": result.telegram_link,
        "previous_reading": previous,
    }


async def tool_d2_update_draft(
    args: dict, tg_id: int, username: str, allowed_orgs: set, token_hash: str
) -> dict:
    """Правка чтения: своё (или своего автора, доверившего вам вопрос) —
    без ограничений; секретарь орги — любое чтение орги (решение владельца
    2026-12-30). Черновик — без окна, опубликованное — в окне EDIT_WINDOW от
    последнего сохранения (тело/тема/теги/статус; пост в Telegram правится)."""
    from routers.decision import (
        _row_rights,
        _row_is_published,
        statuses,
        tags_from_cell,
    )
    from services.d2_readings import save_reading

    uuid_ = str(args.get("uuid") or "").strip()
    if not uuid_:
        raise ToolError("поле 'uuid' обязательно")
    row, question, _ = await _find_reading(uuid_)
    org = _question_org(question)
    is_secretary, is_delegate = await _row_rights(org, row, tg_id)
    allowed, reason, until = can_update_mcp(
        row, username, is_secretary=is_secretary, is_delegate=is_delegate
    )
    if org not in allowed_orgs or reason == "not_owner":
        # Существование чужого вопроса не палим (как decision.py:565).
        raise ToolError(f"чтение с uuid '{uuid_}' не найдено")
    if reason == "window_closed":
        when = f" (окно закрылось {until.date().isoformat()})" if until else ""
        raise ToolError(
            f"окно правки опубликованного чтения закрыто{when}: агент правит чтение "
            f"{EDIT_WINDOW.days} дней после последнего сохранения; "
            f"продлить — сохраните вопрос через веб"
        )
    published = _row_is_published(row)
    body = str(args["body"]) if args.get("body") is not None else row.get("BODY") or ""
    status = row.get("STATUS") or ""
    updated: list[str] = []
    if args.get("status") is not None:
        status = str(args["status"])
        if status not in statuses:
            raise ToolError(
                f"недопустимый статус '{status}', разрешены: {', '.join(statuses)}"
            )
    tags: list[str] | None = _tags_arg(args)
    clean_title = (
        str(args["title"]).strip()
        if ("title" in args and args["title"] is not None)
        else None
    )
    if clean_title is not None and not clean_title:
        raise ToolError("поле 'title' не может быть пустым")
    if args.get("body") is not None:
        updated.append("BODY")
    if args.get("status") is not None:
        updated.append("STATUS")
    if tags is not None:
        updated.append("TAGS")
    if clean_title is not None:
        updated.append("title")
    if not updated:
        return {"uuid": uuid_, "updated": []}
    # Слот лимита — после валидации аргументов (отказ не списывает лимит) и до
    # записи (см. d2_publish), возвращается при сбое.
    if published and not mcp_counters.take(
        token_hash, "edit_published", MCP_EDIT_PUBLISHED_PER_DAY
    ):
        raise ToolError(
            f"лимит правок опубликованного исчерпан ({MCP_EDIT_PUBLISHED_PER_DAY} в сутки)"
        )
    try:
        result = await save_reading(
            row,
            question,
            body=body,
            status=status,
            tags=tags if tags is not None else tags_from_cell(row.get("TAGS")),
            title=clean_title
            if clean_title is not None
            else question.get("TITLE") or "",
            actor=Actor(tg_id, username, SOURCE_MCP),
        )
    except Exception:
        if published:
            mcp_counters.undo(token_hash, "edit_published")
        raise
    logger.info(f"MCP d2_update_draft: uuid={uuid_} [{org}] by @{username} {updated}")
    out: dict[str, Any] = {"uuid": uuid_, "updated": updated}
    if published:
        # False — Grist сохранён, пост в Telegram не изменён (как флеш веба).
        out["telegram_updated"] = result.telegram_updated
    return out


async def tool_d2_preview(
    args: dict, tg_id: int, username: str, allowed_orgs: set, token_hash: str
) -> dict:
    """Предпросмотр поста: HTML в том виде, в каком его соберёт публикация
    (_d2_post_html — тот же источник, что веб /d2/preview). Ничего не пишет:
    ни Grist, ни Telegram. Режимы — как в вебе: uuid — существующее чтение
    (тело, статус, чтение и теги строки, если не переопределены; в подвале —
    ссылки других чтений; иное reading — как новое чтение); без uuid — новый
    вопрос (org, body обязательны)."""
    from routers.decision import (
        PREVIEW_UUID_PLACEHOLDER,
        _d2_post_html,
        _org_readings,
        _question_links,
        _readings_int,
        _row_is_published,
        statuses,
        tags_from_cell,
    )

    status_arg = str(args["status"]) if args.get("status") is not None else None
    if status_arg is not None and status_arg not in statuses:
        raise ToolError(
            f"недопустимый статус '{status_arg}', разрешены: {', '.join(statuses)}"
        )
    links_url = (None, None, None)
    preview_uuid = PREVIEW_UUID_PLACEHOLDER
    author = "@" + username
    is_draft = True
    same_reading = False

    uuid_ = str(args.get("uuid") or "").strip()
    if uuid_:
        questions, question_data = await _load_question_tables()
        row = next((r for r in question_data if r.get("UUID") == uuid_), None)
        question = next(
            (
                q
                for q in questions
                if row is not None and str(q.get("id")) == str(row.get("QUESTION_ID"))
            ),
            None,
        )
        if row is None or question is None:
            raise ToolError(f"чтение с uuid '{uuid_}' не найдено")
        org = _question_org(question)
        if org not in allowed_orgs:
            # Существование чужого вопроса не палим (как decision.py:565).
            raise ToolError(f"чтение с uuid '{uuid_}' не найдено")
        links_url = _question_links(question["id"], question_data)
        body = (
            str(args["body"]) if args.get("body") is not None else row.get("BODY") or ""
        )
        status = status_arg if status_arg is not None else row.get("STATUS") or ""
        tags = _tags_arg(args)
        if tags is None:
            # Теги строки — с ними «Опубликовать» соберёт пост (она форму не шлёт).
            tags = tags_from_cell(row.get("TAGS"))
        row_reading = _readings_int(row) or 1
        raw_reading = args.get("reading")
        if raw_reading is None:
            reading = row_reading
        else:
            try:
                reading = int(raw_reading)
            except (TypeError, ValueError):
                raise ToolError(
                    f"'reading' должен быть целым числом, получено: {raw_reading!r}"
                )
        same_reading = reading == row_reading
        if same_reading:
            # Правка того же чтения: ссылка и автор — как у поста.
            preview_uuid = uuid_
            author = row.get("CREATED_BY") or ""
            is_draft = not _row_is_published(row)
    else:
        org = str(args.get("org") or "")
        body = str(args.get("body") or "")
        if not body:
            raise ToolError("поле 'body' обязательно")
        if org not in allowed_orgs:
            raise ToolError(f"org '{org}' недоступна")
        status = status_arg or "❗️ #active"
        tags = _tags_arg(args) or []
        raw_reading = args.get("reading")
        try:
            reading = 1 if raw_reading is None else int(raw_reading)
        except (TypeError, ValueError):
            raise ToolError(
                f"'reading' должен быть целым числом, получено: {raw_reading!r}"
            )

    max_reading = _org_readings(org) or 1
    if not same_reading and not 1 <= reading <= max_reading:
        raise ToolError(
            f"reading {reading} вне диапазона org '{org}' (max={max_reading})"
        )
    html = _d2_post_html(
        status,
        body,
        org=org,
        reading=reading,
        links_url=links_url,
        uuid_url=preview_uuid,
        username=author,
        tags=tags,
    )
    logger.info(
        f"MCP d2_preview: uuid={uuid_ or '-'} [{org}] by @{username} (tg_id={tg_id})"
    )
    return {"html": html, "is_draft": is_draft}


# ------------------------------------------------------------- Реестр

TOOLS_LIST = [
    (
        "d2_list_orgs",
        "Организации (воркспейсы), доступные этому токену. Вызывай первым, "
        "чтобы узнать допустимые значения параметра org остальных tools. "
        "tags — хештеги, уже используемые в вопросах орги (по частоте): "
        "рекомендуется брать их, а не создавать новые.",
        {"type": "object", "properties": {}, "required": []},
        tool_d2_list_orgs,
    ),
    (
        "d2_list_questions",
        "Список вопросов организации: номер, тема, статус, хештеги последнего "
        "чтения, черновик ли, чтения. Черновик — вопрос без публикации в "
        "Telegram.",
        {
            "type": "object",
            "properties": {
                "org": {
                    "type": "string",
                    "description": "имя организации из d2_list_orgs",
                }
            },
            "required": ["org"],
        },
        tool_d2_list_questions,
    ),
    (
        "d2_get_question",
        "Полные данные вопроса по uuid (uuid из d2_list_questions): все "
        "чтения с телом (HTML), статусами, хештегами, автором, датой "
        "последнего сохранения (updated_at) и правами агента заранее: "
        "is_owner, can_update, can_publish, editable_until (окно правки "
        "опубликованного чтения; null — черновик или окно закрыто). "
        "next_reading и can_open_next_reading — можно ли перенести вопрос "
        "в следующее чтение (d2_create_draft с parent_uuid).",
        {
            "type": "object",
            "properties": {
                "uuid": {"type": "string", "description": "UUID чтения вопроса"}
            },
            "required": ["uuid"],
        },
        tool_d2_get_question,
    ),
    (
        "d2_create_draft",
        "Создать черновик вопроса (НЕ уходит в Telegram). title — короткая "
        "тема; body — HTML: каждый абзац обёрнут в свой <p>...</p>, "
        "plain-переносы \\n не визуализируются и текст без тегов склеится "
        "в один абзац. Разделы: <p><b>Предложение:</b> ...</p> и "
        "<p><b>Обоснование:</b> ...</p> (обязательны), при необходимости "
        "<p><b>Примечание:</b> ...</p> и <p><b>Имплементация:</b> ...</p>. "
        "number — необязательно (по умолчанию следующий "
        "свободный); reading — необязательно (по умолчанию 1); tags — "
        "необязательно (хештеги поста). Как будет выглядеть пост — d2_preview. "
        "Возвращает uuid. С parent_uuid (uuid текущего чтения своего вопроса "
        "или вопроса, автор которого доверил его вам) "
        "— черновик СЛЕДУЮЩЕГО чтения того же вопроса (перенос: тот же номер, "
        "тема по умолчанию — тема вопроса, body обязателен; reading — по "
        "умолчанию следующее, можно и любое старше опубликованных — например, "
        "сразу третье); org и number тогда не нужны. Опубликовать — "
        "d2_publish.",
        {
            "type": "object",
            "properties": {
                "org": {"type": "string"},
                "parent_uuid": {
                    "type": "string",
                    "description": "uuid текущего чтения своего вопроса — "
                    "для черновика следующего чтения (перенос)",
                },
                "title": {"type": "string"},
                "body": {
                    "type": "string",
                    "description": "HTML; каждый абзац в своём <p>...</p> "
                    "(plain \\n не визуализируются). Разделы <p><b>Предложение:"
                    "</b> ...</p> и <p><b>Обоснование:</b> ...</p> обязательны.",
                },
                "number": {"type": "integer"},
                "reading": {"type": "integer"},
                "status": {
                    "type": "string",
                    "description": "Только с parent_uuid — статус черновика "
                    "следующего чтения (по умолчанию '❗️ #active').",
                    "enum": list(statuses),
                },
                "tags": {"type": "string", "description": TAGS_DESC},
            },
            # С parent_uuid org и title не нужны (org запрещён, title — по
            # умолчанию тема вопроса): обязательность проверяет сервер.
            "required": ["body"],
        },
        tool_d2_create_draft,
    ),
    (
        "d2_publish",
        "Опубликовать Свой черновик в Telegram (или черновик автора, "
        "доверившего вам вопрос; перед публикацией — "
        "d2_preview). Новый вопрос → пост в канале чтения; черновик "
        "следующего чтения → пост, а прошлое чтение в ❗️ #active получает "
        "☑️ #next и ссылку на новое в подвале своего поста (перенос без "
        "окна). Чужое не публикуется; уже опубликованное и републикация "
        "удалённого поста — через веб. Лимит: не более "
        + str(MCP_PUBLISH_PER_DAY)
        + " публикаций в сутки. Возвращает uuid, telegram_link, "
        "previous_reading (reading, status, post_updated) или null.",
        {
            "type": "object",
            "properties": {"uuid": {"type": "string", "description": "UUID черновика"}},
            "required": ["uuid"],
        },
        tool_d2_publish,
    ),
    (
        "d2_update_draft",
        "Править чтение по uuid: своё, своего автора (доверил вам вопрос) "
        "или — секретарю орги — любое чтение орги. title (тема), body (HTML, абзацы "
        "<p>...</p> — как в d2_create_draft), status, tags (пустая строка "
        "убирает теги). status — ровно одна из строк: '❗️ #active', '☑️ #next', "
        "'✅ #done', '🔂 #resign', '‼️ #control', '🔇 #canceled' (с эмодзи, как "
        "написано). Черновик правится без ограничений; опубликованное — "
        "только "
        + str(EDIT_WINDOW.days)
        + " дней после последнего сохранения (editable_until в "
        "d2_get_question), пост в Telegram правится; любое сохранение "
        "(и агента) начинает окно заново. Чужое (не своё и не доверенное) не "
        "правится; секретарь орги правит любое чтение своей орги. Как будет "
        "выглядеть пост после правки — "
        "d2_preview. Для опубликованного возвращает telegram_updated (false — "
        "Grist сохранён, пост в Telegram не изменён).",
        {
            "type": "object",
            "properties": {
                "uuid": {"type": "string"},
                "title": {"type": "string"},
                "body": {
                    "type": "string",
                    "description": "HTML; каждый абзац в своём <p>...</p> "
                    "(plain \\n не визуализируются). Разделы как в "
                    "d2_create_draft.",
                },
                "status": {
                    "type": "string",
                    "enum": [
                        "❗️ #active",
                        "☑️ #next",
                        "✅ #done",
                        "🔂 #resign",
                        "‼️ #control",
                        "🔇 #canceled",
                    ],
                },
                "tags": {"type": "string", "description": TAGS_DESC},
            },
            "required": ["uuid"],
        },
        tool_d2_update_draft,
    ),
    (
        "d2_preview",
        "Предпросмотр поста — HTML в том виде, в каком его соберёт публикация "
        "в Telegram. Ничего не пишет. Два режима: новый вопрос — org, body "
        "(обязательны), необязательные status (по умолчанию '❗️ #active'), "
        "reading (по умолчанию 1), tags; существующий вопрос — uuid: берёт "
        "тело, статус, чтение и теги строки (можно переопределить теми же "
        "полями; другое reading — как новое чтение), в подвале — ссылки "
        "других чтений. Возвращает html и is_draft.",
        {
            "type": "object",
            "properties": {
                "uuid": {
                    "type": "string",
                    "description": "UUID чтения существующего вопроса "
                    "(из d2_list_questions)",
                },
                "org": {
                    "type": "string",
                    "description": "имя организации из d2_list_orgs — для нового вопроса",
                },
                "body": {
                    "type": "string",
                    "description": "HTML; каждый абзац в своём <p>...</p> "
                    "(plain \\n не визуализируются). Разделы как в "
                    "d2_create_draft.",
                },
                "status": {
                    "type": "string",
                    "enum": [
                        "❗️ #active",
                        "☑️ #next",
                        "✅ #done",
                        "🔂 #resign",
                        "‼️ #control",
                        "🔇 #canceled",
                    ],
                },
                "reading": {"type": "integer"},
                "tags": {"type": "string", "description": TAGS_DESC},
            },
            "required": [],
        },
        tool_d2_preview,
    ),
]

TOOLS = {name: (desc, schema, fn) for name, desc, schema, fn in TOOLS_LIST}

# ------------------------------------------------------------- JSON-RPC


async def _handle(
    req: dict,
    tg_id: int,
    username: str,
    scope: str,
    token_orgs: str | None,
    token_hash: str,
):
    method = req.get("method")
    req_id = req.get("id")

    if method == "initialize":
        return _rpc_result(
            req_id,
            {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": MCP_SERVER_INFO,
            },
        )

    if method == "tools/list":
        return _rpc_result(
            req_id,
            {
                "tools": [
                    {"name": n, "description": d, "inputSchema": s}
                    for n, (d, s, _fn) in TOOLS.items()
                ]
            },
        )

    if method == "tools/call":
        params = req.get("params")
        if not isinstance(params, dict):
            return _rpc_error(req_id, -32602, "params must be an object")
        name = params.get("name")
        tool = TOOLS.get(name)
        if tool is None:
            return _rpc_error(req_id, -32602, f"unknown tool: {name}")
        _desc, _schema, fn = tool
        if not scope_allows(scope, "d2"):
            return _rpc_error(req_id, -32602, f"token scope does not allow {name}")
        raw_args = params.get("arguments")
        if raw_args is None:
            args = {}
        elif not isinstance(raw_args, dict):
            return _rpc_error(req_id, -32602, "arguments must be an object")
        else:
            args = raw_args
        try:
            allowed_orgs = await _allowed_orgs(tg_id, token_orgs)
            result = await fn(args, tg_id, username, allowed_orgs, token_hash)
        except ToolError as e:
            return _rpc_result(
                req_id,
                {"content": [{"type": "text", "text": str(e)}], "isError": True},
            )
        except Exception as e:
            # Сбой Grist/сети/парсинга — ошибка tool, не 500.
            logger.exception(f"MCP tool {name} failed for @{username}")
            return _rpc_result(
                req_id,
                {
                    "content": [{"type": "text", "text": f"error: {e}"}],
                    "isError": True,
                },
            )
        return _rpc_result(
            req_id,
            {
                "content": [
                    {"type": "text", "text": json.dumps(result, ensure_ascii=False)}
                ],
            },
        )

    return _rpc_error(req_id, -32601, f"method not found: {method}")


@blueprint.route("/mcp", methods=("POST",))
async def mcp_endpoint():
    token = await authenticate_bearer(request.headers.get("Authorization"))
    if token is None:
        return jsonify({"error": "unauthorized"}), 401

    try:
        # force: клиенты агентов не всегда ставят Content-Type application/json.
        req = await request.get_json(force=True, silent=True)
    except Exception:
        req = None
    if req is None:
        return _rpc_error(None, -32700, "parse error")
    if (
        not isinstance(req, dict)
        or req.get("jsonrpc") != "2.0"
        or not req.get("method")
    ):
        return _rpc_error(
            req.get("id") if isinstance(req, dict) else None, -32600, "invalid request"
        )

    username = (token.username or "").lstrip("@")
    response = await _handle(
        req, int(token.tg_id), username, token.scope or "", token.orgs, token.token_hash
    )
    params = req.get("params")
    tool_name = params.get("name", "-") if isinstance(params, dict) else "-"
    # Метка различает агентов одного владельца в логе; без метки — начало hash.
    label = token.label or token.token_hash[:8]
    logger.info(
        f"MCP {req.get('method')}/{tool_name} by @{username} "
        f"(tg_id={token.tg_id}) [{label}]"
    )
    return response
