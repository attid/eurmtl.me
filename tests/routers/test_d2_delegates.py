"""Страница «Доверенные» (/d2/delegates) — кому доверяю править мои вопросы
(решение владельца 2026-12-30): подписанты текущей орги галочками, сохранение
— строки Grist-таблицы D2_DELEGATES. Без моков: Grist-двойник и
Telegram-двойник стенда, подписантства — настоящий путь тест-режима.

Идентичности сида: itolstov (1837984392) — секретарь GORA/PFM/USDMM, подписант
PFM, автор строк сида; goramember (24680) — подписант GORA, не секретарь;
attid (1863399780) — подписант счёта без орг.
"""

import pytest

pytestmark = pytest.mark.core

SECRETARY = {"id": 1837984392, "username": "itolstov"}
GORA_SIGNER = {"id": 24680, "username": "goramember"}
GORA_DRAFT = (
    "aaaabbbbccccddddeeeeffff00003333"  # GORA вопрос 1, черновик, автор itolstov
)


async def _login(client, userdata, org):
    async with client.session_transaction() as session:
        session["userdata"] = userdata
        session["user_id"] = userdata["id"]
        session["d2_org"] = org


def _pairs(stand):
    return sorted(
        (r["ORG"], r["OWNER"], r["DELEGATE"], r["ACTIVE"])
        for r in stand.rows("D2_DELEGATES")
    )


async def _checkbox(client):
    page = await client.get("/d2/delegates")
    html = await page.get_data(as_text=True)
    checked = 'name="delegate" value="24680" checked' in html
    listed = 'name="delegate" value="24680"' in html
    return page, html, listed, checked


@pytest.mark.asyncio
async def test_page_lists_org_signers_and_grants(client, d2_stand):
    """Воркспейс GORA: страница перечисляет подписантов орги кроме себя
    (у GORA это goramember), галочка снята; «Сохранить» пишет пару
    (GORA, @itolstov, 24680) — и доверенный сразу правит вопрос автора."""
    await _login(client, SECRETARY, "GORA")
    page, html, listed, checked = await _checkbox(client)
    assert page.status_code == 200 and listed and not checked
    assert 'value="1837984392"' not in html  # себя не предлагаем
    assert "Доверенные" in html  # кнопка шапки
    assert "/d2/delegates" in (
        await (await client.get("/d2/fragment/edit?status=active")).get_data(
            as_text=True
        )
    )

    response = await client.post(
        "/d2/delegates", form={"org": "GORA", "delegate": "24680"}
    )
    assert response.status_code == 302
    assert _pairs(d2_stand) == [("GORA", "@itolstov", 24680, True)]
    page, html, listed, checked = await _checkbox(client)
    assert page.status_code == 200 and checked

    await _login(client, GORA_SIGNER, "GORA")
    response = await client.post(
        f"/d2/{GORA_DRAFT}",
        form={
            "short_subject": "Тема",
            "inquiry": "<p>Правка доверенного</p>",
            "status": "❗️ #active",
            "reading": "1",
            "tags": "",
        },
    )
    assert response.status_code == 302
    assert (
        d2_stand.row("QUESTION_DATA", GORA_DRAFT)["BODY"] == "<p>Правка доверенного</p>"
    )


@pytest.mark.asyncio
async def test_revoke_and_regrant_keep_single_row(client, d2_stand):
    """Снятие галочки — ACTIVE=False в той же строке, доступ закрыт; повторное
    доверие поднимает её, дублей нет. Список тех, кто уже не подписант орги,
    при сохранении отзывается."""
    await _login(client, SECRETARY, "GORA")
    await client.post("/d2/delegates", form={"org": "GORA", "delegate": "24680"})
    response = await client.post("/d2/delegates", form={"org": "GORA"})
    assert response.status_code == 302
    assert _pairs(d2_stand) == [("GORA", "@itolstov", 24680, False)]
    _, _, listed, checked = await _checkbox(client)
    assert listed and not checked

    await _login(client, GORA_SIGNER, "GORA")
    response = await client.post(
        f"/d2/{GORA_DRAFT}",
        form={
            "short_subject": "Тема",
            "inquiry": "<p>x</p>",
            "status": "❗️ #active",
            "reading": "1",
            "tags": "",
        },
    )
    assert response.status_code == 404  # доверие отозвано

    await _login(client, SECRETARY, "GORA")
    response = await client.post(
        "/d2/delegates", form={"org": "GORA", "delegate": "24680"}
    )
    assert response.status_code == 302
    assert _pairs(d2_stand) == [("GORA", "@itolstov", 24680, True)]


@pytest.mark.asyncio
async def test_only_org_signers_are_stored(client, d2_stand):
    """Ручной POST с чужим telegram_id ничего не пишет (доверить можно только
    подписанту текущей орги); пары другой орги страница не трогает."""
    await _login(client, SECRETARY, "GORA")
    response = await client.post(
        "/d2/delegates",
        data="org=GORA&delegate=24680&delegate=999999",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert response.status_code == 302
    assert _pairs(d2_stand) == [("GORA", "@itolstov", 24680, True)]

    # USDMM: у орги нет подписантов с профилем — пустой список, сохранение
    # ничего не меняет, пара GORA не отзывается.
    async with client.session_transaction() as session:
        session["d2_org"] = "USDMM"
    page = await client.get("/d2/delegates")
    html = await page.get_data(as_text=True)
    assert page.status_code == 200 and "нет подписантов" in html
    response = await client.post("/d2/delegates", form={"org": "USDMM"})
    assert response.status_code == 302
    assert _pairs(d2_stand) == [("GORA", "@itolstov", 24680, True)]


@pytest.mark.asyncio
async def test_page_requires_visible_workspace(client, d2_stand):
    """Без выбранного воркспейса и с чужой оргой в сессии — редирект на /d2,
    таблица не читается и не пишется."""
    response = await client.get("/d2/delegates")
    assert response.status_code == 302 and response.headers["Location"].endswith("/d2")
    await _login(client, {"id": 1863399780, "username": "attid"}, "GORA")
    response = await client.post(
        "/d2/delegates", form={"org": "GORA", "delegate": "24680"}
    )
    assert response.status_code == 302 and response.headers["Location"].endswith("/d2")
    assert d2_stand.rows("D2_DELEGATES") == []


@pytest.mark.asyncio
async def test_stale_workspace_cannot_revoke(client, d2_stand):
    await _login(client, SECRETARY, "GORA")
    await client.post("/d2/delegates", form={"org": "GORA", "delegate": "24680"})
    for form in ({"org": "USDMM"}, {}):
        response = await client.post("/d2/delegates", form=form, follow_redirects=True)
        html = await response.get_data(as_text=True)
        assert "Права не сохранены" in html
        assert 'name="org" value="GORA"' in html
        assert _pairs(d2_stand) == [("GORA", "@itolstov", 24680, True)]
