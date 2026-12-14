"""D2: POST /remote/d2_channel_post — импорт поста канала совета МТЛА.

Без моков: Grist — настоящий двойник стенда по HTTP (фикстра d2_stand), payload
строим из реальных объектов aiogram и снимаем дамп так же, как это сделает
skynet_bot: Message.model_dump(mode="json"). Ключ Bearer берём из настоящего
конфига тестов — без подмен.
"""

import re
from datetime import datetime

import pytest
from aiogram import types

from other.config_reader import config
from other.telegram_tools import skynet_bot
from routers.d2_channel_import import CHANNEL_POST_MAX_BYTES, IMPORT_ORG, import_chat_id
from services.d2_channel_import import created_at
from tests.fixtures.horizon import get_free_port

pytestmark = pytest.mark.core

URL = "/remote/d2_channel_post"
MTLA_CHAT_ID = -1002042260878
GORA_CHAT_ID = -1001767165598
POST_DATE = 1763642520
AUTHOR = {"id": 10, "is_bot": False, "first_name": "Xalvara", "username": "xalvara"}

# Пост со скриншота владельца (2026-11-20): строка статуса с лишним тегом,
# заголовок, тело и ручная ссылка на прошлое чтение — должно остаться всё.
SCREENSHOT_HEADLINE = "Вопрос 347: О переводе тайм-токенов"
SCREENSHOT_TEXT = (
    "✅ #done #decision\n"
    "\n"
    f"{SCREENSHOT_HEADLINE}\n"
    "\n"
    "Совету предлагается одобрить отправку тайм-токенов.\n"
    "\n"
    "← Второе чтение"
)
SCREENSHOT_BODY = (
    "<p>✅ #done #decision<br><br>"
    f"<b>{SCREENSHOT_HEADLINE}</b><br><br>"
    "Совету предлагается одобрить отправку тайм-токенов.<br><br>"
    "← Второе чтение</p>"
)


def _auth() -> dict:
    return {"Authorization": f"Bearer {config.eurmtl_key.get_secret_value()}"}


def _post(text=SCREENSHOT_TEXT, **overrides) -> dict:
    """Дамп поста канала, каким его пришлёт бот."""
    fields = {
        "message_id": 700,
        "date": POST_DATE,
        "chat": types.Chat(id=MTLA_CHAT_ID, type="channel"),
        "from_user": types.User(**AUTHOR),
        "text": text,
    }
    if text is SCREENSHOT_TEXT:
        # Символы текста — в BMP, поэтому смещения в UTF-16 равны индексам.
        headline = SCREENSHOT_TEXT.index(SCREENSHOT_HEADLINE)
        fields["entities"] = [
            types.MessageEntity(
                type="bold", offset=headline, length=len(SCREENSHOT_HEADLINE)
            )
        ]
    fields.update(overrides)
    return types.Message(**fields).model_dump(mode="json")


def _mtla_rows(stand):
    """(вопросы MTLA, их строки чтений) — в сиде стенда MTLA пуст."""
    questions = [row for row in stand.rows("QUESTIONS") if row.get("ORG") == IMPORT_ORG]
    ids = {row["id"] for row in questions}
    readings = [
        row for row in stand.rows("QUESTION_DATA") if row.get("QUESTION_ID") in ids
    ]
    return questions, readings


def _imported_uuid(response_json: dict) -> str:
    assert response_json["status"] == "imported"
    uuid = response_json["uuid"]
    assert re.fullmatch(r"[0-9a-f]{32}", uuid)
    return uuid


async def _seed_mtla(*numbers: int) -> tuple[int, ...]:
    """История ряда MTLA в двойнике — как если бы эти вопросы создал сайт."""
    from other.grist_tools import MTLGrist, grist_manager

    await grist_manager.post_data(
        MTLGrist.QUESTIONS,
        {
            "records": [
                {
                    "fields": {
                        "NUMBER": number,
                        "TITLE": f"Прошлый вопрос №{number}",
                        "READING": 3,
                        "ORG": IMPORT_ORG,
                    }
                }
                for number in numbers
            ]
        },
    )
    return numbers


def _new_rows(stand, seeded: tuple[int, ...]):
    """(вопросы MTLA, их чтения) без предыстории — только то, что импортировано."""
    questions, readings = _mtla_rows(stand)
    questions = [row for row in questions if row.get("NUMBER") not in seeded]
    ids = {row["id"] for row in questions}
    return questions, [row for row in readings if row.get("QUESTION_ID") in ids]


def test_import_chat_matches_mtla_channel():
    assert import_chat_id() == MTLA_CHAT_ID


