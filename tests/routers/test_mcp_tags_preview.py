"""MCP: хештеги поста и предпросмотр — без моков.

Grist — настоящий двойник стенда по HTTP (d2_stand), токен — настоящий
(SQLite через db_pool), гейт правок — реальный путь тест-режима. Telegram
не зовётся: черновики и предпросмотр канал не трогают.
"""

import json

import pytest
import pytest_asyncio

from other.grist_tools import MTLGrist, grist_manager
from routers.decision import _d2_invalidate_cache
from routers.token import create_token

SECRETARY_ID = 1837984392  # itolstov: секретарь PFM, GORA, USDMM и MTLA (сид)
PLAIN_ID = 1863399780  # attid: не секретарь
PFM_R1_UUID = (
    "aaaabbbbccccddddeeeeffff00001111"  # PFM вопрос 1, чтение 1 (опубликовано)
)
PFM_R1_LINK = "https://t.me/c/1863399780/100"
PFM_R2_LINK = "https://t.me/c/1863399780/101"
BODY = "<p><b>Вопрос 1: Тема</b></p><p>Тело</p>"


@pytest_asyncio.fixture
async def secretary_token(db_pool):
    async with db_pool() as session:
        return await create_token(session, SECRETARY_ID, "itolstov", "d2")


@pytest_asyncio.fixture
async def plain_token(db_pool):
    async with db_pool() as session:
        return await create_token(session, PLAIN_ID, "attid", "d2")


async def _rpc(client, token, method, params=None):
    response = await client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    return await response.get_json()


async def _call(client, token, name, arguments):
    """(is_error, payload): payload — текст ошибки либо JSON результата."""
    data = await _rpc(
        client, token, "tools/call", {"name": name, "arguments": arguments}
    )
    result = data["result"]
    text = result["content"][0]["text"]
    if result.get("isError"):
        return True, text
    return False, json.loads(text)


async def _add_reading(org, number, uuid, tags, reading=1):
    await grist_manager.post_data(
        MTLGrist.QUESTIONS,
        {
            "records": [
                {"fields": {"NUMBER": number, "TITLE": "Т", "READING": 1, "ORG": org}}
            ]
        },
    )
    questions = [
        q
        for q in (await grist_manager.load_table_data(MTLGrist.QUESTIONS))
        if q.get("ORG") == org
    ]
    question_id = next(q["id"] for q in questions if q.get("NUMBER") == number)
    await grist_manager.post_data(
        MTLGrist.QUESTION_DATA,
        {
            "records": [
                {
                    "fields": {
                        "QUESTION_ID": question_id,
                        "READING": reading,
                        "UUID": uuid,
                        "BODY": "<p>Т</p>",
                        "STATUS": "☑️ #next",
                        "TAGS": tags,
                    }
                }
            ]
        },
    )
    _d2_invalidate_cache()


def _row(stand, uuid):
    return next(r for r in stand.rows("QUESTION_DATA") if r.get("UUID") == uuid)


def _snapshot(stand):
    """Снимок D2-таблиц двойника: предпросмотр ничего не пишет."""
    return {t: stand.rows(t) for t in ("QUESTIONS", "QUESTION_DATA")}


async def _create_mtl_draft(client, token, tags):
    is_error, payload = await _call(
        client,
        token,
        "d2_create_draft",
        {"org": "MTLA", "title": "Тема", "body": BODY, "tags": tags},
    )
    assert not is_error, payload
    return payload["uuid"]


@pytest.mark.asyncio
async def test_tools_list_offers_tags_and_preview(client, secretary_token):
    data = await _rpc(client, secretary_token, "tools/list")
    tools = {t["name"]: t for t in data["result"]["tools"]}
    assert "d2_preview" in tools
    for name in ("d2_create_draft", "d2_update_draft", "d2_preview"):
        tags = tools[name]["inputSchema"]["properties"]["tags"]
        assert tags["type"] == "string"
        assert "новые создавать не рекомендуется" in tags["description"]
    assert "d2_preview" in tools["d2_create_draft"]["description"]
    assert "уже используемые" in tools["d2_list_orgs"]["description"]


@pytest.mark.asyncio
async def test_list_orgs_shows_tags_per_org(client, d2_stand, secretary_token):
    """Теги — по каждой орге (тот же список, что подсказки веба): без тегов — пусто."""
    await _add_reading("MTLA", 1, "m" * 31 + "1", "#membership #technical")
    await _add_reading("MTLA", 2, "m" * 31 + "2", "#membership")
    await _add_reading("PFM", 9, "p" * 31 + "1", "#economy")

    is_error, payload = await _call(client, secretary_token, "d2_list_orgs", {})
    assert not is_error
    tags = {org["name"]: org["tags"] for org in payload["orgs"]}
    assert tags["MTLA"] == ["#membership", "#technical"]
    assert tags["PFM"] == ["#economy"]
    assert tags["GORA"] == []


