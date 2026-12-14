"""Кнопка «Опубликовать» (POST /d2/<uuid>/publish) — на стенде без моков:
Grist-двойник и Telegram-двойник по HTTP, права — реальный путь тест-режима.

Идентичности сида: itolstov (1837984392) — секретарь PFM и GORA; goramember
(24680) — подписант GORA без секретарства.
"""

import pytest

from other.grist_tools import MTLGrist, grist_manager
from routers.decision import _d2_invalidate_cache

pytestmark = pytest.mark.core

SECRETARY = {"id": 1837984392, "username": "itolstov"}
GORA_SIGNER = {"id": 24680, "username": "goramember"}
PFM2_R1 = "aaaabbbbccccddddeeeeffff00005555"  # PFM вопрос 2, чтение 1, #active, .../102
PFM2_R1_LINK = "https://t.me/c/1863399780/102"
R2_DRAFT = "d" * 32
FOREIGN_DRAFT = "e" * 32


async def _login(client, userdata, org):
    async with client.session_transaction() as session:
        session["userdata"] = userdata
        session["user_id"] = userdata["id"]
        session["d2_org"] = org


async def _add_reading(
    question_id, uuid, *, reading, created_by, org_number_title="Тема"
):
    await grist_manager.post_data(
        MTLGrist.QUESTION_DATA,
        {
            "records": [
                {
                    "fields": {
                        "QUESTION_ID": question_id,
                        "READING": reading,
                        "UUID": uuid,
                        "BODY": f"<p>Чтение {reading}</p>",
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


async def _flashes(client):
    async with client.session_transaction() as session:
        return [str(m) for _, m in session.get("_flashes", [])]


def _row(stand, uuid):
    return next(r for r in stand.rows("QUESTION_DATA") if r.get("UUID") == uuid)


def _snapshot(stand):
    return {t: stand.rows(t) for t in ("QUESTIONS", "QUESTION_DATA", "D2_QUESTION_LOG")}


@pytest.mark.asyncio
async def test_publish_button_on_next_reading_closes_previous(client, d2_stand):
    """Черновик следующего чтения публикуется кнопкой: новый пост, прошлое
    чтение ❗️ #active → ☑️ #next в Grist и в его посте со ссылкой на новое
    (решение владельца 2026-12-01), UPDATED_AT — момент публикации."""
    await _login(client, SECRETARY, "PFM")
    await _add_reading(2, R2_DRAFT, reading=2, created_by="@itolstov")
    response = await client.post(f"/d2/{R2_DRAFT}/publish")
    assert response.status_code == 302
    row = _row(d2_stand, R2_DRAFT)
    assert row["TELEGRAM_LINK"] and row["UPDATED_AT"]
    assert _row(d2_stand, PFM2_R1)["STATUS"] == "☑️ #next"
    assert next(q for q in d2_stand.rows("QUESTIONS") if q["id"] == 2)["READING"] == 2
    send, edit = d2_stand.tg_calls()
    assert (send["method"], edit["method"]) == ("sendRichMessage", "editMessageText")
    assert send["payload"]["chat_id"] == "-1001652080456"  # канал второго чтения PFM
    assert int(edit["payload"]["message_id"]) == 102
    assert any("Вопрос опубликован в Telegram." in t for t in await _flashes(client))


@pytest.mark.asyncio
async def test_publish_button_republish_edits_post_in_place(client, d2_stand):
    """Секретарь публикует уже опубликованное: пост правится на месте, новое
    сообщение не отправляется, ссылка не меняется."""
    await _login(client, SECRETARY, "PFM")
    response = await client.post(f"/d2/{PFM2_R1}/publish")
    assert response.status_code == 302
    row = _row(d2_stand, PFM2_R1)
    assert row["TELEGRAM_LINK"] == PFM2_R1_LINK and row["UPDATED_AT"]
    assert row["STATUS"] == "❗️ #active"  # само себя не закрывает
    calls = d2_stand.tg_calls()
    assert [c["method"] for c in calls] == ["editMessageText"]
    assert int(calls[0]["payload"]["message_id"]) == 102
    assert any("Пост в Telegram обновлён." in t for t in await _flashes(client))


@pytest.mark.asyncio
async def test_publish_button_refuses_non_author_non_secretary(client, d2_stand):
    """Подписант GORA без секретарства публикует чужой черновик: отказ с
    флешем, ничего не изменилось, Telegram не звали."""
    await _add_reading(4, FOREIGN_DRAFT, reading=3, created_by="@someoneelse")
    await _login(client, GORA_SIGNER, "GORA")
    before = _snapshot(d2_stand)
    response = await client.post(f"/d2/{FOREIGN_DRAFT}/publish")
    assert response.status_code == 302
    assert any(
        "Публиковать могут только секретари" in t for t in await _flashes(client)
    )
    assert _snapshot(d2_stand) == before
    assert d2_stand.tg_calls() == []
    # Кнопки «Опубликовать» на чужом черновике у него нет.
    page = await (await client.get(f"/d2/{FOREIGN_DRAFT}")).get_data(as_text=True)
    assert f"/d2/{FOREIGN_DRAFT}/publish" not in page
