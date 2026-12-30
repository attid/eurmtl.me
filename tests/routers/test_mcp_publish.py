"""MCP: публикация, правка опубликованного в окно, перенос чтения, лимиты —
без моков.

Grist и Telegram — двойники стенда по HTTP (d2_stand), токены — настоящие
(SQLite через db_pool), права — реальный путь тест-режима. Идентичности
сида: itolstov (1837984392, секретарь GORA), goramember (24680, подписант
GORA без секретарства). Проверяются факты: строки двойника (TELEGRAM_LINK,
UPDATED_AT, STATUS, лог), записи tg-log (метод, chat_id, message_id).
"""

import json
from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio

from other.grist_tools import MTLGrist, grist_manager
from routers import mcp
from routers.decision import _d2_invalidate_cache
from routers.mcp import MCP_PUBLISH_PER_DAY, DailyCounter
from routers.token import create_token, hash_token

SECRETARY_ID = 1837984392
GORA_SIGNER_ID = 24680
GORA_CHANNEL = "-1001767165598"
BODY = "<p><b>Предложение:</b> сделать</p><p><b>Обоснование:</b> надо</p>"
NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)


@pytest_asyncio.fixture
async def secretary_token(db_pool):
    async with db_pool() as session:
        return await create_token(session, SECRETARY_ID, "itolstov", "d2")


@pytest_asyncio.fixture
async def signer_token(db_pool):
    async with db_pool() as session:
        return await create_token(session, GORA_SIGNER_ID, "goramember", "d2")


@pytest.fixture(autouse=True)
def fresh_counters():
    """Лимиты — память процесса; каждый тест начинает с нуля."""
    mcp.mcp_counters = DailyCounter()
    yield
    mcp.mcp_counters = DailyCounter()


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


def _row(stand, uuid):
    return next(r for r in stand.rows("QUESTION_DATA") if r.get("UUID") == uuid)


def _snapshot(stand):
    return {t: stand.rows(t) for t in ("QUESTIONS", "QUESTION_DATA", "D2_QUESTION_LOG")}


def _methods(stand):
    return [c["method"] for c in stand.tg_calls()]


def _blocks(call):
    return json.loads(call["payload"]["rich_message"])["blocks"]


def _texts(blocks):
    return [b.get("text") for b in blocks if b.get("type") == "paragraph"]


async def _add_gora_draft(
    number,
    uuid,
    *,
    created_by,
    reading=1,
    link="",
    updated_at="",
    status="❗️ #active",
    body="<p>Исходный текст</p>",
):
    """Вопрос GORA с одним чтением — напрямую в двойник."""
    await grist_manager.post_data(
        MTLGrist.QUESTIONS,
        {
            "records": [
                {
                    "fields": {
                        "NUMBER": number,
                        "TITLE": "Тема",
                        "READING": reading,
                        "ORG": "GORA",
                    }
                }
            ]
        },
    )
    questions = await grist_manager.load_table_data(MTLGrist.QUESTIONS)
    question_id = next(
        q["id"]
        for q in questions
        if q.get("NUMBER") == number and q.get("ORG") == "GORA"
    )
    fields = {
        "QUESTION_ID": question_id,
        "READING": reading,
        "UUID": uuid,
        "BODY": body,
        "EXTRA": "",
        "STATUS": status,
        "CREATED_BY": created_by,
        "CREATED_AT": "2026-01-01T00:00:00+00:00",
    }
    if link:
        fields["TELEGRAM_LINK"] = link
    if updated_at:
        fields["UPDATED_AT"] = updated_at
    await grist_manager.post_data(
        MTLGrist.QUESTION_DATA, {"records": [{"fields": fields}]}
    )
    _d2_invalidate_cache()
    return question_id


async def _delegate(org, owner, tg_id, active=True):
    """Пара доверия — напрямую в двойник (как её пишет /d2/delegates)."""
    await grist_manager.post_data(
        MTLGrist.D2_DELEGATES,
        {
            "records": [
                {
                    "fields": {
                        "ORG": org,
                        "OWNER": owner,
                        "DELEGATE": tg_id,
                        "ACTIVE": active,
                    }
                }
            ]
        },
    )
    _d2_invalidate_cache()


