"""Сервис операций над чтениями (services/d2_readings.py) — на стенде без
моков: Grist-двойник и Telegram-двойник по HTTP (d2_stand), права и окно —
чистые предикаты с фиксированным временем.

Проверяются факты, а не собственные ожидания: строки двойника (TELEGRAM_LINK,
UPDATED_AT, STATUS, лог со старым текстом), записи tg-log (метод, chat_id,
message_id, rich-блоки поста).
"""

import json
from datetime import datetime, timezone

import pytest

from other.grist_tools import MTLGrist, grist_manager
from routers.decision import _d2_invalidate_cache
from services.d2_readings import (
    EDIT_WINDOW,
    Actor,
    QuestionOpError,
    can_edit_row,
    can_open_next_mcp,
    can_publish_mcp,
    can_publish_web,
    can_update_mcp,
    clock_of,
    create_question,
    editable_until,
    is_owner,
    next_reading_owner,
    open_next_reading,
    publish_reading,
    save_reading,
)

pytestmark = pytest.mark.core

WEB = Actor(1837984392, "Itolstov", "web")  # регистр и '@' неважны → @itolstov
AGENT = Actor(24680, "goramember", "mcp")
NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)

GORA_DRAFT = "aaaabbbbccccddddeeeeffff00003333"  # GORA вопрос 1, черновик (сид)
PFM2_R1 = "aaaabbbbccccddddeeeeffff00005555"  # PFM вопрос 2, чтение 1, #active
PFM3_R1 = "aaaabbbbccccddddeeeeffff00006666"  # PFM вопрос 3, чтение 1, #control
R2_DRAFT = "b" * 32


def _blocks(call: dict) -> list[dict]:
    return json.loads(call["payload"]["rich_message"])["blocks"]


def _texts(blocks: list[dict]) -> list:
    """Тексты абзацев: плоские — строки, ссылки/жирные — словари узлов."""
    return [b.get("text") for b in blocks if b.get("type") == "paragraph"]


async def _row(uuid: str):
    from routers.decision import _find_question_row

    row, question = await _find_question_row(uuid)
    assert row is not None and question is not None, uuid
    return row, question


async def _add_reading(question_id, uuid, *, reading, body, created_by="@itolstov"):
    """Строка чтения существующего вопроса напрямую в двойник (как сид)."""
    await grist_manager.post_data(
        MTLGrist.QUESTION_DATA,
        {
            "records": [
                {
                    "fields": {
                        "QUESTION_ID": question_id,
                        "READING": reading,
                        "UUID": uuid,
                        "BODY": body,
                        "EXTRA": "",
                        "STATUS": "❗️ #active",
                        "CREATED_BY": created_by,
                        "CREATED_AT": "2026-01-01T00:00:00+00:00",
                    }
                }
            ]
        },
    )
    _d2_invalidate_cache()
    return await _row(uuid)


def _question(stand, question_id: int) -> dict:
    return next(q for q in stand.rows("QUESTIONS") if q["id"] == question_id)


# ------------------------------------------------------------ Предикаты


def test_owner_is_username_without_at_or_case():
    row = {"CREATED_BY": "@Itolstov"}
    assert is_owner(row, "itolstov") and is_owner(row, " @ITOLSTOV ")
    assert not is_owner(row, "attid")
    assert not is_owner({}, "itolstov")  # без автора — ничей
    assert not is_owner(None, "itolstov")


def test_web_rights_own_or_secretary():
    own = {"CREATED_BY": "@itolstov", "TELEGRAM_LINK": ""}
    foreign = {"CREATED_BY": "@x", "TELEGRAM_LINK": "https://t.me/c/1/2"}
    # Правка: автор или секретарь.
    assert can_edit_row(is_secretary=False, row=own, username="itolstov")
    assert not can_edit_row(is_secretary=False, row=foreign, username="itolstov")
    assert can_edit_row(is_secretary=True, row=foreign, username="itolstov")
    # Публикация: секретарь — всегда (и републикация), автор — свой черновик.
    published_own = {**own, "TELEGRAM_LINK": "https://t.me/c/1/2"}
    assert can_publish_web(is_secretary=False, row=own, username="itolstov")
    assert not can_publish_web(
        is_secretary=False, row=published_own, username="itolstov"
    )
    assert can_publish_web(is_secretary=True, row=published_own, username="attid")


