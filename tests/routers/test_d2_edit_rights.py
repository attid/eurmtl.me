"""Право правки в вебе — «свои или секретарь» (решение владельца
2026-12-01): предикат services.d2_readings.can_edit_row для POST
/d2/<uuid> и /d2/preview. Без моков: Grist-двойник и Telegram-двойник
стенда, подписантства — настоящий путь тест-режима (индекс Users двойника).

Идентичности сида: itolstov (1837984392) — секретарь PFM/GORA/USDMM/MTLA;
goramember (24680) — подписант GORA, не секретарь.
"""

import pytest

from other.grist_tools import MTLGrist, grist_manager
from routers.decision import _d2_invalidate_cache

pytestmark = pytest.mark.core

SECRETARY = {"id": 1837984392, "username": "itolstov"}
GORA_SIGNER = {"id": 24680, "username": "goramember"}
GORA_DRAFT = (
    "aaaabbbbccccddddeeeeffff00003333"  # GORA вопрос 1, черновик, автор itolstov
)
OWN_DRAFT = "d" * 32
FOREIGN_DRAFT = "e" * 32


async def _login(client, userdata):
    async with client.session_transaction() as session:
        session["userdata"] = userdata
        session["user_id"] = userdata["id"]
        session["d2_org"] = "GORA"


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


async def _save(client, uuid, body):
    return await client.post(
        f"/d2/{uuid}",
        form={
            "short_subject": "Тема",
            "inquiry": body,
            "status": "❗️ #active",
            "reading": "2",
            "tags": "",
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