@pytest.mark.asyncio
async def test_create_draft_writes_tags_and_reads_them_back(
    client, d2_stand, secretary_token
):
    before = len(d2_stand.rows("QUESTION_DATA"))
    uuid = await _create_mtl_draft(
        client, secretary_token, "membership #technical membership"
    )

    rows = d2_stand.rows("QUESTION_DATA")[before:]
    assert len(rows) == 1
    assert rows[0]["TAGS"] == "#membership #technical"

    is_error, payload = await _call(
        client, secretary_token, "d2_get_question", {"uuid": uuid}
    )
    assert not is_error
    assert payload["readings"][0]["tags"] == ["#membership", "#technical"]

    is_error, payload = await _call(
        client, secretary_token, "d2_list_questions", {"org": "MTLA"}
    )
    assert not is_error
    question = next(q for q in payload["questions"] if q["uuid"] == uuid)
    assert question["tags"] == ["#membership", "#technical"]


@pytest.mark.asyncio
async def test_create_draft_bad_tag_writes_nothing(client, d2_stand, secretary_token):
    before = (len(d2_stand.rows("QUESTIONS")), len(d2_stand.rows("QUESTION_DATA")))

    is_error, text = await _call(
        client,
        secretary_token,
        "d2_create_draft",
        {"org": "MTLA", "title": "Тема", "body": BODY, "tags": "te-st"},
    )

    assert is_error
    assert "Хештег «te-st» не подходит" in text
    assert (
        len(d2_stand.rows("QUESTIONS")),
        len(d2_stand.rows("QUESTION_DATA")),
    ) == before


@pytest.mark.asyncio
async def test_update_draft_tags(client, d2_stand, secretary_token):
    uuid = await _create_mtl_draft(client, secretary_token, "#technical")

    is_error, payload = await _call(
        client, secretary_token, "d2_update_draft", {"uuid": uuid, "tags": "#economy"}
    )
    assert not is_error
    assert payload["updated"] == ["TAGS"]
    assert _row(d2_stand, uuid)["TAGS"] == "#economy"

    # null — не трогает.
    is_error, payload = await _call(
        client, secretary_token, "d2_update_draft", {"uuid": uuid, "tags": None}
    )
    assert not is_error
    assert payload["updated"] == []
    assert _row(d2_stand, uuid)["TAGS"] == "#economy"

    # «» — убирает теги, как пустое поле в вебе.
    is_error, payload = await _call(
        client, secretary_token, "d2_update_draft", {"uuid": uuid, "tags": ""}
    )
    assert not is_error
    assert payload["updated"] == ["TAGS"]
    assert _row(d2_stand, uuid)["TAGS"] == ""

    is_error, text = await _call(
        client, secretary_token, "d2_update_draft", {"uuid": uuid, "tags": "#a,b"}
    )
    assert is_error
    assert "не подходит" in text
    assert _row(d2_stand, uuid)["TAGS"] == ""


@pytest.mark.asyncio
async def test_preview_new_question(client, d2_stand, secretary_token):
    before = _snapshot(d2_stand)
    is_error, payload = await _call(
        client,
        secretary_token,
        "d2_preview",
        {"org": "MTLA", "body": "<p>Тело</p>", "tags": "#technical"},
    )
    assert not is_error
    assert payload["is_draft"] is True
    html = payload["html"]
    assert html.startswith(
        "<p><b>❗️ #active #first_reading #technical</b></p><p>Тело</p><p>---</p><p>-</p>"
    )
    assert "/d/" + "0" * 32 in html  # у нового вопроса uuid ещё нет — заглушка
    assert html.endswith("<p>Added by @itolstov</p>")

    is_error, payload = await _call(
        client,
        secretary_token,
        "d2_preview",
        {"org": "MTLA", "body": "<p>Тело</p>", "status": "✅ #done", "reading": 3},
    )
    assert not is_error
    assert payload["html"].startswith("<p><b>✅ #done #decision</b></p><p>Тело</p>")

    for arguments, message in (
        ({"org": "MTLA", "body": "<p>Т</p>", "tags": "te-st"}, "не подходит"),
        (
            {"org": "MTLA", "body": "<p>Т</p>", "status": "✅ done"},
            "недопустимый статус",
        ),
        ({"org": "MTLA", "body": "<p>Т</p>", "reading": 4}, "вне диапазона"),
        ({"org": "MTLA", "body": "<p>Т</p>", "reading": "two"}, "целым числом"),
        ({"org": "MTLA"}, "'body' обязательно"),
    ):
        is_error, text = await _call(client, secretary_token, "d2_preview", arguments)
        assert is_error and message in text, arguments

    assert _snapshot(d2_stand) == before  # ничего не пишет


