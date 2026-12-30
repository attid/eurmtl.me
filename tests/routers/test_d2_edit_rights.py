"""Право правки в вебе — «свои, секретарь или доверенное лицо автора»
(решения владельца 2026-12-01 и 2026-12-30): предикаты
services.d2_readings.can_edit_row / can_publish_web для POST /d2/<uuid>,
/d2/preview и /d2/<uuid>/publish. Без моков: Grist-двойник и
Telegram-двойник стенда, подписантства — настоящий путь тест-режима (индекс
Users двойника), доверие — таблица D2_DELEGATES двойника.

Идентичности сида: itolstov (1837984392) — секретарь PFM/GORA/USDMM/MTLA,
автор всех строк сида; goramember (24680) — подписант GORA, не секретарь.
"""

import json

import pytest

from other.grist_tools import MTLGrist, grist_manager
from routers.decision import _d2_invalidate_cache

pytestmark = pytest.mark.core

SECRETARY = {"id": 1837984392, "username": "itolstov"}
GORA_SIGNER = {"id": 24680, "username": "goramember"}
GORA_DRAFT = (
    "aaaabbbbccccddddeeeeffff00003333"  # GORA вопрос 1, черновик, автор itolstov
)
GORA_PUBLISHED = "aaaabbbbccccddddeeeeffff00007777"  # GORA вопрос 2, пост message 50
PFM_QUESTION_UUID = "aaaabbbbccccddddeeeeffff00001111"
OWN_DRAFT = "d" * 32
FOREIGN_DRAFT = "e" * 32


async def _login(client, userdata):
    async with client.session_transaction() as session:
        session["userdata"] = userdata
        session["user_id"] = userdata["id"]
        session["d2_org"] = "GORA"


async def _delegate(org, owner, tg_id, active=True):
    """Пара доверия — напрямую в двойник (в том же виде, что пишет /d2/delegates)."""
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