def test_mcp_rights_own_draft_only():
    own_draft = {"CREATED_BY": "@itolstov", "TELEGRAM_LINK": ""}
    own_published = {**own_draft, "TELEGRAM_LINK": "https://t.me/c/1/2"}
    assert can_publish_mcp(own_draft, "itolstov") == (True, "")
    assert can_publish_mcp(own_published, "itolstov") == (False, "already_published")
    assert can_publish_mcp(own_draft, "attid") == (False, "not_owner")
    assert can_open_next_mcp(own_published, "attid") == (False, "not_owner")
    assert can_open_next_mcp(own_published, "itolstov") == (True, "")


def test_delegate_has_author_rights():
    """Доверенное лицо автора (флаг от маршрута — активная пара D2_DELEGATES)
    имеет права автора, решение владельца 2026-12-30: правка и публикация
    его черновика в вебе, публикация и перенос в MCP. Републикация
    опубликованного — не авторское право, у доверенного его нет."""
    foreign_draft = {"CREATED_BY": "@author", "TELEGRAM_LINK": ""}
    foreign_published = {**foreign_draft, "TELEGRAM_LINK": "https://t.me/c/1/2"}
    assert can_edit_row(
        is_secretary=False, row=foreign_draft, username="delegate", is_delegate=True
    )
    assert not can_edit_row(  # без пары — чужое как несуществующее
        is_secretary=False, row=foreign_draft, username="delegate"
    )
    assert can_publish_web(
        is_secretary=False, row=foreign_draft, username="delegate", is_delegate=True
    )
    assert not can_publish_web(
        is_secretary=False, row=foreign_published, username="delegate", is_delegate=True
    )
    assert can_publish_mcp(foreign_draft, "delegate", is_delegate=True) == (True, "")
    assert can_publish_mcp(foreign_published, "delegate", is_delegate=True) == (
        False,
        "already_published",
    )
    assert can_open_next_mcp(foreign_published, "delegate", is_delegate=True) == (
        True,
        "",
    )
    fresh = {
        **foreign_published,
        "CREATED_AT": "2026-01-01T00:00:00",
        "UPDATED_AT": "2026-11-25T12:00:00+00:00",
    }
    until = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
    assert can_update_mcp(fresh, "delegate", now=NOW, is_delegate=True) == (
        True,
        "",
        until,
    )
    # Окно для доверенного то же, что для автора.
    assert (
        can_update_mcp(fresh, "delegate", now=NOW + EDIT_WINDOW, is_delegate=True)[1]
        == "window_closed"
    )


def test_secretary_updates_foreign_via_mcp_within_window():
    """Секретарь через агента правит любое чтение своей орги (решение
    владельца 2026-12-30) — только правка: окно 7 дней как у автора, а
    публикация чужого черновика и перенос остаются в вебе."""
    fresh = {
        "CREATED_BY": "@author",
        "TELEGRAM_LINK": "https://t.me/c/1/5",
        "CREATED_AT": "2026-01-01T00:00:00",
        "UPDATED_AT": "2026-11-25T12:00:00+00:00",
    }
    until = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
    assert can_update_mcp(fresh, "secretary", now=NOW, is_secretary=True) == (
        True,
        "",
        until,
    )
    assert (
        can_update_mcp(fresh, "secretary", now=NOW + EDIT_WINDOW, is_secretary=True)[1]
        == "window_closed"
    )
    draft = {"CREATED_BY": "@author", "TELEGRAM_LINK": ""}
    assert can_update_mcp(draft, "secretary", now=NOW, is_secretary=True) == (
        True,
        "",
        None,
    )
    assert can_publish_mcp(draft, "secretary") == (False, "not_owner")
    assert can_open_next_mcp(fresh, "secretary") == (False, "not_owner")


def test_next_reading_owner_for_delegate():
    """Новое чтение, открытое доверенным лицом, остаётся на авторе вопроса
    (иначе автор терял бы права на него); сам автор и секретарь открывают
    чтение на себе, как раньше."""
    row = {"CREATED_BY": "@author"}
    assert next_reading_owner(row, "delegate", is_delegate=True) == "@author"
    assert next_reading_owner(row, "author", is_delegate=False) is None
    assert next_reading_owner(row, "secretary", is_delegate=False) is None
    assert next_reading_owner({}, "delegate", is_delegate=True) is None
    assert next_reading_owner(None, "delegate", is_delegate=True) is None