@pytest.mark.asyncio
async def test_requires_machine_bearer(client, d2_stand):
    no_key = await client.post(URL, json=_post())
    wrong_key = await client.post(
        URL, headers={"Authorization": "Bearer not-the-key"}, json=_post()
    )

    assert no_key.status_code == 401
    assert wrong_key.status_code == 401
    assert await wrong_key.get_json() == {"status": "error", "message": "unauthorized"}
    assert _mtla_rows(d2_stand) == ([], [])


@pytest.mark.asyncio
async def test_rejects_malformed_payload_with_field_name(client, d2_stand):
    not_object = await client.post(URL, headers=_auth(), json=[1, 2])
    # Типы правим в дампе: aiogram сам превратил бы "700" в int при сборке Message.
    bad_id_payload = _post()
    bad_id_payload["message_id"] = "700"
    bad_id = await client.post(URL, headers=_auth(), json=bad_id_payload)
    bad_chat = _post()
    bad_chat["chat"]["id"] = "2042260878"
    bad_chat_resp = await client.post(URL, headers=_auth(), json=bad_chat)
    not_json = await client.post(
        URL,
        headers={**_auth(), "Content-Type": "application/json"},
        data="{not json",
    )
    bad_sender = _post()
    bad_sender["from_user"] = "not_a_dict"
    bad_sender_resp = await client.post(URL, headers=_auth(), json=bad_sender)
    bad_date = _post()
    bad_date["date"] = (
        10**14
    )  # fromtimestamp такое не переварит — должно быть 400, не 500
    bad_date_resp = await client.post(URL, headers=_auth(), json=bad_date)

    assert not_object.status_code == 400
    assert (
        "message: must be a JSON object (got list)"
        in (await not_object.get_json())["message"]
    )
    assert bad_id.status_code == 400
    assert (
        "message_id: must be a positive integer (got str)"
        in (await bad_id.get_json())["message"]
    )
    assert bad_chat_resp.status_code == 400
    assert (
        "chat.id: must be an integer (got str)"
        in (await bad_chat_resp.get_json())["message"]
    )
    assert not_json.status_code == 400
    assert (
        "from_user: must be a JSON object (got str)"
        in (await bad_sender_resp.get_json())["message"]
    )
    assert bad_date_resp.status_code == 400
    assert (
        "date: must be a valid Unix timestamp"
        in (await bad_date_resp.get_json())["message"]
    )
    assert _mtla_rows(d2_stand) == ([], [])


@pytest.mark.asyncio
async def test_grist_failure_is_500_so_bot_retries(client, d2_stand):
    """Сбой Grist не глушится в 200/400: бот повторит доставку."""
    from other.grist_tools import MTLGrist

    saved = MTLGrist.QUESTIONS.base_url
    MTLGrist.QUESTIONS.base_url = f"http://127.0.0.1:{get_free_port()}/api/docs"
    try:
        response = await client.post(URL, headers=_auth(), json=_post())
    finally:
        MTLGrist.QUESTIONS.base_url = saved

    assert response.status_code == 500
    assert _mtla_rows(d2_stand) == ([], [])


@pytest.mark.asyncio
async def test_rejects_oversized_payload(client, d2_stand):
    response = await client.post(
        URL, headers=_auth(), json=_post(text="a" * (CHANNEL_POST_MAX_BYTES + 1))
    )

    assert response.status_code == 413
    assert (await response.get_json())["message"] == "payload too large"
    assert _mtla_rows(d2_stand) == ([], [])


@pytest.mark.asyncio
async def test_ignores_post_from_other_chat(client, d2_stand):
    other_id = await client.post(
        URL,
        headers=_auth(),
        json=_post(chat=types.Chat(id=GORA_CHAT_ID, type="channel")),
    )
    not_a_channel = await client.post(
        URL,
        headers=_auth(),
        json=_post(chat=types.Chat(id=MTLA_CHAT_ID, type="supergroup")),
    )

    assert other_id.status_code == 200
    assert await other_id.get_json() == {"status": "ignored", "reason": "wrong_chat"}
    assert await not_a_channel.get_json() == {
        "status": "ignored",
        "reason": "wrong_chat",
    }
    assert _mtla_rows(d2_stand) == ([], [])


@pytest.mark.asyncio
async def test_ignores_poll_post(client, d2_stand):
    poll = types.Poll(
        id="1",
        question="Согласны?",
        options=[types.PollOption(text="Да", voter_count=0, persistent_id="yes")],
        total_voter_count=0,
        is_closed=False,
        is_anonymous=False,
        type="regular",
        allows_multiple_answers=False,
        allows_revoting=False,
        members_only=False,
    )
    response = await client.post(URL, headers=_auth(), json=_post(poll=poll))

    assert response.status_code == 200
    assert await response.get_json() == {"status": "ignored", "reason": "poll"}
    assert _mtla_rows(d2_stand) == ([], [])


