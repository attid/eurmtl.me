"""История изменений вопроса — /d2/<uuid>/history (решение владельца
2026-12-30): все чтения вопроса группами, версии от новой к старой, текущая —
из строки, прежние — из D2_QUESTION_LOG (запись = текст до правки). Доступ —
право правки чтения, с которого открыли. Без моков: Grist-двойник и
Telegram-двойник стенда, подписантства — настоящий путь тест-режима, токен MCP
— настоящий (SQLite через db_pool).

Идентичности сида: itolstov (1837984392) — секретарь GORA, автор строк сида;
goramember (24680) — подписант GORA без секретарства; attid (1863399780) —
подписант счёта без орг.
"""

import pytest

from other.grist_tools import MTLGrist, grist_manager
from routers.decision import _d2_history_groups, _d2_invalidate_cache
from routers.token import create_token

pytestmark = pytest.mark.core

SECRETARY_ID = 1837984392
SECRETARY = {"id": SECRETARY_ID, "username": "itolstov"}
GORA_SIGNER = {"id": 24680, "username": "goramember"}
GORA_DRAFT = (
    "aaaabbbbccccddddeeeeffff00003333"  # GORA вопрос 1, черновик, автор itolstov
)
ORIGINAL = "Купить сервер для GORA-ноды."  # BODY этого чтения в сиде


async def _login(client, userdata, org="GORA"):
    async with client.session_transaction() as session:
        session["userdata"] = userdata
        session["user_id"] = userdata["id"]
        session["d2_org"] = org


async def _logout(client):
    async with client.session_transaction() as session:
        session.clear()


async def _save(client, uuid, body, reading="1", title="Тема", **extra):
    response = await client.post(
        f"/d2/{uuid}",
        form={
            "short_subject": title,
            "inquiry": body,
            "status": "❗️ #active",
            "reading": reading,
            "tags": "",
            **extra,
        },
    )
    assert response.status_code == 302
    return response


async def _delegate(org, owner, tg_id):
    await grist_manager.post_data(
        MTLGrist.D2_DELEGATES,
        {"records": [{"fields": {"ORG": org, "OWNER": owner, "DELEGATE": tg_id}}]},
    )
    _d2_invalidate_cache()


async def _html(client, url):
    response = await client.get(url)
    return response.status_code, await response.get_data(as_text=True)


def _positions(html, *needles):
    """Индексы вхождений в порядке их перечисления (для проверки порядка)."""
    return [html.index(needle) for needle in needles]


@pytest.mark.asyncio
async def test_history_lists_versions_newest_first(client, d2_stand):
    """Две правки текста — три версии от новой к старой: текущая из строки
    (кто менял последним), затем две записи лога с текстом ДО правки. Пункт
    меню есть на странице вопроса у того, кто может править."""
    await _login(client, SECRETARY)
    await _save(client, GORA_DRAFT, "<p>Вторая версия</p>")
    await _save(client, GORA_DRAFT, "<p>Третья версия</p>")

    status, html = await _html(client, f"/d2/{GORA_DRAFT}/history")
    assert status == 200
    positions = _positions(
        html, "Третья версия", "Вторая версия", "Купить сервер для GORA-ноды."
    )
    assert positions == sorted(positions)
    assert html.count("Текущая версия") == 1 and html.count("Что изменилось") == 2
    assert "<del>Вторая</del><ins>Третья</ins>" in html
    assert "Последняя правка @itolstov" in html
    assert "версий: 3" in html and "@itolstov" in html
    assert html.count(">веб</span>") == 3  # обе правки — из веба
    assert "История изменений" in html and "Чтение 1" in html

    _, page = await _html(client, f"/d2/{GORA_DRAFT}")
    assert f"/d2/{GORA_DRAFT}/history" in page


@pytest.mark.asyncio
async def test_history_groups_all_readings_and_marks_agent(client, d2_stand, db_pool):
    """Правка через агента — карточка с пометкой «агент»; новое чтение вопроса
    — вторая группа с исходным текстом; чтение, с которого открыли, — первым."""
    async with db_pool() as session:
        token = await create_token(session, SECRETARY_ID, "itolstov", "d2")
    await _login(client, SECRETARY)
    response = await client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "d2_update_draft",
                "arguments": {"uuid": GORA_DRAFT, "body": "<p>Правка агента</p>"},
            },
        },
        headers={"Authorization": f"Bearer {token}"},
    )
    assert not (await response.get_json())["result"].get("isError")
    # Тема та же (из сида) — запись только по телу, без смены темы.
    second = (
        await _save(
            client,
            GORA_DRAFT,
            "<p>Второе чтение</p>",
            "2",
            title="Купить сервер для ноды",
            as_draft="on",
        )
    ).headers["Location"]
    second_uuid = second.rsplit("/", 1)[-1]
    assert second_uuid != GORA_DRAFT

    status, html = await _html(client, f"/d2/{GORA_DRAFT}/history")
    assert status == 200
    # Заголовки групп (флеш прошлого сохранения тоже содержит «Чтение 2»).
    assert _positions(html, "Чтение 1</strong>", "Чтение 2</strong>") == sorted(
        _positions(html, "Чтение 1</strong>", "Чтение 2</strong>")
    )
    assert ">агент</span>" in html  # последнюю правку первого чтения сделал агент
    assert _positions(html, "Правка агента", "Купить сервер для GORA-ноды.") == sorted(
        _positions(html, "Правка агента", "Купить сервер для GORA-ноды.")
    )
    assert "Исходный текст (правок не было)" in html and "<p>Второе чтение</p>" in html
    assert "версий: 3" in html  # две у первого чтения, одна у второго

    # Открыли с нового чтения — его группа первой.
    _, html = await _html(client, f"/d2/{second_uuid}/history")
    assert _positions(html, "Чтение 2</strong>", "Чтение 1</strong>") == sorted(
        _positions(html, "Чтение 2</strong>", "Чтение 1</strong>")
    )