def test_window_counts_from_updated_at_then_created_at():
    fresh = {
        "CREATED_BY": "@x",
        "TELEGRAM_LINK": "https://t.me/c/1/5",
        "CREATED_AT": "2026-01-01T00:00:00",
        "UPDATED_AT": "2026-11-25T12:00:00+00:00",
    }
    until = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
    assert clock_of(fresh) == datetime(2026, 11, 25, 12, 0, tzinfo=timezone.utc)
    assert editable_until(fresh) == until
    assert can_update_mcp(fresh, "x", now=NOW) == (True, "", until)
    # Граница закрыта: ровно через 7 дней править уже нельзя.
    assert can_update_mcp(fresh, "x", now=NOW + EDIT_WINDOW) == (
        False,
        "window_closed",
        until,
    )
    # Строка до колонки: часы от CREATED_AT (наивное время = UTC).
    legacy = {
        "CREATED_BY": "@x",
        "TELEGRAM_LINK": "https://t.me/c/1/5",
        "CREATED_AT": "2026-01-01T00:00:00",
    }
    assert editable_until(legacy) == datetime(2026, 1, 8, tzinfo=timezone.utc)
    assert can_update_mcp(legacy, "x", now=NOW)[1] == "window_closed"
    # Нет часов вовсе — окно закрыто, не «вечно открыто».
    assert (
        can_update_mcp(
            {"CREATED_BY": "@x", "TELEGRAM_LINK": "https://t.me/c/1/5"}, "x", now=NOW
        )[1]
        == "window_closed"
    )
    # Черновик правится без окна; чужое — не ваше, окно ни при чём.
    draft = {"CREATED_BY": "@x", "TELEGRAM_LINK": ""}
    assert editable_until(draft) is None
    assert can_update_mcp(draft, "x", now=NOW) == (True, "", None)
    assert can_update_mcp({**fresh, "CREATED_BY": "@x"}, "y", now=NOW) == (
        False,
        "not_owner",
        None,
    )


# ------------------------------------------------------------ Операции


@pytest.mark.asyncio
async def test_create_question_draft_then_publish(app, d2_stand):
    async with app.test_request_context("/"):
        created = await create_question(
            "PFM",
            title="Новый вопрос",
            body="<p>Тело вопроса</p>",
            status="❗️ #active",
            tags=["#tech"],
            reading=1,
            actor=AGENT,
            as_draft=True,
        )
        assert created.number == 4  # в PFM сид: 1, 2, 3 → следующий 4
        row = d2_stand.row("QUESTION_DATA", created.uuid)
        assert row["CREATED_BY"] == "@goramember" and row["TAGS"] == "#tech"
        assert row["UPDATED_AT"] and not row.get("TELEGRAM_LINK")
        assert d2_stand.tg_calls() == []  # черновик — Telegram не звали

        published = await create_question(
            "PFM",
            title="Ещё вопрос",
            body="<p>Второй новый</p>",
            status="❗️ #active",
            tags=[],
            reading=1,
            actor=AGENT,
        )
        assert published.number == 5
        row = d2_stand.row("QUESTION_DATA", published.uuid)
        assert (
            row["TELEGRAM_LINK"] == f"https://t.me/c/1863399780/{published.message_id}"
        )
        calls = d2_stand.tg_calls()
        assert [c["method"] for c in calls] == ["sendRichMessage"]
        assert calls[0]["payload"]["chat_id"] == "-1001863399780"
        texts = _texts(_blocks(calls[0]))
        assert texts[0] == {"type": "bold", "text": "❗️ #active"}
        assert "Второй новый" in texts and "Added by @goramember" in texts

        with pytest.raises(QuestionOpError) as taken:
            await create_question(
                "PFM",
                title="x",
                body="<p>x</p>",
                status="❗️ #active",
                tags=[],
                reading=1,
                actor=AGENT,
                number=1,
            )
        assert taken.value.code == "number_taken"
        assert taken.value.details["uuid"] == "aaaabbbbccccddddeeeeffff00001111"

        with pytest.raises(QuestionOpError) as ranged:
            await create_question(
                "PFM",
                title="x",
                body="<p>x</p>",
                status="❗️ #active",
                tags=[],
                reading=4,
                actor=AGENT,
            )
        assert ranged.value.code == "reading_range" and ranged.value.details["max"] == 3