@pytest.mark.asyncio
async def test_ignores_only_our_own_bot_posts(client, d2_stand):
    own = await client.post(
        URL,
        headers=_auth(),
        json=_post(
            from_user=types.User(id=skynet_bot.id, is_bot=True, first_name="skynet")
        ),
    )
    other_bot = await client.post(
        URL,
        headers=_auth(),
        json=_post(
            from_user=types.User(id=999, is_bot=True, first_name="some other bot")
        ),
    )

    assert await own.get_json() == {"status": "ignored", "reason": "bot_own_post"}
    questions, readings = _mtla_rows(d2_stand)
    assert _imported_uuid(await other_bot.get_json()) == readings[0]["UUID"]
    assert len(questions) == 1
    assert readings[0]["CREATED_BY"] == ""  # у бота нет username


@pytest.mark.asyncio
async def test_imports_screenshot_post_as_new_question(client, d2_stand):
    """Реальный пост-скриншот решения (id 919): вопроса 347 в Grist ещё нет —
    создаётся вопрос с третьим чтением: #decision в МТЛА — третье чтение."""
    seeded = await _seed_mtla(346)  # следующий номер ряда — 347
    response = await client.post(URL, headers=_auth(), json=_post())

    assert response.status_code == 200
    result = await response.get_json()
    uuid = _imported_uuid(result)
    assert (result["action"], result["number"], result["reading"]) == (
        "new_question",
        347,
        3,
    )

    questions, readings = _new_rows(d2_stand, seeded)
    assert len(questions) == 1
    assert questions[0]["NUMBER"] == 347
    assert questions[0]["TITLE"] == "О переводе тайм-токенов"
    assert questions[0]["READING"] == 3

    assert len(readings) == 1
    row = readings[0]
    assert row["QUESTION_ID"] == questions[0]["id"]
    assert row["READING"] == 3
    assert row["UUID"] == uuid
    assert row["TELEGRAM_LINK"] == f"https://t.me/c/2042260878/{_post()['message_id']}"
    assert (
        row["BODY"] == SCREENSHOT_BODY
    )  # дословно, включая статус и «← Второе чтение»
    assert row["STATUS"] == "✅ #done"
    assert row["EXTRA"] == "import"
    assert row["CREATED_BY"] == "@xalvara"
    assert row["CREATED_AT"] == created_at(POST_DATE)


@pytest.mark.asyncio
async def test_second_delivery_of_same_post_is_ignored(client, d2_stand):
    first = await client.post(URL, headers=_auth(), json=_post())
    second = await client.post(URL, headers=_auth(), json=_post())

    assert _imported_uuid(await first.get_json())
    assert await second.get_json() == {"status": "ignored", "reason": "duplicate_link"}
    questions, readings = _mtla_rows(d2_stand)
    assert len(questions) == 1
    assert len(readings) == 1


@pytest.mark.asyncio
async def test_reading_tag_sets_reading_and_status(client, d2_stand):
    seeded = await _seed_mtla(346)
    response = await client.post(
        URL,
        headers=_auth(),
        json=_post("☑️ #next #third_reading\n\nВопрос 347: Тема\n\nТекст"),
    )

    result = await response.get_json()
    assert (result["action"], result["number"], result["reading"]) == (
        "new_question",
        347,
        3,
    )
    _, readings = _new_rows(d2_stand, seeded)
    assert readings[0]["STATUS"] == "☑️ #next"


@pytest.mark.asyncio
async def test_decision_tag_is_third_reading(client, d2_stand):
    """«✅ #done #decision» — третье чтение МТЛА: тега third_reading в канале
    совета нет (решение владельца 2026-11-28)."""
    seeded = await _seed_mtla(346)
    response = await client.post(
        URL,
        headers=_auth(),
        json=_post("✅ #done #decision\n\nВопрос 347: Тема\n\nТекст"),
    )

    result = await response.get_json()
    assert (result["action"], result["number"], result["reading"]) == (
        "new_question",
        347,
        3,
    )
    _, readings = _new_rows(d2_stand, seeded)
    assert readings[0]["STATUS"] == "✅ #done"