@pytest.mark.asyncio
async def test_preview_existing_reading(client, d2_stand, secretary_token):
    """Опубликованное чтение: статус и тело строки, в подвале — ссылка другого
    чтения (не самого себя), автор и ссылка — как у поста; не черновик."""
    before = _snapshot(d2_stand)
    is_error, payload = await _call(
        client, secretary_token, "d2_preview", {"uuid": PFM_R1_UUID}
    )
    assert not is_error
    assert payload["is_draft"] is False
    html = payload["html"]
    # BODY сида — без <p>: тело поста строго как в редакторе.
    assert html.startswith("<p><b>❗️ #active</b></p>Вопрос один, первое чтение.")
    assert f'<a href="{PFM_R2_LINK}">Второе чтение</a>' in html
    assert PFM_R1_LINK not in html
    assert f"/d/{PFM_R1_UUID}" in html
    assert html.endswith("<p>Added by itolstov</p>")

    # Тело, статус и теги переопределяются; то же чтение — автор и ссылка строки.
    is_error, payload = await _call(
        client,
        secretary_token,
        "d2_preview",
        {"uuid": PFM_R1_UUID, "body": BODY, "status": "✅ #done", "tags": "#technical"},
    )
    assert not is_error
    assert payload["html"].startswith(f"<p><b>✅ #done #technical</b></p>{BODY}")
    assert payload["is_draft"] is False

    # Другое чтение (2) — как новое: в подвале только ссылка на первое, автор —
    # владелец токена, черновик; третье — оба чтения.
    is_error, payload = await _call(
        client, secretary_token, "d2_preview", {"uuid": PFM_R1_UUID, "reading": 2}
    )
    assert not is_error
    assert payload["is_draft"] is True
    assert f'<a href="{PFM_R1_LINK}">Первое чтение</a>' in payload["html"]
    assert PFM_R2_LINK not in payload["html"]
    assert payload["html"].endswith("<p>Added by @itolstov</p>")
    is_error, payload = await _call(
        client, secretary_token, "d2_preview", {"uuid": PFM_R1_UUID, "reading": 3}
    )
    assert not is_error
    assert (
        f'<a href="{PFM_R1_LINK}">Первое чтение</a> | <a href="{PFM_R2_LINK}">Второе чтение</a>'
        in payload["html"]
    )

    # Ошибки те же, что у нового вопроса; ничто не пишется.
    for arguments, message in (
        ({"uuid": PFM_R1_UUID, "tags": "te-st"}, "не подходит"),
        ({"uuid": PFM_R1_UUID, "status": "✅ done"}, "недопустимый статус"),
        ({"uuid": PFM_R1_UUID, "reading": 4}, "вне диапазона"),
        ({"uuid": PFM_R1_UUID, "reading": "two"}, "целым числом"),
    ):
        is_error, text = await _call(client, secretary_token, "d2_preview", arguments)
        assert is_error and message in text, arguments
    assert _snapshot(d2_stand) == before