@pytest.mark.asyncio
async def test_publish_draft_posts_and_starts_clock(app, d2_stand):
    row, question = await _row(GORA_DRAFT)
    assert (
        not row.get("TELEGRAM_LINK") and question["READING"] == 2
    )  # сид: вопрос на чтении 2, строка — черновик чтения 1
    async with app.test_request_context("/"):
        result = await publish_reading(row, question, AGENT)
    assert result.message_id and not result.republished
    assert result.telegram_link == f"https://t.me/c/1767165598/{result.message_id}"
    assert result.previous is None  # младше опубликованных — прошлого нет
    # Текущее чтение вопроса двигается только вперёд: публикация чтения 1
    # не понижает READING вопроса (2).
    assert _question(d2_stand, 4)["READING"] == 2
    row = d2_stand.row("QUESTION_DATA", GORA_DRAFT)
    assert row["TELEGRAM_LINK"] == result.telegram_link and row["UPDATED_AT"]
    calls = d2_stand.tg_calls()
    assert [c["method"] for c in calls] == ["sendRichMessage"]
    assert _texts(_blocks(calls[0]))[0] == {"type": "bold", "text": "✅ #done"}


@pytest.mark.asyncio
async def test_publish_next_reading_closes_previous(app, d2_stand):
    """Публикация черновика следующего чтения (кнопка «Опубликовать» и MCP):
    новый пост, прошлое чтение ❗️ #active → ☑️ #next в Grist и в его посте,
    со ссылкой на новое; вопрос переходит на новое чтение."""
    row, question = await _add_reading(
        2, R2_DRAFT, reading=2, body="<p>Второе чтение</p>", created_by="@goramember"
    )
    async with app.test_request_context("/"):
        result = await publish_reading(row, question, AGENT)
    assert result.previous["UUID"] == PFM2_R1 and result.previous_post_updated
    previous = d2_stand.row("QUESTION_DATA", PFM2_R1)
    assert previous["STATUS"] == "☑️ #next"
    assert (
        d2_stand.row("QUESTION_DATA", R2_DRAFT)["TELEGRAM_LINK"] == result.telegram_link
    )
    assert _question(d2_stand, 2)["READING"] == 2  # текущее чтение вопроса — новое

    send, edit = d2_stand.tg_calls()
    assert (send["method"], edit["method"]) == ("sendRichMessage", "editMessageText")
    # Новый пост: канал второго чтения PFM, в подвале — ссылка на первое.
    assert send["payload"]["chat_id"] == "-1001652080456"
    new_texts = _texts(_blocks(send))
    assert new_texts[0] == {"type": "bold", "text": "❗️ #active"}
    assert {
        "type": "url",
        "url": "https://t.me/c/1863399780/102",
        "text": "Первое чтение",
    } in new_texts
    # Старый пост правится на месте: message_id из его ссылки, #next, своё тело,
    # в подвале ссылка на новое чтение.
    assert int(edit["payload"]["message_id"]) == 102
    old_texts = _texts(_blocks(edit))
    assert old_texts[0] == {"type": "bold", "text": "☑️ #next"}
    assert "Купить сервер: motherboard + EPYC." in old_texts
    assert {
        "type": "url",
        "url": result.telegram_link,
        "text": "Второе чтение",
    } in old_texts


@pytest.mark.asyncio
async def test_republish_edits_post_in_place(app, d2_stand):
    """Уже опубликованное (републикация — веб, секретарь): правка поста на
    месте, ссылка не меняется, новое сообщение не отправляется."""
    row, question = await _row(PFM2_R1)
    old_link = row["TELEGRAM_LINK"]
    async with app.test_request_context("/"):
        result = await publish_reading(row, question, WEB)
    assert result.republished and result.telegram_link == old_link
    assert result.message_id == 102 and result.previous is None
    assert d2_stand.row("QUESTION_DATA", PFM2_R1)["TELEGRAM_LINK"] == old_link
    assert d2_stand.row("QUESTION_DATA", PFM2_R1)["UPDATED_AT"]
    calls = d2_stand.tg_calls()
    assert [c["method"] for c in calls] == ["editMessageText"]
    assert int(calls[0]["payload"]["message_id"]) == 102