@pytest.mark.asyncio
async def test_taken_number_becomes_new_reading_of_existing_question(client, d2_stand):
    seeded = await _seed_mtla(346)
    first = await client.post(
        URL,
        headers=_auth(),
        json=_post("✅ #done #decision\n\nВопрос 347: Тема\n\nТекст", message_id=700),
    )
    by_tag = await client.post(
        URL,
        headers=_auth(),
        json=_post(
            "☑️ #next #second_reading\n\nВопрос 347: Тема\n\nВторое чтение",
            message_id=701,
        ),
    )
    by_max = await client.post(
        URL,
        headers=_auth(),
        json=_post("❗️ #active\n\nВопрос 347: Тема\n\nТретье чтение", message_id=702),
    )
    fourth = await client.post(
        URL,
        headers=_auth(),
        json=_post("❗️ #active\n\nВопрос 347: Тема\n\nЧетвёртое", message_id=703),
    )

    first_result = await first.get_json()
    assert _imported_uuid(first_result)
    assert (
        first_result["action"],
        first_result["number"],
        first_result["reading"],
    ) == (
        "new_question",
        347,
        3,  # #decision — третье чтение, не первое
    )
    tagged = await by_tag.get_json()
    assert (tagged["action"], tagged["number"], tagged["reading"]) == (
        "new_reading",
        347,
        2,
    )
    untagged = await by_max.get_json()
    assert (untagged["action"], untagged["reading"]) == (
        "new_reading",
        1,
    )  # первый свободный
    assert await fourth.get_json() == {"status": "ignored", "reason": "no_free_reading"}

    questions, readings = _new_rows(d2_stand, seeded)
    assert len(questions) == 1
    assert questions[0]["READING"] == 3  # READING вопроса доехал до нового чтения
    assert sorted(row["READING"] for row in readings) == [1, 2, 3]
    assert {row["QUESTION_ID"] for row in readings} == {questions[0]["id"]}
    assert [row["TELEGRAM_LINK"].rsplit("/", 1)[1] for row in readings] == [
        "700",
        "701",
        "702",
    ]


@pytest.mark.asyncio
async def test_post_without_recognised_number_takes_next_number(client, d2_stand):
    """Пост без номера всё равно становится вопросом — со следующим номером ряда."""
    seeded = await _seed_mtla(346)
    response = await client.post(
        URL, headers=_auth(), json=_post("Собрание совета в субботу в 18:00\nПриходите")
    )

    result = await response.get_json()
    assert (result["action"], result["number"], result["reading"]) == (
        "new_question",
        347,
        1,
    )
    questions, readings = _new_rows(d2_stand, seeded)
    assert questions[0]["NUMBER"] == 347
    assert questions[0]["TITLE"] == "Собрание совета в субботу в 18:00"
    assert (
        readings[0]["STATUS"] == "❗️ #active"
    )  # дефолт: попадает в «Требует внимания»


@pytest.mark.asyncio
async def test_unnumbered_heading_then_numbered_readings(client, d2_stand):
    """Реальный случай из канала (2026-11): «Вопрос _:» без номера, потом
    «Вопрос 347:» вторым чтением и решение — всё собирается в один вопрос."""
    seeded = await _seed_mtla(346)
    first = await client.post(
        URL,
        headers=_auth(),
        json=_post(
            "☑️ #next #first_reading\n\nВопрос _: О переводе тайм-токенов\n\nТекст",
            message_id=917,
        ),
    )
    second = await client.post(
        URL,
        headers=_auth(),
        json=_post(
            "☑️ #next #second_reading\n\nВопрос 347: О переводе тайм-токенов\n\nТекст",
            message_id=918,
        ),
    )
    decision = await client.post(URL, headers=_auth(), json=_post(message_id=919))

    assert (await first.get_json())["number"] == 347
    assert (await second.get_json())["reading"] == 2
    assert (await decision.get_json())["reading"] == 3
    questions, readings = _new_rows(d2_stand, seeded)
    assert len(questions) == 1
    assert questions[0]["READING"] == 3
    assert questions[0]["TITLE"] == "Вопрос _: О переводе тайм-токенов"
    assert sorted(row["READING"] for row in readings) == [1, 2, 3]
    assert {row["QUESTION_ID"] for row in readings} == {questions[0]["id"]}


@pytest.mark.asyncio
async def test_anonymous_author_has_empty_created_by(client, d2_stand):
    seeded = await _seed_mtla(347)
    response = await client.post(
        URL, headers=_auth(), json=_post("✅ #done\n\nВопрос 348: Тема", from_user=None)
    )

    assert response.status_code == 200
    _, readings = _new_rows(d2_stand, seeded)
    assert readings[0]["CREATED_BY"] == ""