def test_history_groups_pure_assembly():
    """Сборка групп: только записи своего вопроса; порядок по id записи, не
    по времени; тема — если отличалась; чтение без правок — исходный текст."""
    question = {"id": 7, "TITLE": "Новая тема"}
    question_data = [
        {
            "QUESTION_ID": 7,
            "READING": 2,
            "UUID": "b" * 32,
            "BODY": "<p>r2</p>",
            "CREATED_BY": "@author",
            "CREATED_AT": "2026-10-09 09:00:00",
            "TELEGRAM_LINK": "",
        },
        {
            "QUESTION_ID": 7,
            "READING": 1,
            "UUID": "a" * 32,
            "BODY": "<p>v3</p>",
            "CREATED_BY": "@author",
            "CREATED_AT": "2026-10-08 15:00:00",
            "TELEGRAM_LINK": "https://t.me/c/1767165598/50",
        },
        {"QUESTION_ID": 8, "READING": 1, "UUID": "c" * 32, "BODY": "<p>чужой</p>"},
    ]
    logs = [
        {
            "id": 1,
            "QUESTION_ID": 7,
            "UUID": "a" * 32,
            "BODY": "<p>v1</p>",
            "TITLE": "Старая тема",
            "EDITED_BY": "@author",
            "EDITED_AT": "2026-11-01T10:00:00+00:00",
            "SOURCE": "web",
        },
        {"id": 3, "QUESTION_ID": 8, "UUID": "c" * 32, "BODY": "<p>чужой лог</p>"},
        {
            "id": 2,
            "QUESTION_ID": 7,
            "UUID": "a" * 32,
            "BODY": "<p>v2</p>",
            "TITLE": "Новая тема",
            "EDITED_BY": "@agent",
            "EDITED_AT": "2026-11-02T10:00:00+00:00",
            "SOURCE": "mcp",
        },
    ]
    groups = _d2_history_groups(question, question_data, logs, "b" * 32)
    assert [
        (g["reading"], g["uuid"][0], g["is_current"], g["is_draft"]) for g in groups
    ] == [
        (2, "b", True, True),
        (1, "a", False, False),
    ]
    first, second = groups
    assert second["versions"][1]["kind"] == "Изменён текст"
    assert second["versions"][2]["kind"] == "Изменены тема и текст"
    logs.append(dict(logs[-1], id=4, UUID="b" * 32, BODY="<p>r2</p>"))
    question["TITLE"] = "Третья тема"
    revised = _d2_history_groups(question, question_data, logs, "b" * 32)
    assert revised[0]["versions"][1]["kind"] == "Изменена тема"
    assert revised[1]["versions"][1]["kind"] == "Изменён текст"
    assert [
        (v["label"], v["body"], v["by"], v["source"]) for v in first["versions"]
    ] == [
        ("Исходный текст (правок не было)", "<p>r2</p>", "@author", ""),
    ]
    assert [
        (v["label"], v["body"], v["by"], v["source"], v.get("title_changed"))
        for v in second["versions"]
    ] == [
        ("Текущая версия", "<p>v3</p>", "@agent", "mcp", None),
        ("Версия до правки", "<p>v2</p>", "@agent", "mcp", False),
        ("Версия до правки", "<p>v1</p>", "@author", "web", True),
    ]


@pytest.mark.asyncio
async def test_history_access_follows_edit_rights(client, d2_stand):
    """История — по праву правки: секретарь и доверенное лицо автора читают;
    подписант без доверия, аноним и чужая орга получают 404 «как
    несуществующее», пункта меню у них нет; несуществующий uuid — 404."""
    await _login(client, GORA_SIGNER)
    status, _ = await _html(client, f"/d2/{GORA_DRAFT}/history")
    assert status == 404
    _, page = await _html(client, f"/d2/{GORA_DRAFT}")
    assert "/history" not in page

    await _logout(client)
    assert (await _html(client, f"/d2/{GORA_DRAFT}/history"))[0] == 404
    await _login(client, {"id": 1863399780, "username": "attid"})
    assert (await _html(client, f"/d2/{GORA_DRAFT}/history"))[0] == 404

    await _delegate("GORA", "@itolstov", GORA_SIGNER["id"])
    await _login(client, GORA_SIGNER)
    status, html = await _html(client, f"/d2/{GORA_DRAFT}/history")
    assert status == 200 and "Исходный текст (правок не было)" in html
    assert ORIGINAL in html and "версий: 1" in html

    assert (await _html(client, "/d2/" + "f" * 32 + "/history"))[0] == 404