@pytest.mark.asyncio
async def test_open_next_reading_draft_publish_and_reuse(app, d2_stand):
    """Перенос: черновик нового чтения без поста; публикация нового чтения
    оставляет прошлое не-#active (control) нетронутым; повторный черновик того
    же чтения обновляет существующую строку; опубликованное чтение — ошибка."""
    row, question = await _row(PFM3_R1)  # чтение 1, опубликовано, ‼️ #control
    async with app.test_request_context("/"):
        draft = await open_next_reading(
            row,
            question,
            body="<p>Черновик второго</p>",
            status="❗️ #active",
            tags=[],
            title=question["TITLE"],
            reading=2,
            as_draft=True,
            actor=AGENT,
        )
        assert draft.uuid != PFM3_R1  # новая строка чтения
        assert draft.message_id is None and not draft.reused
        assert d2_stand.tg_calls() == []
        new_row = d2_stand.row("QUESTION_DATA", draft.uuid)
        assert (
            new_row["READING"] == 2
            and new_row["CREATED_BY"] == "@goramember"
            and not new_row.get("TELEGRAM_LINK")
        )

        again = await open_next_reading(
            row,
            question,
            body="<p>Черновик второго, правка</p>",
            status="☑️ #next",
            tags=[],
            title=question["TITLE"],
            reading=2,
            as_draft=True,
            actor=AGENT,
        )
        assert again.reused and again.uuid == draft.uuid
        assert (
            d2_stand.row("QUESTION_DATA", draft.uuid)["BODY"]
            == "<p>Черновик второго, правка</p>"
        )
        assert d2_stand.row("QUESTION_DATA", draft.uuid)["STATUS"] == "☑️ #next"
        assert d2_stand.tg_calls() == []  # черновики — без Telegram

        published = await open_next_reading(
            row,
            question,
            body="<p>Второе чтение</p>",
            status="❗️ #active",
            tags=[],
            title=question["TITLE"],
            reading=2,
            as_draft=False,
            actor=AGENT,
        )
        assert (
            published.reused and published.uuid == draft.uuid and published.message_id
        )
        # Прошлое чтение было #control — автостатуса и правки его поста нет.
        assert published.previous is None
        assert d2_stand.row("QUESTION_DATA", PFM3_R1)["STATUS"] == "‼️ #control"
        calls = d2_stand.tg_calls()
        assert [c["method"] for c in calls] == ["sendRichMessage"]
        # В пост уходит содержимое ЭТОЙ операции, а не прошлая версия черновика
        # (регрессия круга 1 ревью: черновик хранил «Черновик второго, правка»
        # и #next).
        texts = _texts(_blocks(calls[0]))
        assert texts[0] == {"type": "bold", "text": "❗️ #active"}
        assert "Второе чтение" in texts and "Черновик второго" not in texts

        with pytest.raises(QuestionOpError) as exists:
            await open_next_reading(
                row,
                question,
                body="<p>x</p>",
                status="❗️ #active",
                tags=[],
                title="t",
                reading=2,
                as_draft=True,
                actor=AGENT,
            )
        assert exists.value.code == "reading_exists"
        with pytest.raises(QuestionOpError) as ranged:
            await open_next_reading(
                row,
                question,
                body="<p>x</p>",
                status="❗️ #active",
                tags=[],
                title="t",
                reading=4,
                as_draft=True,
                actor=AGENT,
            )
        assert ranged.value.code == "reading_range"


@pytest.mark.asyncio
async def test_open_next_reading_immediate_publish_closes_previous(app, d2_stand):
    """Мгновенный перенос (веб, без черновика): сначала новый пост, потом
    прошлое чтение → #next со ссылкой; «Added by» — кто переносил."""
    row, question = await _row(PFM2_R1)
    async with app.test_request_context("/"):
        result = await open_next_reading(
            row,
            question,
            body="<p>Второе чтение сразу</p>",
            status="❗️ #active",
            tags=["#tech"],
            title=question["TITLE"],
            reading=2,
            as_draft=False,
            actor=WEB,
        )
    assert result.message_id and not result.reused
    assert result.previous["UUID"] == PFM2_R1 and result.previous_post_updated
    assert d2_stand.row("QUESTION_DATA", PFM2_R1)["STATUS"] == "☑️ #next"
    new_row = d2_stand.row("QUESTION_DATA", result.uuid)
    assert (
        new_row["TELEGRAM_LINK"] == result.telegram_link and new_row["TAGS"] == "#tech"
    )
    send, edit = d2_stand.tg_calls()
    texts = _texts(_blocks(send))
    assert texts[0] == {
        "type": "bold",
        "text": "❗️ #active #tech",
    }  # теги — в строку статуса
    assert "Added by @itolstov" in texts
    assert {
        "type": "url",
        "url": result.telegram_link,
        "text": "Второе чтение",
    } in _texts(_blocks(edit))


