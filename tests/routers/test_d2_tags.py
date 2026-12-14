"""Хештеги поста (колонка D2_QUESTION_DATA.TAGS): разбор строки формы,
подсказки по воркспейсу, запись TAGS черновиками.

Без моков: Grist — настоящий двойник стенда по HTTP, гейт правок — реальный
путь тест-режима. Telegram не звётся: черновики (/d2/add с as_draft и правка
черновик-строки) канал не трогают.
"""

import pytest

from other.grist_tools import MTLGrist, grist_manager
from routers.decision import TagError, _d2_invalidate_cache, parse_tags, tags_from_cell

pytestmark = pytest.mark.core

SECRETARY_ID = 1837984392  # itolstov: секретарь PFM, GORA, USDMM и MTLA (сид)
GORA_DRAFT_UUID = "aaaabbbbccccddddeeeeffff00003333"  # GORA вопрос 1, черновик
PFM_R1_UUID = "aaaabbbbccccddddeeeeffff00001111"  # PFM вопрос 1, чтение 1


@pytest.mark.parametrize(
    ("raw", "tags"),
    [
        ("", []),
        ("#technical", ["#technical"]),
        ("#technical membership", ["#technical", "#membership"]),
        ("  #Техническое   #member_2  ", ["#Техническое", "#member_2"]),
        ("#technical #technical", ["#technical"]),
        ("technical #technical", ["#technical"]),
        (" ".join(f"#t{i}" for i in range(5)), [f"#t{i}" for i in range(5)]),
    ],
)
def test_parse_tags(raw, tags):
    assert parse_tags(raw) == tags


@pytest.mark.parametrize(
    "raw",
    [
        "te-st",  # дефис
        "#",  # пустой тег
        "#" + "a" * 33,  # длиннее 32
        " ".join(f"#t{i}" for i in range(6)),  # больше 5
        "#tag,",  # пунктуация
    ],
)
def test_parse_tags_rejects(raw):
    with pytest.raises(TagError):
        parse_tags(raw)


def test_tags_from_cell_filters_garbage():
    assert tags_from_cell("#a #b") == ["#a", "#b"]
    assert tags_from_cell("#a ## x #c-d") == ["#a"]
    assert tags_from_cell(None) == []
    assert tags_from_cell(348) == []  # рукописная ячейка не числа — пусто


async def _login(client, org):
    async with client.session_transaction() as session:
        session["userdata"] = {"id": SECRETARY_ID, "username": "itolstov"}
        session["user_id"] = SECRETARY_ID
        session["d2_org"] = org


async def _get(client, url):
    return (await (await client.get(url)).get_data()).decode("utf-8")


def _hints(html):
    """Варианты <datalist id="d2-tag-hints"> по порядку."""
    import re

    datalist = html.split('<datalist id="d2-tag-hints">', 1)[1].split("</datalist>", 1)[
        0
    ]
    return re.findall(r'value="([^"]+)"', datalist)


