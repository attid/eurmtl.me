"""D2: импорт поста канала совета МТЛА — webhook от skynet_bot.

Бот — транспорт: шлёт каждый пост канала (`Message` Bot API, дамп
`message.model_dump(mode="json")`) на POST /remote/d2_channel_post
(routers/remote.py). Отбраковка, правила номеров и запись в Grist живут здесь,
рядом с /d2/add: одна реализация записи D2 и один контракт полей.

Решения владельца 2026-11-28, план
docs/exec-plans/active/2026-11-28-d2-channel-import.md.
"""

import uuid

from aiogram import types
from loguru import logger

from other.telegram_tools import skynet_bot
from services.d2_channel_import import (
    ImportIgnored,
    created_at,
    created_by,
    message_text,
    normalize_body_html,
    plan_import,
    plain_text_body,
    sender_of,
    telegram_link,
    validate_channel_post_payload,
)

IMPORT_ORG = "MTLA"
CHANNEL_POST_MAX_BYTES = 256 * 1024


class ChannelPostRejected(Exception):
    """Некорректный payload → HTTP 400, бот его не повторяет."""


def import_chat_id() -> int:
    """Канал, из которого берём посты: единственный канал организации IMPORT_ORG.

    Id канала берём из orgs_config — на сайте это единственный источник.
    """
    from other import orgs_config

    org = next(org for org in orgs_config.ORGS if org.name == IMPORT_ORG)
    return int(f"-100{org.channels[0]}")


def render_body_html(data: dict) -> str:
    """BODY дословно: ентити → HTML (aiogram); rich-пост или дамп, который сайт
    не разобрал своей версией aiogram, — простым текстом, но не теряем пост."""
    plain = message_text(data)
    if not (data.get("text") or data.get("caption")):
        if plain:
            logger.warning(
                f"D2 import: пост без text/caption (rich) сохранён без "
                f"форматирования, message_id={data.get('message_id')}"
            )
        return plain_text_body(plain)
    try:
        message = types.Message.model_validate(data)
        # html_text считается лениво и может упасть на кривых смещениях
        # ентити (разрезанная суррогатная пара) — поэтому тоже под try.
        html_text = message.html_text
    except Exception as exc:
        # У бота aiogram новее (3.34 против 3.31 на сайте): незнакомое поле
        # типа не должно стоить поста.
        logger.warning(
            f"D2 import: дамп не разобран aiogram ({type(exc).__name__}), тело из "
            f"простого текста, message_id={data.get('message_id')}: {exc}"
        )
        return plain_text_body(plain)
    return normalize_body_html(html_text)


async def _new_question_id(before: set) -> int:
    """Id только что созданного вопроса: post_data возвращает bool, поэтому
    перечитываем таблицу и берём единственный новый id. Работает и для вопроса
    без номера (по номеру его не найти)."""
    from other.grist_tools import MTLGrist, grist_manager

    refreshed = await grist_manager.fetch_data(MTLGrist.QUESTIONS)
    new_ids = [
        question["id"] for question in refreshed if question.get("id") not in before
    ]
    if len(new_ids) != 1:
        raise RuntimeError(f"D2 import: не нашли созданный вопрос, новых id={new_ids}")
    return new_ids[0]


async def import_channel_post(data: dict) -> dict:
    """Пост канала → вопрос D2. Словарь для ответа 200.

    Ошибка Grist падает дальше (→ 500, бот повторяет запрос): пост важнее
    аккуратного ответа.
    """
    error = validate_channel_post_payload(data)
    if error is not None:
        raise ChannelPostRejected(error)

    from other.grist_tools import MTLGrist, grist_manager
    from routers.decision import (
        _d2_invalidate_cache,
        _org_next_number,
        _org_readings,
        statuses,
    )

    message_id = data["message_id"]
    chat = data["chat"]
    sender = sender_of(data)
    if chat["id"] != import_chat_id() or chat.get("type") != "channel":
        logger.info(
            f"D2 import: пост вне канала {IMPORT_ORG} пропущен, "
            f"chat_id={chat['id']} message_id={message_id}"
        )
        return {"status": "ignored", "reason": "wrong_chat"}
    if data.get("poll") is not None:
        logger.info(f"D2 import: опрос пропущен, message_id={message_id}")
        return {"status": "ignored", "reason": "poll"}
    if sender.get("is_bot") and sender.get("id") == skynet_bot.id:
        logger.info(f"D2 import: свой пост пропущен, message_id={message_id}")
        return {"status": "ignored", "reason": "bot_own_post"}

    text = message_text(data)
    body = render_body_html(data)
    link = telegram_link(chat["id"], message_id)
    # Читаем Grist напрямую, без load_table_data: тот глотает ошибку (None →
    # пустые таблицы), а на пустых таблицах импорт записал бы дубль вопроса.
    questions = await grist_manager.fetch_data(MTLGrist.QUESTIONS)
    question_data = await grist_manager.fetch_data(MTLGrist.QUESTION_DATA)
    plan = plan_import(
        questions=questions,
        question_data=question_data,
        text=text,
        link=link,
        org=IMPORT_ORG,
        org_readings=_org_readings(IMPORT_ORG),
        next_number=_org_next_number(questions, IMPORT_ORG),
        statuses=statuses,
    )
    if isinstance(plan, ImportIgnored):
        logger.info(
            f"D2 import: пропуск ({plan.reason}), [{IMPORT_ORG}] "
            f"message_id={message_id}"
        )
        return {"status": "ignored", "reason": plan.reason}

    question_id = plan.question_id
    if question_id is None:
        before = {question.get("id") for question in questions}
        fields = {"TITLE": plan.title, "READING": plan.reading, "ORG": IMPORT_ORG}
        fields["NUMBER"] = plan.number
        await grist_manager.post_data(
            MTLGrist.QUESTIONS, {"records": [{"fields": fields}]}
        )
        question_id = await _new_question_id(before)
    elif plan.question_reading is not None:
        await grist_manager.patch_data(
            MTLGrist.QUESTIONS,
            {
                "records": [
                    {"id": question_id, "fields": {"READING": plan.question_reading}}
                ]
            },
        )

    new_uuid = uuid.uuid4().hex
    author = created_by(sender)
    await grist_manager.post_data(
        MTLGrist.QUESTION_DATA,
        {
            "records": [
                {
                    "fields": {
                        "QUESTION_ID": question_id,
                        "READING": plan.reading,
                        "UUID": new_uuid,
                        "TELEGRAM_LINK": link,
                        "BODY": body,
                        "EXTRA": "import",
                        "STATUS": plan.status,
                        "CREATED_BY": author,
                        "CREATED_AT": created_at(data["date"]),
                    }
                }
            ]
        },
    )
    _d2_invalidate_cache()
    logger.info(
        f"D2 import: {plan.action} [{IMPORT_ORG}] №{plan.number} r={plan.reading} "
        f"uuid={new_uuid} link={link} status={plan.status!r} by={author or '?'}"
    )
    return {
        "status": "imported",
        "action": plan.action,
        "uuid": new_uuid,
        "number": plan.number,
        "reading": plan.reading,
    }