async def _add_gora_reading(uuid, created_by):
    await grist_manager.post_data(
        MTLGrist.QUESTION_DATA,
        {
            "records": [
                {
                    "fields": {
                        "QUESTION_ID": 4,  # GORA вопрос 1 (сид)
                        "READING": 2,
                        "UUID": uuid,
                        "BODY": "<p>Исходный текст</p>",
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


def _snapshot(stand):
    return {
        "data": stand.rows("QUESTION_DATA"),
        "questions": stand.rows("QUESTIONS"),
        "log": stand.rows("D2_QUESTION_LOG"),
    }


async def _save(client, uuid, body, reading="2", **extra):
    return await client.post(
        f"/d2/{uuid}",
        form={
            "short_subject": "Тема",
            "inquiry": body,
            "status": "❗️ #active",
            "reading": reading,
            "tags": "",
            **extra,
        },
    )


@pytest.mark.asyncio
async def test_plain_signer_reads_foreign_but_cannot_save(client, d2_stand):
    """Подписант GORA без секретарства: чужой вопрос открывается на чтение
    (поля disabled), POST и предпросмотр — 404, ничего не изменилось."""
    await _login(client, GORA_SIGNER)
    await _add_gora_reading(FOREIGN_DRAFT, "@someoneelse")
    before = _snapshot(d2_stand)

    page = await client.get(f"/d2/{FOREIGN_DRAFT}")
    assert page.status_code == 200
    html = await page.get_data(as_text=True)
    assert "Исходный текст" in html
    assert "disabled" in html.split('name="short_subject"')[1][:200]

    assert (await _save(client, FOREIGN_DRAFT, "<p>порча</p>")).status_code == 404
    preview = await client.post(
        "/d2/preview",
        form={
            "uuid": FOREIGN_DRAFT,
            "inquiry": "<p>порча</p>",
            "status": "❗️ #active",
            "reading": "2",
        },
    )
    assert preview.status_code == 404
    assert _snapshot(d2_stand) == before
    assert d2_stand.tg_calls() == []


@pytest.mark.asyncio
async def test_author_saves_own_draft(client, d2_stand):
    """Автор строки — правит своё: поля активны, сохранение пишет строку,
    UPDATED_AT и лог старой версии (SOURCE web)."""
    await _login(client, GORA_SIGNER)
    await _add_gora_reading(OWN_DRAFT, "@GoraMember")  # регистр и '@' неважны
    logs_before = len(d2_stand.rows("D2_QUESTION_LOG"))

    page = await client.get(f"/d2/{OWN_DRAFT}")
    html = await page.get_data(as_text=True)
    assert "disabled" not in html.split('name="short_subject"')[1][:200]
    preview = await client.post(
        "/d2/preview",
        form={
            "uuid": OWN_DRAFT,
            "inquiry": "<p>Своя правка</p>",
            "status": "❗️ #active",
            "reading": "2",
        },
    )
    assert preview.status_code == 200 and "Своя правка" in await preview.get_data(
        as_text=True
    )

    response = await _save(client, OWN_DRAFT, "<p>Своя правка</p>")
    assert response.status_code == 302
    row = d2_stand.row("QUESTION_DATA", OWN_DRAFT)
    assert row["BODY"] == "<p>Своя правка</p>" and row["UPDATED_AT"]
    assert not row.get("TELEGRAM_LINK")  # черновик остался черновиком
    logs = d2_stand.rows("D2_QUESTION_LOG")
    assert len(logs) == logs_before + 1
    assert (
        logs[-1]["UUID"],
        logs[-1]["BODY"],
        logs[-1]["EDITED_BY"],
        logs[-1]["SOURCE"],
    ) == (
        OWN_DRAFT,
        "<p>Исходный текст</p>",
        "@goramember",
        "web",
    )
    assert d2_stand.tg_calls() == []


@pytest.mark.asyncio
async def test_secretary_saves_foreign_draft(client, d2_stand):
    """Секретарь орги правит чужое: строка, UPDATED_AT и лог с его подписью."""
    await _login(client, SECRETARY)
    await _add_gora_reading(FOREIGN_DRAFT, "@someoneelse")
    logs_before = len(d2_stand.rows("D2_QUESTION_LOG"))

    response = await _save(client, FOREIGN_DRAFT, "<p>Правка секретаря</p>")
    assert response.status_code == 302
    row = d2_stand.row("QUESTION_DATA", FOREIGN_DRAFT)
    assert (
        row["BODY"] == "<p>Правка секретаря</p>" and row["CREATED_BY"] == "@someoneelse"
    )
    logs = d2_stand.rows("D2_QUESTION_LOG")
    assert len(logs) == logs_before + 1
    assert (logs[-1]["EDITED_BY"], logs[-1]["BODY"]) == (
        "@itolstov",
        "<p>Исходный текст</p>",
    )


@pytest.mark.asyncio
async def test_anon_and_foreign_org_get_404_on_save_and_preview(client, d2_stand):
    """Аноним и подписант чужой орги: POST /d2/<uuid> и /d2/preview — 404,
    ничего не изменилось (как и раньше — существование не палится)."""
    await _add_gora_reading(FOREIGN_DRAFT, "@someoneelse")
    before = _snapshot(d2_stand)
    async with client.session_transaction() as session:
        session.clear()
    assert (await _save(client, FOREIGN_DRAFT, "<p>x</p>")).status_code == 404
    preview = await client.post(
        "/d2/preview",
        form={
            "uuid": FOREIGN_DRAFT,
            "inquiry": "<p>x</p>",
            "status": "❗️ #active",
            "reading": "2",
        },
    )
    assert preview.status_code == 404

    # Подписант счета без орг (attid, сид): GORA — чужая орга.
    async with client.session_transaction() as session:
        session["userdata"] = {"id": 1863399780, "username": "attid"}
        session["user_id"] = 1863399780
        session["d2_org"] = "PFM"
    assert (await _save(client, FOREIGN_DRAFT, "<p>x</p>")).status_code == 404
    assert _snapshot(d2_stand) == before
    assert d2_stand.tg_calls() == []


@pytest.mark.asyncio
async def test_delegate_has_author_rights(client, d2_stand):
    """Доверенное лицо автора (решение владельца 2026-12-30) в своей орге имеет
    права автора: правит его черновик и опубликованное чтение (пост в
    Telegram редактируется), предпросматривает, публикует черновик
    переключателем и меню «Опубликовать повторно», открывает новое чтение —
    на авторе. CREATED_BY остаётся автором, в логе — подпись доверенного.
    Републикация опубликованного — по-прежнему только секретарь."""
    await _delegate("GORA", "@itolstov", GORA_SIGNER["id"])
    await _login(client, GORA_SIGNER)

    page = await client.get(f"/d2/{GORA_DRAFT}")
    html = await page.get_data(as_text=True)
    assert "disabled" not in html.split('name="short_subject"')[1][:200]
    preview = await client.post(
        "/d2/preview",
        form={
            "uuid": GORA_DRAFT,
            "inquiry": "<p>Правка доверенного</p>",
            "status": "❗️ #active",
            "reading": "1",
        },
    )
    assert (
        preview.status_code == 200
        and "Правка доверенного" in await preview.get_data(as_text=True)
    )

    # Опубликованное чтение автора: строка, UPDATED_AT, правка поста (message 50).
    logs_before = len(d2_stand.rows("D2_QUESTION_LOG"))
    response = await _save(client, GORA_PUBLISHED, "<p>Правка доверенного</p>", "1")
    assert response.status_code == 302
    row = d2_stand.row("QUESTION_DATA", GORA_PUBLISHED)
    assert row["BODY"] == "<p>Правка доверенного</p>" and row["UPDATED_AT"]
    assert row["CREATED_BY"] == "itolstov"  # автор не меняется
    log = d2_stand.rows("D2_QUESTION_LOG")[-1]
    assert len(d2_stand.rows("D2_QUESTION_LOG")) == logs_before + 1
    assert (log["UUID"], log["EDITED_BY"], log["SOURCE"]) == (
        GORA_PUBLISHED,
        "@goramember",
        "web",
    )
    edit = d2_stand.tg_calls()[-1]
    assert edit["method"] == "editMessageText"
    assert int(edit["payload"]["message_id"]) == 50

    # Черновик автора — переключатель «Публикация в Telegram»: новый пост в
    # канал GORA, подвал — «Added by @author».
    response = await _save(
        client, GORA_DRAFT, "<p>Текст от доверенного</p>", "1", publish="on"
    )
    assert response.status_code == 302
    row = d2_stand.row("QUESTION_DATA", GORA_DRAFT)
    assert row["TELEGRAM_LINK"] and row["CREATED_BY"] == "itolstov"
    send = d2_stand.tg_calls()[-1]
    assert send["method"] == "sendRichMessage"
    assert send["payload"]["chat_id"] == "-1001767165598"
    texts = [
        b.get("text") for b in json.loads(send["payload"]["rich_message"])["blocks"]
    ]
    # Подвал — автор строки, а не доверенный (в сиде CREATED_BY без '@').
    assert any(isinstance(t, str) and t.startswith("Added by itolstov") for t in texts)

    # Републикация опубликованного (меню «…») доверенному недоступна — как и
    # автору: только секретарь.
    calls_before = len(d2_stand.tg_calls())
    response = await client.post(f"/d2/{GORA_PUBLISHED}/publish")
    assert response.status_code == 302 and len(d2_stand.tg_calls()) == calls_before

    # Новое чтение вопроса автора — черновиком; строка остаётся на авторе,
    # прошлый статус не меняется (без публикации).
    response = await _save(
        client, GORA_PUBLISHED, "<p>Второе чтение</p>", "2", as_draft="on"
    )
    assert response.status_code == 302
    new_uuid = response.headers["Location"].rsplit("/", 1)[-1]
    new_row = d2_stand.row("QUESTION_DATA", new_uuid)
    assert (
        new_uuid != GORA_PUBLISHED
        and new_row["READING"] == 2
        and new_row["CREATED_BY"] == "itolstov"
        and not new_row.get("TELEGRAM_LINK")
    )
    assert d2_stand.row("QUESTION_DATA", GORA_PUBLISHED)["STATUS"] == "❗️ #active"
    assert len(d2_stand.tg_calls()) == calls_before


@pytest.mark.asyncio
async def test_delegate_scope_org_author_and_active_pair(client, d2_stand):
    """Границы доверия: пара в чужой орге (подписант только GORA) — 404 по
    гейту орги; чтение другого автора — 404; отозванная пара (ACTIVE=False) —
    404; предпросмотр — тем же правилам. Ничего не меняется, Telegram не звали."""
    await _delegate("PFM", "@itolstov", GORA_SIGNER["id"])
    await _delegate("GORA", "@thirdparty", GORA_SIGNER["id"])
    await _delegate("GORA", "@itolstov", GORA_SIGNER["id"], active=False)
    await _add_gora_reading(FOREIGN_DRAFT, "@someoneelse")
    await _login(client, GORA_SIGNER)
    before = _snapshot(d2_stand)

    assert (await _save(client, PFM_QUESTION_UUID, "<p>x</p>", "1")).status_code == 404
    assert (
        await _save(client, GORA_DRAFT, "<p>x</p>", "1")
    ).status_code == 404  # отзыв
    assert (await _save(client, FOREIGN_DRAFT, "<p>x</p>")).status_code == 404
    preview = await client.post(
        "/d2/preview",
        form={
            "uuid": GORA_DRAFT,
            "inquiry": "<p>x</p>",
            "status": "❗️ #active",
            "reading": "1",
        },
    )
    assert preview.status_code == 404
    assert _snapshot(d2_stand) == before
    assert d2_stand.tg_calls() == []