def _iso(days_ago: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat()


# ------------------------------------------------------------ Публикация


@pytest.mark.asyncio
async def test_publish_own_draft_posts_and_shows_rights(client, d2_stand, signer_token):
    """Свой черновик: d2_publish → пост в канал GORA, ссылка и UPDATED_AT в
    строке; d2_get_question после этого — can_publish False, can_update True,
    editable_until заполнено."""
    is_error, created = await _call(
        client,
        signer_token,
        "d2_create_draft",
        {"org": "GORA", "title": "Свой вопрос", "body": BODY},
    )
    assert not is_error, created
    is_error, before = await _call(
        client, signer_token, "d2_get_question", {"uuid": created["uuid"]}
    )
    assert before["readings"][0]["is_owner"] and before["readings"][0]["can_publish"]
    assert before["readings"][0]["editable_until"] is None  # черновик — без окна

    is_error, published = await _call(
        client, signer_token, "d2_publish", {"uuid": created["uuid"]}
    )
    assert not is_error, published
    row = _row(d2_stand, created["uuid"])
    assert row["TELEGRAM_LINK"] == published["telegram_link"] and row["UPDATED_AT"]
    assert published["previous_reading"] is None
    calls = d2_stand.tg_calls()
    assert [c["method"] for c in calls] == ["sendRichMessage"]
    assert calls[0]["payload"]["chat_id"] == GORA_CHANNEL
    texts = _texts(_blocks(calls[0]))
    assert (
        texts[0] == {"type": "bold", "text": "❗️ #active"}
        and "Added by @goramember" in texts
    )

    _, after = await _call(
        client, signer_token, "d2_get_question", {"uuid": created["uuid"]}
    )
    reading = after["readings"][0]
    assert (
        not reading["is_draft"] and not reading["can_publish"] and reading["can_update"]
    )
    # Окно — ровно 7 дней от UPDATED_AT (момент публикации).
    assert datetime.fromisoformat(reading["editable_until"]) - datetime.fromisoformat(
        reading["updated_at"]
    ) == timedelta(days=7)
    assert after["next_reading"] == 2 and after["can_open_next_reading"]

    # Повторно — уже опубликовано; ничего не меняется.
    is_error, text = await _call(
        client, signer_token, "d2_publish", {"uuid": created["uuid"]}
    )
    assert is_error and "уже опубликовано" in text
    assert len(d2_stand.tg_calls()) == 1


@pytest.mark.asyncio
async def test_publish_foreign_and_missing_hidden(
    client, d2_stand, secretary_token, signer_token
):
    """Чужой черновик и несуществующий uuid — «не найдено», существование не
    палим; ничего не изменилось, Telegram не звали."""
    await _add_gora_draft(11, "1" * 32, created_by="@someoneelse")
    await _add_gora_draft(12, "2" * 32, created_by="@itolstov")
    before = _snapshot(d2_stand)
    for token, uuid in (
        (signer_token, "1" * 32),  # goramember: не автор
        (
            secretary_token,
            "1" * 32,
        ),  # публикация чужого секретарю закрыта (правка — отдельно)
        (secretary_token, "f" * 32),  # нет такого
    ):
        is_error, text = await _call(client, token, "d2_publish", {"uuid": uuid})
        assert is_error and "не найдено" in text
    assert _snapshot(d2_stand) == before
    assert d2_stand.tg_calls() == []


@pytest.mark.asyncio
async def test_publish_limit_per_day(
    client, d2_stand, db_pool, signer_token, secretary_token
):
    """Лимит публикаций — на токен, в сутки; исчерпан — ошибка, черновик
    остаётся черновиком, пост не отправляется. Второй токен того же владельца
    — свой счётчик (решение 2026-12-27: агенты одного человека друг друга не
    блокируют)."""
    uuids = []
    for n in range(MCP_PUBLISH_PER_DAY + 1):
        uuid = str(n + 1) * 32
        await _add_gora_draft(20 + n, uuid, created_by="@goramember")
        uuids.append(uuid)
    for uuid in uuids[:MCP_PUBLISH_PER_DAY]:
        is_error, payload = await _call(
            client, signer_token, "d2_publish", {"uuid": uuid}
        )
        assert not is_error, payload
    is_error, text = await _call(
        client, signer_token, "d2_publish", {"uuid": uuids[-1]}
    )
    assert is_error and "лимит публикаций исчерпан" in text
    assert not _row(d2_stand, uuids[-1]).get("TELEGRAM_LINK")
    assert _methods(d2_stand) == ["sendRichMessage"] * MCP_PUBLISH_PER_DAY

    async with db_pool() as session:
        second = await create_token(
            session, GORA_SIGNER_ID, "goramember", "d2", label="bot-2"
        )
    is_error, payload = await _call(client, second, "d2_publish", {"uuid": uuids[-1]})
    assert not is_error, payload
    assert _methods(d2_stand) == ["sendRichMessage"] * (MCP_PUBLISH_PER_DAY + 1)
    # Счётчики — на токен: у второго свой, у другого владельца — нетронут.
    assert (
        mcp.mcp_counters.used(hash_token(signer_token), "publish")
        == MCP_PUBLISH_PER_DAY
    )
    assert mcp.mcp_counters.used(hash_token(second), "publish") == 1
    assert mcp.mcp_counters.used(hash_token(secretary_token), "publish") == 0


def test_daily_counter_take_undo_and_utc_day():
    """Слот занимается до сетевых вызовов (take), возвращается при сбое (undo);
    сутки по UTC независимо от смещения переданного времени; вчерашнее не копится.
    Ключ — hash токена."""
    counter = DailyCounter()
    day1 = datetime(2026, 12, 1, 23, 59, tzinfo=timezone.utc)
    assert counter.take("a", "publish", 2, now=day1)
    assert counter.take("a", "publish", 2, now=day1)
    assert not counter.take("a", "publish", 2, now=day1)  # лимит исчерпан
    assert counter.take("b", "publish", 2, now=day1)  # другой токен
    assert counter.take("a", "edit_published", 2, now=day1)  # другой ключ
    counter.undo("a", "publish", now=day1)  # публикация не состоялась
    assert counter.used("a", "publish", now=day1) == 1
    assert (
        counter.used("a", "publish", now=day1 + timedelta(minutes=1)) == 0
    )  # новые сутки
    # 01:59 +04:00 — это ещё 21:59 UTC предыдущих суток.
    assert (
        counter.used(
            "a",
            "publish",
            now=datetime(2026, 12, 2, 1, 59, tzinfo=timezone(timedelta(hours=4))),
        )
        == 1
    )
    counter.undo("a", "publish", now=day1)  # ниже нуля не уходит
    counter.undo("a", "publish", now=day1)
    assert counter.used("a", "publish", now=day1) == 0
    counter.take("a", "publish", 2, now=day1 + timedelta(minutes=1))
    assert counter._counts == {("a", "publish", "2026-12-02"): 1}


# ------------------------------------------------------ Правка в окне


@pytest.mark.asyncio
async def test_update_published_in_window_edits_post(client, d2_stand, signer_token):
    """Своё опубликованное чтение в окне: тело и статус правятся, пост в
    Telegram редактируется (без нового сообщения), старая версия — в лог,
    ответ содержит telegram_updated."""
    uuid = "3" * 32
    await _add_gora_draft(
        30,
        uuid,
        created_by="@GoraMember",
        link="https://t.me/c/1767165598/77",
        updated_at=_iso(3),
        status="❗️ #active",
    )
    _, before = await _call(client, signer_token, "d2_get_question", {"uuid": uuid})
    assert (
        before["readings"][0]["can_update"] and before["readings"][0]["editable_until"]
    )

    is_error, payload = await _call(
        client,
        signer_token,
        "d2_update_draft",
        {"uuid": uuid, "body": "<p>Новый текст</p>"},
    )
    assert not is_error, payload
    assert payload == {"uuid": uuid, "updated": ["BODY"], "telegram_updated": True}
    row = _row(d2_stand, uuid)
    assert row["BODY"] == "<p>Новый текст</p>" and row["UPDATED_AT"] != _iso(3)
    log = d2_stand.rows("D2_QUESTION_LOG")[-1]
    assert (log["UUID"], log["BODY"], log["EDITED_BY"], log["SOURCE"]) == (
        uuid,
        "<p>Исходный текст</p>",
        "@goramember",
        "mcp",
    )
    calls = d2_stand.tg_calls()
    assert [c["method"] for c in calls] == ["editMessageText"]
    assert int(calls[0]["payload"]["message_id"]) == 77
    assert "Новый текст" in _texts(_blocks(calls[0]))

    # Статус в окне — та же правка (тот же пост редактируется).
    is_error, payload = await _call(
        client, signer_token, "d2_update_draft", {"uuid": uuid, "status": "✅ #done"}
    )
    assert (
        not is_error
        and payload["updated"] == ["STATUS"]
        and payload["telegram_updated"]
    )
    assert _row(d2_stand, uuid)["STATUS"] == "✅ #done"
    assert _methods(d2_stand) == ["editMessageText", "editMessageText"]
    # Тело не менялось — второй записи лога нет.
    assert len(d2_stand.rows("D2_QUESTION_LOG")) == 1


@pytest.mark.asyncio
async def test_update_published_outside_window_rejected(client, d2_stand, signer_token):
    """Окно закрыто (последнее сохранение 8 дней назад): правка отклонена с
    датой, строка и пост не тронуты. Черновик правится без окна."""
    old = "4" * 32
    await _add_gora_draft(
        40,
        old,
        created_by="@goramember",
        link="https://t.me/c/1767165598/78",
        updated_at=_iso(8),
    )
    draft = "5" * 32
    await _add_gora_draft(41, draft, created_by="@goramember")
    before = _snapshot(d2_stand)
    is_error, text = await _call(
        client, signer_token, "d2_update_draft", {"uuid": old, "body": "<p>x</p>"}
    )
    assert is_error and "окно правки опубликованного чтения закрыто" in text
    assert _snapshot(d2_stand) == before and d2_stand.tg_calls() == []
    _, info = await _call(client, signer_token, "d2_get_question", {"uuid": old})
    assert info["readings"][0]["is_owner"] and not info["readings"][0]["can_update"]

    is_error, payload = await _call(
        client, signer_token, "d2_update_draft", {"uuid": draft, "body": "<p>x</p>"}
    )
    assert not is_error and "telegram_updated" not in payload
    assert _row(d2_stand, draft)["BODY"] == "<p>x</p>" and d2_stand.tg_calls() == []


@pytest.mark.asyncio
async def test_update_edit_limit_per_day(client, d2_stand, signer_token):
    uuid = "6" * 32
    await _add_gora_draft(
        60,
        uuid,
        created_by="@goramember",
        link="https://t.me/c/1767165598/79",
        updated_at=_iso(1),
    )
    for _ in range(mcp.MCP_EDIT_PUBLISHED_PER_DAY):
        is_error, payload = await _call(
            client, signer_token, "d2_update_draft", {"uuid": uuid, "body": "<p>v</p>"}
        )
        assert not is_error, payload
    is_error, text = await _call(
        client, signer_token, "d2_update_draft", {"uuid": uuid, "body": "<p>ещё</p>"}
    )
    assert is_error and "лимит правок опубликованного исчерпан" in text


# ------------------------------------------------------------ Перенос


@pytest.mark.asyncio
async def test_next_reading_draft_then_publish_closes_previous(
    client, d2_stand, signer_token
):
    """Перенос: d2_create_draft с parent_uuid — черновик следующего чтения того
    же вопроса (без поста); d2_publish по нему — новый пост, прошлое чтение
    получает ☑️ #next и ссылку; повторный черновик того же чтения — ошибка с
    uuid существующего; чужой parent_uuid — «не найдено»."""
    _, created = await _call(
        client,
        signer_token,
        "d2_create_draft",
        {"org": "GORA", "title": "Перенос", "body": "<p>Первое чтение</p>"},
    )
    _, first = await _call(
        client, signer_token, "d2_publish", {"uuid": created["uuid"]}
    )
    first_link = first["telegram_link"]

    is_error, second = await _call(
        client,
        signer_token,
        "d2_create_draft",
        {"parent_uuid": created["uuid"], "body": "<p>Второе чтение</p>"},
    )
    assert not is_error, second
    assert (second["number"], second["reading"]) == (created["number"], 2)
    row = _row(d2_stand, second["uuid"])
    assert (
        row["CREATED_BY"] == "@goramember"
        and not row.get("TELEGRAM_LINK")
        and row["UPDATED_AT"]
    )
    assert len(d2_stand.tg_calls()) == 1  # черновик — без поста

    # Тот же запрос ещё раз — черновик чтения 2 уже есть.
    is_error, text = await _call(
        client,
        signer_token,
        "d2_create_draft",
        {"parent_uuid": created["uuid"], "body": "<p>дубль</p>"},
    )
    assert is_error and "уже существует" in text and second["uuid"] in text
    # Смена чтения задом наперёд и лишние поля — ошибки, ничего не пишется.
    before = _snapshot(d2_stand)
    is_error, text = await _call(
        client,
        signer_token,
        "d2_create_draft",
        {"parent_uuid": created["uuid"], "reading": 1, "body": "<p>x</p>"},
    )
    assert is_error and "больше 1" in text
    is_error, text = await _call(
        client,
        signer_token,
        "d2_create_draft",
        {"parent_uuid": created["uuid"], "org": "GORA", "body": "<p>x</p>"},
    )
    assert is_error and "не нужны" in text
    is_error, text = await _call(
        client,
        signer_token,
        "d2_create_draft",
        {"parent_uuid": created["uuid"], "body": "<p>x</p>", "reading": 5},
    )
    assert is_error and "вне диапазона" in text
    assert _snapshot(d2_stand) == before

    is_error, published = await _call(
        client, signer_token, "d2_publish", {"uuid": second["uuid"]}
    )
    assert not is_error, published
    assert published["previous_reading"] == {
        "reading": 1,
        "status": "☑️ #next",
        "post_updated": True,
    }
    assert _row(d2_stand, created["uuid"])["STATUS"] == "☑️ #next"
    assert _row(d2_stand, second["uuid"])["TELEGRAM_LINK"] == published["telegram_link"]
    send1, send2, edit = d2_stand.tg_calls()
    assert (send1["method"], send2["method"], edit["method"]) == (
        "sendRichMessage",
        "sendRichMessage",
        "editMessageText",
    )
    assert int(edit["payload"]["message_id"]) == int(first_link.rsplit("/", 1)[-1])
    assert _texts(_blocks(edit))[0] == {"type": "bold", "text": "☑️ #next"}
    assert {
        "type": "url",
        "url": published["telegram_link"],
        "text": "Второе чтение",
    } in _texts(_blocks(edit))
    # Последнее чтение теперь второе: следующее — третье, дальше некуда.
    _, info = await _call(
        client, signer_token, "d2_get_question", {"uuid": second["uuid"]}
    )
    assert info["next_reading"] == 3 and info["can_open_next_reading"]


@pytest.mark.asyncio
async def test_parent_uuid_foreign_hidden(
    client, d2_stand, secretary_token, signer_token
):
    await _add_gora_draft(
        70, "7" * 32, created_by="@itolstov", link="https://t.me/c/1767165598/80"
    )
    before = _snapshot(d2_stand)
    is_error, text = await _call(
        client,
        signer_token,
        "d2_create_draft",
        {"parent_uuid": "7" * 32, "body": "<p>x</p>"},
    )
    assert is_error and "не найдено" in text
    _, info = await _call(client, signer_token, "d2_get_question", {"uuid": "7" * 32})
    assert not info["can_open_next_reading"] and not info["readings"][0]["is_owner"]
    assert _snapshot(d2_stand) == before


@pytest.mark.asyncio
async def test_llms_txt_documents_publish_and_window(client):
    """/llms.txt — контракт для агентов: публикация, перенос, окно и лимиты."""
    body = (await (await client.get("/llms.txt")).get_data()).decode("utf-8")
    for needle in (
        "d2_publish",
        "parent_uuid",
        "7 days after the last save",
        "10 edits of published readings",
        " YOUR OWN readings",
    ):
        assert needle in body, needle
    assert "Drafts only" not in body


@pytest.mark.asyncio
async def test_web_save_reopens_window_for_agent(client, d2_stand, signer_token):
    """Окно, закрытое для агента, открывается сохранением человека через веб
    (решение владельца): UPDATED_AT обновляется, editable_until уходит вперёд."""
    uuid = "8" * 32
    await _add_gora_draft(
        80,
        uuid,
        created_by="@goramember",
        link="https://t.me/c/1767165598/81",
        updated_at=_iso(8),
        body="<p>Старый текст</p>",
    )
    is_error, text = await _call(
        client, signer_token, "d2_update_draft", {"uuid": uuid, "body": "<p>x</p>"}
    )
    assert is_error and "окно правки опубликованного чтения закрыто" in text

    async with client.session_transaction() as session:
        session["userdata"] = {"id": GORA_SIGNER_ID, "username": "goramember"}
        session["user_id"] = GORA_SIGNER_ID
        session["d2_org"] = "GORA"
    response = await client.post(
        f"/d2/{uuid}",
        form={
            "short_subject": "Тема",
            "inquiry": "<p>Правка человека</p>",
            "status": "❗️ #active",
            "reading": "1",
            "tags": "",
        },
    )
    assert response.status_code == 302
    _, info = await _call(client, signer_token, "d2_get_question", {"uuid": uuid})
    reading = info["readings"][0]
    assert reading["can_update"] and reading["updated_at"] != _iso(8)
    assert datetime.fromisoformat(reading["editable_until"]) > datetime.now(
        timezone.utc
    ) + timedelta(days=6)

    is_error, payload = await _call(
        client,
        signer_token,
        "d2_update_draft",
        {"uuid": uuid, "body": "<p>Правка агента</p>"},
    )
    assert not is_error and payload["telegram_updated"] is True
    assert _row(d2_stand, uuid)["BODY"] == "<p>Правка агента</p>"
    # В логе обе старые версии: человека (web) и агента (mcp).
    log = d2_stand.rows("D2_QUESTION_LOG")
    assert [(r["SOURCE"], r["BODY"]) for r in log[-2:]] == [
        ("web", "<p>Старый текст</p>"),
        ("mcp", "<p>Правка человека</p>"),
    ]


@pytest.mark.asyncio
async def test_update_published_legacy_row_without_updated_at(
    client, d2_stand, signer_token
):
    """Строка до колонки UPDATED_AT: часы от CREATED_AT — окно закрыто, даты в
    ошибке нет. Теги и тема опубликованного: теги правят пост (строка статуса),
    тема — только вопрос, без обращения к Telegram."""
    legacy = "9" * 32
    await _add_gora_draft(
        90,
        legacy,
        created_by="@goramember",
        link="https://t.me/c/1767165598/82",
        body="<p>Легаси</p>",
    )
    assert _row(d2_stand, legacy)["CREATED_AT"] == "2026-01-01T00:00:00+00:00"
    is_error, text = await _call(
        client, signer_token, "d2_update_draft", {"uuid": legacy, "body": "<p>x</p>"}
    )
    # Дата окончания известна из CREATED_AT: 2026-01-01 + 7 дней.
    assert is_error and "окно закрылось 2026-01-08" in text

    fresh = "a" * 32
    await _add_gora_draft(
        91,
        fresh,
        created_by="@goramember",
        link="https://t.me/c/1767165598/83",
        updated_at=_iso(1),
        body="<p>Свежее</p>",
    )
    is_error, payload = await _call(
        client,
        signer_token,
        "d2_update_draft",
        {"uuid": fresh, "tags": "#tech", "title": "Новая тема"},
    )
    assert not is_error and payload == {
        "uuid": fresh,
        "updated": ["TAGS", "title"],
        "telegram_updated": True,
    }
    assert _row(d2_stand, fresh)["TAGS"] == "#tech"
    assert (
        next(
            q
            for q in d2_stand.rows("QUESTIONS")
            if q["NUMBER"] == 91 and q["ORG"] == "GORA"
        )["TITLE"]
        == "Новая тема"
    )
    edit = d2_stand.tg_calls()[-1]
    assert (
        edit["method"] == "editMessageText" and int(edit["payload"]["message_id"]) == 83
    )
    assert _texts(_blocks(edit))[0] == {"type": "bold", "text": "❗️ #active #tech"}


@pytest.mark.asyncio
async def test_parent_uuid_explicit_fields_and_title_required(
    client, d2_stand, signer_token
):
    _, created = await _call(
        client,
        signer_token,
        "d2_create_draft",
        {"org": "GORA", "title": "Старая тема", "body": "<p>Первое</p>"},
    )
    is_error, second = await _call(
        client,
        signer_token,
        "d2_create_draft",
        {
            "parent_uuid": created["uuid"],
            "body": "<p>Второе</p>",
            "title": "Новая тема",
            "status": "☑️ #next",
            "tags": "#tech",
        },
    )
    assert not is_error, second
    row = _row(d2_stand, second["uuid"])
    assert (row["STATUS"], row["TAGS"], row["READING"]) == ("☑️ #next", "#tech", 2)
    assert (
        next(
            q
            for q in d2_stand.rows("QUESTIONS")
            if q["NUMBER"] == created["number"] and q["ORG"] == "GORA"
        )["TITLE"]
        == "Новая тема"
    )
    # Тема вопроса менялась — старая в логе, привязана к строке-родителю.
    assert d2_stand.rows("D2_QUESTION_LOG")[-1]["TITLE"] == "Старая тема"
    is_error, text = await _call(
        client,
        signer_token,
        "d2_create_draft",
        {"parent_uuid": second["uuid"], "body": "<p>x</p>", "title": "  "},
    )
    assert is_error and "title" in text
    # Default reading за пределом числа чтений орги (GORA: 3) — ошибка диапазона.
    third = await _call(
        client,
        signer_token,
        "d2_create_draft",
        {"parent_uuid": second["uuid"], "body": "<p>x</p>"},
    )
    assert not third[0]
    fourth = await _call(
        client,
        signer_token,
        "d2_create_draft",
        {"parent_uuid": third[1]["uuid"], "body": "<p>x</p>"},
    )
    assert fourth[0] and "вне диапазона" in fourth[1]


@pytest.mark.asyncio
async def test_can_publish_false_when_reading_below_published(
    client, d2_stand, signer_token
):
    """Права на слуху и гейт не расходятся: черновик чтения младше
    опубликованного — can_publish False и отказ с тем же основанием."""
    question_id = await _add_gora_draft(
        96, "c" * 32, created_by="@goramember", reading=1
    )
    # Второе чтение того же вопроса уже опубликовано.
    await grist_manager.post_data(
        MTLGrist.QUESTION_DATA,
        {
            "records": [
                {
                    "fields": {
                        "QUESTION_ID": question_id,
                        "READING": 2,
                        "UUID": "b" * 32,
                        "BODY": "<p>r2</p>",
                        "STATUS": "❗️ #active",
                        "CREATED_BY": "@goramember",
                        "TELEGRAM_LINK": "https://t.me/c/1767165598/84",
                    }
                }
            ]
        },
    )
    _d2_invalidate_cache()
    _, info = await _call(client, signer_token, "d2_get_question", {"uuid": "c" * 32})
    reading = info["readings"][0]
    assert reading["is_owner"] and reading["can_update"] and not reading["can_publish"]
    is_error, text = await _call(client, signer_token, "d2_publish", {"uuid": "c" * 32})
    assert is_error and "не старше опубликованного (2)" in text
    assert d2_stand.tg_calls() == []


@pytest.mark.asyncio
async def test_update_limit_not_spent_on_rejected_calls(client, d2_stand, signer_token):
    """Отказ валидации и пустой вызов не списывают лимит правок; чужое
    опубликованное чтение — «не найдено»."""
    uuid = "f" * 32
    await _add_gora_draft(
        98,
        uuid,
        created_by="@goramember",
        link="https://t.me/c/1767165598/85",
        updated_at=_iso(1),
    )
    foreign = "7" * 32
    await _add_gora_draft(
        99,
        foreign,
        created_by="@itolstov",
        link="https://t.me/c/1767165598/86",
        updated_at=_iso(1),
    )
    before = _snapshot(d2_stand)
    for arguments in (
        {"uuid": uuid, "status": "нет такого"},
        {"uuid": uuid, "tags": "не-тег"},
        {"uuid": uuid, "title": "  "},
        {"uuid": foreign, "body": "<p>x</p>"},
    ):
        is_error, text = await _call(client, signer_token, "d2_update_draft", arguments)
        assert is_error, arguments
    assert "не найдено" in text
    # Пустой вызов — не ошибка и не правка.
    is_error, payload = await _call(
        client, signer_token, "d2_update_draft", {"uuid": uuid}
    )
    assert not is_error and payload == {"uuid": uuid, "updated": []}
    assert _snapshot(d2_stand) == before
    assert mcp.mcp_counters.used(hash_token(signer_token), "edit_published") == 0
    is_error, payload = await _call(
        client, signer_token, "d2_update_draft", {"uuid": uuid, "body": "<p>ok</p>"}
    )
    assert not is_error and payload["telegram_updated"] is True
    assert mcp.mcp_counters.used(hash_token(signer_token), "edit_published") == 1


@pytest.mark.asyncio
async def test_parent_uuid_can_skip_to_any_later_reading(
    client, d2_stand, signer_token
):
    """Из первого чтения — сразу в третье (без второго): parent_uuid с явным
    reading; публикация закрывает первое чтение, в подвале его поста —
    «Третье чтение» (GORA: три чтения)."""
    _, created = await _call(
        client,
        signer_token,
        "d2_create_draft",
        {"org": "GORA", "title": "Скачок", "body": "<p>Первое</p>"},
    )
    _, first = await _call(
        client, signer_token, "d2_publish", {"uuid": created["uuid"]}
    )

    is_error, third = await _call(
        client,
        signer_token,
        "d2_create_draft",
        {"parent_uuid": created["uuid"], "reading": 3, "body": "<p>Третье сразу</p>"},
    )
    assert not is_error, third
    assert third["reading"] == 3 and third["number"] == created["number"]
    assert _row(d2_stand, third["uuid"])["READING"] == 3

    # Второе чтение тоже можно завести позже тем же parent_uuid.
    is_error, second = await _call(
        client,
        signer_token,
        "d2_create_draft",
        {"parent_uuid": created["uuid"], "reading": 2, "body": "<p>Второе позже</p>"},
    )
    assert not is_error, second

    is_error, published = await _call(
        client, signer_token, "d2_publish", {"uuid": third["uuid"]}
    )
    assert not is_error and published["previous_reading"]["reading"] == 1
    assert _row(d2_stand, created["uuid"])["STATUS"] == "☑️ #next"
    edit = d2_stand.tg_calls()[-1]
    assert edit["method"] == "editMessageText"
    assert {
        "type": "url",
        "url": published["telegram_link"],
        "text": "Третье чтение",
    } in _texts(_blocks(edit))
    # Четвёртого чтения в GORA нет.
    is_error, text = await _call(
        client,
        signer_token,
        "d2_create_draft",
        {"parent_uuid": created["uuid"], "reading": 4, "body": "<p>x</p>"},
    )
    assert is_error and "вне диапазона" in text


# ------------------------------------------- Секретарь и доверенные (2026-12-30)


@pytest.mark.asyncio
async def test_secretary_updates_foreign_reading_within_window(
    client, d2_stand, secretary_token
):
    """Секретарь через агента правит чужое чтение своей орги (решение
    владельца 2026-12-30): опубликованное — в окне, пост редактируется, счётчик
    правок списан; вне окна — отказ; черновик — без окна. Публикация чужого
    черновика и перенос — по-прежнему «не найдено». d2_get_question отдаёт
    права заранее."""
    fresh = "1" * 32
    await _add_gora_draft(
        110,
        fresh,
        created_by="@someoneelse",
        link="https://t.me/c/1767165598/90",
        updated_at=_iso(1),
    )
    old = "2" * 32
    await _add_gora_draft(
        111,
        old,
        created_by="@someoneelse",
        link="https://t.me/c/1767165598/91",
        updated_at=_iso(8),
    )
    draft = "3" * 32
    await _add_gora_draft(112, draft, created_by="@someoneelse")

    _, info = await _call(client, secretary_token, "d2_get_question", {"uuid": fresh})
    reading = info["readings"][0]
    assert (
        not reading["is_owner"] and reading["can_update"] and not reading["can_publish"]
    )
    _, info = await _call(client, secretary_token, "d2_get_question", {"uuid": old})
    assert not info["readings"][0]["can_update"] and not info["can_open_next_reading"]

    is_error, payload = await _call(
        client,
        secretary_token,
        "d2_update_draft",
        {"uuid": fresh, "body": "<p>Правка</p>"},
    )
    assert not is_error and payload["telegram_updated"] is True
    row = _row(d2_stand, fresh)
    assert row["BODY"] == "<p>Правка</p>" and row["CREATED_BY"] == "@someoneelse"
    log = d2_stand.rows("D2_QUESTION_LOG")[-1]
    assert (log["EDITED_BY"], log["SOURCE"]) == ("@itolstov", "mcp")
    assert _methods(d2_stand) == ["editMessageText"]
    assert int(d2_stand.tg_calls()[0]["payload"]["message_id"]) == 90
    assert mcp.mcp_counters.used(hash_token(secretary_token), "edit_published") == 1

    is_error, text = await _call(
        client, secretary_token, "d2_update_draft", {"uuid": old, "body": "<p>x</p>"}
    )
    assert is_error and "окно правки опубликованного чтения закрыто" in text

    is_error, payload = await _call(
        client,
        secretary_token,
        "d2_update_draft",
        {"uuid": draft, "body": "<p>Черновик</p>"},
    )
    assert not is_error and payload == {"uuid": draft, "updated": ["BODY"]}

    before = _snapshot(d2_stand)
    is_error, text = await _call(client, secretary_token, "d2_publish", {"uuid": draft})
    assert is_error and "не найдено" in text
    is_error, text = await _call(
        client,
        secretary_token,
        "d2_create_draft",
        {"parent_uuid": fresh, "body": "<p>x</p>"},
    )
    assert is_error and "не найдено" in text
    assert _snapshot(d2_stand) == before and _methods(d2_stand) == ["editMessageText"]


@pytest.mark.asyncio
async def test_delegate_gets_author_rights_via_mcp(client, d2_stand, signer_token):
    """Доверенное лицо автора (решение владельца 2026-12-30) через агента делает
    то же, что автор: правит его чтение (окно, подпись в логе — доверенного),
    публикует его черновик (подвал — автор), открывает следующее чтение — на
    авторе. Чужой автор, пара в другой орге и отзыв прав не дают."""
    await _delegate("GORA", "@itolstov", GORA_SIGNER_ID)
    published = "4" * 32
    await _add_gora_draft(
        113,
        published,
        created_by="@itolstov",
        link="https://t.me/c/1767165598/92",
        updated_at=_iso(1),
    )
    draft = "5" * 32
    await _add_gora_draft(114, draft, created_by="@Itolstov")  # регистр и '@' неважны
    foreign = "6" * 32
    await _add_gora_draft(115, foreign, created_by="@someoneelse")

    _, info = await _call(client, signer_token, "d2_get_question", {"uuid": published})
    reading = info["readings"][0]
    assert not reading["is_owner"] and reading["can_update"]
    assert info["can_open_next_reading"]

    is_error, payload = await _call(
        client,
        signer_token,
        "d2_update_draft",
        {"uuid": published, "body": "<p>Правка</p>"},
    )
    assert not is_error and payload["telegram_updated"] is True
    assert _row(d2_stand, published)["CREATED_BY"] == "@itolstov"
    log = d2_stand.rows("D2_QUESTION_LOG")[-1]
    assert (log["EDITED_BY"], log["SOURCE"]) == ("@goramember", "mcp")

    is_error, result = await _call(client, signer_token, "d2_publish", {"uuid": draft})
    assert not is_error, result
    assert _row(d2_stand, draft)["CREATED_BY"] == "@Itolstov"
    send = d2_stand.tg_calls()[-1]
    assert any(
        isinstance(t, str) and t.startswith("Added by @Itolstov")
        for t in _texts(_blocks(send))
    )

    # Следующее чтение вопроса автора — остаётся на авторе.
    is_error, second = await _call(
        client,
        signer_token,
        "d2_create_draft",
        {"parent_uuid": published, "body": "<p>Второе чтение</p>"},
    )
    assert not is_error, second
    row = _row(d2_stand, second["uuid"])
    assert (
        row["READING"] == 2
        and row["CREATED_BY"] == "@itolstov"
        and not row.get("TELEGRAM_LINK")
    )

    # Чужой автор — не доверенный ему: прав нет, существование не палим.
    _, info = await _call(client, signer_token, "d2_get_question", {"uuid": foreign})
    assert not info["readings"][0]["can_update"] and not info["can_open_next_reading"]
    is_error, text = await _call(
        client, signer_token, "d2_update_draft", {"uuid": foreign, "body": "<p>x</p>"}
    )
    assert is_error and "не найдено" in text

    # Пара в другой орге не открывает чужую оргу (гейт видимости).
    await _delegate("PFM", "@itolstov", GORA_SIGNER_ID)
    is_error, text = await _call(
        client,
        signer_token,
        "d2_get_question",
        {"uuid": "aaaabbbbccccddddeeeeffff00001111"},
    )
    assert is_error and "не найдено" in text

    # Отзыв доверия — строка пары гаснет, права закрываются.
    pair = next(r for r in d2_stand.rows("D2_DELEGATES") if r["ORG"] == "GORA")
    await grist_manager.patch_data(
        MTLGrist.D2_DELEGATES,
        {"records": [{"id": pair["id"], "fields": {"ACTIVE": False}}]},
    )
    _d2_invalidate_cache()
    _, info = await _call(client, signer_token, "d2_get_question", {"uuid": published})
    assert not info["readings"][0]["can_update"] and not info["can_open_next_reading"]
    is_error, text = await _call(
        client, signer_token, "d2_update_draft", {"uuid": published, "body": "<p>x</p>"}
    )
    assert is_error and "не найдено" in text