@pytest.mark.asyncio
async def test_save_reading_logs_old_text_and_edits_post(app, d2_stand):
    """Правка того же чтения: старая версия — в лог (только когда тело или тема
    изменились), UPDATED_AT — в строку, опубликованное — правка поста (без
    нового сообщения), черновик — без Telegram."""
    row, question = await _row(PFM2_R1)
    old_body = row["BODY"]
    logs_before = len(d2_stand.rows("D2_QUESTION_LOG"))
    async with app.test_request_context("/"):
        saved = await save_reading(
            row,
            question,
            body="<p>Новый текст</p>",
            status="❗️ #active",
            tags=[],
            title=question["TITLE"],
            actor=AGENT,
        )
        assert saved.changed == ["body"] and saved.telegram_updated is True
        logs = d2_stand.rows("D2_QUESTION_LOG")
        assert len(logs) == logs_before + 1
        last = logs[-1]
        assert (last["UUID"], last["BODY"], last["QUESTION_ID"]) == (
            PFM2_R1,
            old_body,
            2,
        )
        assert (last["EDITED_BY"], last["SOURCE"]) == ("@goramember", "mcp") and last[
            "EDITED_AT"
        ]
        current = d2_stand.row("QUESTION_DATA", PFM2_R1)
        assert current["BODY"] == "<p>Новый текст</p>" and current["UPDATED_AT"]
        calls = d2_stand.tg_calls()
        assert [c["method"] for c in calls] == ["editMessageText"]
        assert int(calls[0]["payload"]["message_id"]) == 102
        assert "Новый текст" in _texts(_blocks(calls[0]))

        # Только статус: тело не менялось — лога нет, пост правится.
        row, question = await _row(PFM2_R1)
        saved = await save_reading(
            row,
            question,
            body=row["BODY"],
            status="✅ #done",
            tags=[],
            title=question["TITLE"],
            actor=AGENT,
        )
        assert saved.changed == ["status"] and saved.telegram_updated is True
        assert len(d2_stand.rows("D2_QUESTION_LOG")) == logs_before + 1
        assert d2_stand.row("QUESTION_DATA", PFM2_R1)["STATUS"] == "✅ #done"
        assert [c["method"] for c in d2_stand.tg_calls()] == [
            "editMessageText",
            "editMessageText",
        ]

        # Тема: старая тема — в лог, новая — в вопрос; пост правится как при
        # любом сохранении опубликованного (веб так же).
        row, question = await _row(PFM2_R1)
        old_title = question["TITLE"]
        saved = await save_reading(
            row,
            question,
            body=row["BODY"],
            status=row["STATUS"],
            tags=[],
            title="Купить сервер срочно",
            actor=WEB,
        )
        # Тема в пост не входит — Telegram не зови (иначе «message is not
        # modified» и ложный флеш «не прошла»).
        assert saved.changed == ["title"] and saved.telegram_updated is True
        last = d2_stand.rows("D2_QUESTION_LOG")[-1]
        assert (last["TITLE"], last["BODY"], last["SOURCE"]) == (
            old_title,
            row["BODY"],
            "web",
        )
        assert _question(d2_stand, 2)["TITLE"] == "Купить сервер срочно"
        assert [c["method"] for c in d2_stand.tg_calls()] == ["editMessageText"] * 2

        # Черновик: лог есть, Telegram не звали.
        draft_row, draft_question = await _row(GORA_DRAFT)
        saved = await save_reading(
            draft_row,
            draft_question,
            body="<p>Черновик правлен</p>",
            status="✅ #done",
            tags=[],
            title=draft_question["TITLE"],
            actor=AGENT,
        )
        assert saved.telegram_updated is None
        assert (
            d2_stand.row("QUESTION_DATA", GORA_DRAFT)["BODY"]
            == "<p>Черновик правлен</p>"
        )
        assert [c["method"] for c in d2_stand.tg_calls()] == ["editMessageText"] * 2