async def _add_reading(client, org, number, uuid, tags, title="Т"):
    await grist_manager.post_data(
        MTLGrist.QUESTIONS,
        {
            "records": [
                {"fields": {"NUMBER": number, "TITLE": title, "READING": 1, "ORG": org}}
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
                        "READING": 1,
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


@pytest.mark.asyncio
async def test_hints_are_tags_of_the_current_workspace_only(client, d2_stand):
    """Подсказки — различные TAGS чтений вопросов только этой орги, по
    частоте; в чужом воркспейсе своих тегов не видно."""
    await _add_reading(client, "MTLA", 1, "m" * 31 + "1", "#membership #technical")
    await _add_reading(client, "MTLA", 2, "m" * 31 + "2", "#membership")
    await _add_reading(client, "PFM", 9, "p" * 31 + "1", "#economy")
    await _login(client, "MTLA")

    html = await _get(client, "/d2/fragment/form")
    assert _hints(html) == ["#membership", "#technical"]
    assert 'value=""' in html.split('id="tags"', 1)[1].split(">", 1)[0]  # новое — пусто

    await _login(client, "PFM")
    html = await _get(client, "/d2/fragment/form")
    assert _hints(html) == ["#economy"]

    # Страница вопроса — по орге вопроса, не по воркспейсу: MTLA-вопрос в PFM.
    html = await _get(client, f"/d2/{'m' * 31}1")
    assert _hints(html) == ["#membership", "#technical"]
    assert 'value="#membership #technical"' in html  # текущие теги строки


@pytest.mark.asyncio
async def test_no_saved_tags_means_no_hints(client, d2_stand):
    await _login(client, "MTLA")
    html = await _get(client, "/d2/fragment/form")
    assert _hints(html) == []


@pytest.mark.asyncio
async def test_add_draft_writes_tags(client, d2_stand):
    """Черновик нового вопроса: TAGS записан нормализованной строкой, «#» добавился,
    дубликат убрался. Telegram не трогается — черновик."""
    await _login(client, "MTLA")
    before = len(d2_stand.rows("QUESTION_DATA"))

    resp = await client.post(
        "/d2/add",
        form={
            "question_number": "1",
            "short_subject": "Тема",
            "inquiry": "<p><b>Вопрос 1: Тема</b></p>",
            "status": "☑️ #next",
            "reading": "1",
            "as_draft": "on",
            "tags": "membership #technical membership",
        },
    )

    assert resp.status_code == 302
    rows = d2_stand.rows("QUESTION_DATA")[before:]
    assert len(rows) == 1
    assert rows[0]["TAGS"] == "#membership #technical"
    assert not rows[0].get("TELEGRAM_LINK")
    question = d2_stand.rows("QUESTIONS")[-1]
    assert (question["ORG"], question["NUMBER"]) == ("MTLA", 1)


@pytest.mark.asyncio
async def test_add_with_bad_tag_writes_nothing(client, d2_stand):
    await _login(client, "MTLA")
    before = (len(d2_stand.rows("QUESTIONS")), len(d2_stand.rows("QUESTION_DATA")))

    resp = await client.post(
        "/d2/add",
        form={
            "question_number": "1",
            "short_subject": "Тема",
            "inquiry": "<p>Т</p>",
            "status": "☑️ #next",
            "reading": "1",
            "as_draft": "on",
            "tags": "member-ship",
        },
    )

    assert resp.status_code == 302
    assert (
        len(d2_stand.rows("QUESTIONS")),
        len(d2_stand.rows("QUESTION_DATA")),
    ) == before
    async with client.session_transaction() as session:
        flashes = [message for _, message in session.get("_flashes", [])]
    assert any("Хештег «member-ship» не подходит" in m for m in flashes)


@pytest.mark.asyncio
async def test_edit_draft_updates_tags(client, d2_stand):
    """Правка черновика (того же чтения): TAGS строки обновляется; черновик
    в Telegram не идёт."""
    await _login(client, "GORA")

    resp = await client.post(
        f"/d2/{GORA_DRAFT_UUID}",
        form={
            "short_subject": "Новая тема",
            "inquiry": "<p>Тело</p>",
            "status": "❗️ #active",
            "reading": "1",
            "tags": "#technical",
        },
    )

    assert resp.status_code == 302
    row = next(
        r for r in d2_stand.rows("QUESTION_DATA") if r.get("UUID") == GORA_DRAFT_UUID
    )
    assert row["TAGS"] == "#technical"
    assert row["BODY"] == "<p>Тело</p>"
    assert not row.get("TELEGRAM_LINK")

    # Очистили поле — тегов в строке больше нет.
    resp = await client.post(
        f"/d2/{GORA_DRAFT_UUID}",
        form={
            "short_subject": "Новая тема",
            "inquiry": "<p>Тело</p>",
            "status": "❗️ #active",
            "reading": "1",
            "tags": "",
        },
    )
    assert resp.status_code == 302
    row = next(
        r for r in d2_stand.rows("QUESTION_DATA") if r.get("UUID") == GORA_DRAFT_UUID
    )
    assert row["TAGS"] == ""