@pytest.mark.asyncio
async def test_media_post_uses_caption(client, d2_stand):
    seeded = await _seed_mtla(347)
    photo = types.PhotoSize(file_id="AgADBQAD", file_unique_id="u", width=1, height=1)
    response = await client.post(
        URL,
        headers=_auth(),
        json=_post(text=None, caption="Вопрос 348: Подпись\nСтрока", photo=[photo]),
    )

    result = await response.get_json()
    assert (result["action"], result["number"]) == ("new_question", 348)
    _, readings = _new_rows(d2_stand, seeded)
    assert readings[0]["BODY"] == "<p>Вопрос 348: Подпись<br>Строка</p>"


@pytest.mark.asyncio
async def test_rich_post_is_saved_as_plain_text(client, d2_stand):
    rich = types.RichMessage.model_validate(
        {
            "blocks": [
                {"type": "paragraph", "text": "Первый абзац"},
                {
                    "type": "paragraph",
                    "text": [
                        "жирн",
                        {"type": "bold", "text": "ссылка", "href": "https://x.y"},
                    ],
                },
            ]
        }
    )
    response = await client.post(
        URL, headers=_auth(), json=_post(text=None, rich_message=rich)
    )

    assert response.status_code == 200
    _, readings = _mtla_rows(d2_stand)
    assert readings[0]["BODY"] == "<p>Первый абзац<br>жирнссылка</p>"


@pytest.mark.asyncio
async def test_dump_unknown_to_site_aiogram_falls_back_to_plain_text(client, d2_stand):
    payload = _post("Вопрос 348: a < b & c")
    payload["entities"] = [
        {"type": 123, "offset": 0, "length": 1}
    ]  # не проходит aiogram

    response = await client.post(URL, headers=_auth(), json=payload)

    assert response.status_code == 200
    assert (await response.get_json())["status"] == "imported"
    _, readings = _mtla_rows(d2_stand)
    assert readings[0]["BODY"] == "<p>Вопрос 348: a &lt; b &amp; c</p>"


@pytest.mark.asyncio
async def test_broken_entity_offsets_fall_back_to_plain_text(client, d2_stand):
    """Модель валидна, но html_text падает (сущность разрезала суррогатную пару).

    Смещения ентити — в UTF-16 единицах: «😀» занимает две, offset=1 — внутри
    символа. aiogram бросает UnicodeDecodeError уже после валидации модели.
    """
    payload = _post("😀abc")
    payload["entities"] = [{"type": "bold", "offset": 1, "length": 1}]

    response = await client.post(URL, headers=_auth(), json=payload)

    assert response.status_code == 200
    assert (await response.get_json())["status"] == "imported"
    _, readings = _mtla_rows(d2_stand)
    assert readings[0]["BODY"] == "<p>😀abc</p>"


@pytest.mark.asyncio
async def test_rejects_rich_message_with_non_list_blocks(client, d2_stand):
    # Тип правим в дампе: aiogram сам отклонил бы такое при сборке Message.
    payload = _post(text=None)
    payload["rich_message"] = {"blocks": 123}
    response = await client.post(URL, headers=_auth(), json=payload)

    assert response.status_code == 400
    assert (await response.get_json())["message"] == (
        "rich_message.blocks: must be an array (got int)"
    )
    assert _mtla_rows(d2_stand) == ([], [])


@pytest.mark.asyncio
async def test_media_post_without_caption_is_an_empty_question(client, d2_stand):
    """«Каждый пост»: фото без подписи тоже становится вопросом — пустым."""
    seeded = await _seed_mtla(346)
    photo = types.PhotoSize(file_id="AgADBQAD", file_unique_id="u", width=1, height=1)
    response = await client.post(
        URL, headers=_auth(), json=_post(text=None, photo=[photo])
    )

    result = await response.get_json()
    assert (result["status"], result["action"], result["number"]) == (
        "imported",
        "new_question",
        347,
    )
    questions, readings = _new_rows(d2_stand, seeded)
    assert questions[0]["TITLE"] == ""
    assert readings[0]["BODY"] == ""
    assert readings[0]["TELEGRAM_LINK"] == "https://t.me/c/2042260878/700"


@pytest.mark.asyncio
async def test_imported_question_opens_read_only_on_site(client, d2_stand):
    """Сквозная проверка: строка видна обычному пути чтения сайта (кеш сброшен)."""
    imported = await client.post(URL, headers=_auth(), json=_post())
    uuid = _imported_uuid(await imported.get_json())

    page = await client.get(f"/d2/{uuid}")

    assert page.status_code == 200
    body = await page.get_data()
    assert "О переводе тайм-токенов".encode() in body


def test_created_at_is_site_iso_format():
    assert created_at(POST_DATE) == datetime.fromtimestamp(POST_DATE).isoformat()