@pytest.mark.asyncio
async def test_preview_draft_and_gates(client, d2_stand, secretary_token, plain_token):
    """Черновик по uuid — с тегами строки (то, с чем «Опубликовать» соберёт пост).
    Чужое и несуществующее — «не найдено», чужая орга — «недоступна»."""
    uuid = await _create_mtl_draft(client, secretary_token, "#technical")

    is_error, payload = await _call(
        client, secretary_token, "d2_preview", {"uuid": uuid}
    )
    assert not is_error
    assert payload["is_draft"] is True
    assert payload["html"].startswith(
        f"<p><b>❗️ #active #first_reading #technical</b></p>{BODY}"
    )
    # tags: null — теги строки; tags: "" — без тегов (явно пусто).
    is_error, payload = await _call(
        client, secretary_token, "d2_preview", {"uuid": uuid, "tags": None}
    )
    assert not is_error
    assert payload["html"].startswith(
        f"<p><b>❗️ #active #first_reading #technical</b></p>{BODY}"
    )
    is_error, payload = await _call(
        client, secretary_token, "d2_preview", {"uuid": uuid, "tags": ""}
    )
    assert not is_error
    assert payload["html"].startswith(f"<p><b>❗️ #active #first_reading</b></p>{BODY}")

    for token in (secretary_token, plain_token):
        is_error, text = await _call(client, token, "d2_preview", {"uuid": "no-such"})
        assert is_error and "не найдено" in text
    is_error, text = await _call(client, plain_token, "d2_preview", {"uuid": uuid})
    assert is_error and "не найдено" in text
    # Гейт раньше разбора тегов: чужой uuid с плохим тегом — всё равно «не найдено».
    is_error, text = await _call(
        client, plain_token, "d2_preview", {"uuid": uuid, "tags": "te-st"}
    )
    assert is_error and "не найдено" in text
    is_error, text = await _call(
        client, plain_token, "d2_preview", {"org": "MTLA", "body": "<p>Т</p>"}
    )
    assert is_error and "недоступна" in text


@pytest.mark.asyncio
async def test_llms_txt_documents_tags_and_preview(client):
    body = (await (await client.get("/llms.txt")).get_data()).decode("utf-8")
    assert "d2_preview" in body
    assert "Reuse existing tags" in body


@pytest.mark.asyncio
async def test_create_draft_without_tags_leaves_tags_empty(
    client, d2_stand, secretary_token
):
    """Без аргумента tags — пустая ячейка и пустые списки в ответах."""
    is_error, payload = await _call(
        client,
        secretary_token,
        "d2_create_draft",
        {"org": "MTLA", "title": "Тема", "body": BODY},
    )
    assert not is_error
    uuid = payload["uuid"]
    assert _row(d2_stand, uuid)["TAGS"] == ""

    is_error, payload = await _call(
        client, secretary_token, "d2_get_question", {"uuid": uuid}
    )
    assert not is_error
    assert payload["readings"][0]["tags"] == []
    is_error, payload = await _call(
        client, secretary_token, "d2_list_questions", {"org": "MTLA"}
    )
    assert not is_error
    assert next(q for q in payload["questions"] if q["uuid"] == uuid)["tags"] == []


@pytest.mark.asyncio
async def test_preview_org_without_readings(client, d2_stand, secretary_token):
    """Орга без нумерации чтений (USDMM): только reading 1."""
    for reading, ok in ((1, True), (0, False), (2, False)):
        arguments = {"org": "USDMM", "body": "<p>Т</p>", "reading": reading}
        is_error, payload = await _call(
            client, secretary_token, "d2_preview", arguments
        )
        assert is_error != ok, (reading, payload)


@pytest.mark.asyncio
async def test_tags_must_be_a_string(client, d2_stand, secretary_token):
    """Схема объявляет строку: число не становится тегом «#123», список — не
    невнятной ошибкой про «['#a',»; ничего не пишется."""
    uuid = await _create_mtl_draft(client, secretary_token, "#technical")
    before = _snapshot(d2_stand)

    for name, arguments in (
        ("d2_create_draft", {"org": "MTLA", "title": "Т", "body": BODY, "tags": 123}),
        (
            "d2_create_draft",
            {"org": "MTLA", "title": "Т", "body": BODY, "tags": ["#a"]},
        ),
        ("d2_update_draft", {"uuid": uuid, "tags": True}),
        ("d2_preview", {"org": "MTLA", "body": BODY, "tags": ["#a", "#b"]}),
    ):
        is_error, text = await _call(client, secretary_token, name, arguments)
        assert is_error and text == "поле 'tags' должно быть строкой", (name, arguments)
    assert _snapshot(d2_stand) == before


@pytest.mark.asyncio
async def test_string_float_reading_is_a_number(client, d2_stand, secretary_token):
    """Grist отдаёт числовые и строковыми float («1.0»): tools понимают как
    веб (тот же _readings_int), чтение не теряется."""
    uuid = "f" * 31 + "1"
    await _add_reading("MTLA", 1, uuid, "#technical", reading="1.0")

    is_error, payload = await _call(
        client, secretary_token, "d2_get_question", {"uuid": uuid}
    )
    assert not is_error
    assert payload["readings"][0]["reading"] == 1
    is_error, payload = await _call(
        client, secretary_token, "d2_list_questions", {"org": "MTLA"}
    )
    assert not is_error
    assert next(q for q in payload["questions"] if q["uuid"] == uuid)["readings"] == [1]
