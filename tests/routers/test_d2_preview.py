"""POST /d2/preview — предпросмотр поста в том виде, в каком его соберёт
публикация: шапка «статус #тег_чтения», тело 1:1, подвал.

Без моков: Grist — настоящий двойник стенда по HTTP (фикстра d2_stand), гейт
правок — реальный путь тест-режима (Secretaries/Accounts/Users двойника),
сессия — секретарь орги. Предпросмотр ничего не пишет — проверяем, что строки
двойника не изменились.
"""

import pytest

from other.grist_tools import MTLGrist

pytestmark = [pytest.mark.asyncio, pytest.mark.core]

URL = "/d2/preview"
SECRETARY_ID = 1837984392  # itolstov: секретарь PFM, GORA, USDMM и MTLA (сид стенда)
OUTSIDER_ID = 1863399780  # attid: не подписант и не секретарь
PFM_R1_UUID = "aaaabbbbccccddddeeeeffff00001111"  # PFM вопрос 1, чтение 1 (published)
TFM_UUID = (
    "aaaabbbbccccddddeeeeffff00009999"  # вопрос орги без адреса — никому не виден
)
GORA_DRAFT_UUID = "aaaabbbbccccddddeeeeffff00003333"  # GORA вопрос 1, черновик
BODY = "<p><b>Вопрос 7: Тема</b></p><p>Тело <tg-spoiler>спойлер</tg-spoiler></p>"
R1_LINK = '<a href="https://t.me/c/1863399780/100">Первое чтение</a>'
R2_LINK = '<a href="https://t.me/c/1863399780/101">Второе чтение</a>'
# Базовый URL тест-клиента и uuid-заглушка предпросмотра нового вопроса.
BASE = "http://localhost"
PLACEHOLDER = "0" * 32


def _form(**overrides):
    data = {
        "status": "☑️ #next",
        "inquiry": BODY,
        "reading": "2",
        "question_number": "7",
        "short_subject": "Тема",
    }
    data.update(overrides)
    return data


async def _login(client, telegram_id=SECRETARY_ID, username="itolstov", org="PFM"):
    async with client.session_transaction() as session:
        session["userdata"] = {"id": telegram_id, "username": username}
        session["user_id"] = telegram_id
        session["d2_org"] = org


async def _get(client, url):
    return (await (await client.get(url)).get_data()).decode("utf-8")


async def _preview(client, **overrides):
    response = await client.post(URL, form=_form(**overrides))
    return response.status_code, (await response.get_data()).decode("utf-8")


def _post_only(html):
    """Внутренность баббла: всё между открывающим тегом и подписью."""
    return html.split('<div class="d2-tg-post">', 1)[1].split("</div>\n<p", 1)[0]


async def test_prefix_org_new_question_full_post(client, d2_stand):
    """MTLA: шапка «статус #тег чтения», сразу тело 1:1, подвал без строки
    чтений (их нет), «Открыть на eurmtl.me» с заглушкой uuid, Added by —
    текущий пользователь."""
    await _login(client, org="MTLA")

    status, html = await _preview(client)

    assert status == 200
    assert "<html" not in html.lower()  # фрагмент для модалки, не страница
    post = _post_only(html)
    assert post == (
        "<p><b>☑️ #next #second_reading</b></p>"
        + BODY
        + "<p>---</p><p>-</p>"
        + f'<p><a href="{BASE}/d/{PLACEHOLDER}">Открыть на eurmtl.me</a></p>'
        + "<p>Added by @itolstov</p>"
    )
    assert "Чтение" not in post
    assert "Черновик" not in html


async def test_suffix_org_header_is_status_only(client, d2_stand):
    await _login(client, org="PFM")

    status, html = await _preview(client, status="❗️ #active", reading="1")

    assert status == 200
    assert _post_only(html).startswith("<p><b>❗️ #active</b></p>" + BODY)


async def test_tags_from_form_go_to_status_line(client, d2_stand):
    """Хештеги формы — в конец строки статуса после тега чтения; «#» можно
    не писать. Для существующего чтения — тоже из формы: с ними «Сохранить и
    обновить в Telegram» соберёт пост. Недопустимый тег — 400."""
    await _login(client, org="MTLA")

    status, html = await _preview(client, tags="#membership technical")
    assert status == 200
    assert _post_only(html).startswith(
        "<p><b>☑️ #next #second_reading #membership #technical</b></p>"
    )

    status, html = await _preview(
        client, uuid=PFM_R1_UUID, reading="", tags="#technical"
    )
    assert status == 200
    assert _post_only(html).startswith("<p><b>☑️ #next #technical</b></p>")

    status, html = await _preview(client, tags="te-st")
    assert (status, html) == (400, "Хештег «te-st» не подходит.")


async def test_draft_is_marked_as_not_published(client, d2_stand):
    """«Сохранить как черновик»: пометка, пост всё равно показываем."""
    await _login(client)

    status, html = await _preview(client, as_draft="on")

    assert status == 200
    assert "Черновик: в Telegram этот пост не уйдёт." in html
    assert BODY in html


async def test_existing_question_same_reading_keeps_uuid_and_author(client, d2_stand):
    """Правка того же чтения: как у публикуемого поста — настоящий uuid в
    «Открыть на eurmtl.me», автор чтения (CREATED_BY без @), в подвале
    ссылки остальных чтений без своего. Радиокнопка опубликованного чтения
    disabled и в форму не попадает — чтение берётся из строки."""
    await _login(client)

    status, html = await _preview(
        client, uuid=PFM_R1_UUID, reading="", status="☑️ #next"
    )

    assert status == 200
    post = _post_only(html)
    assert post == (
        "<p><b>☑️ #next</b></p>"
        + BODY
        + "<p>---</p>"
        + f"<p>{R2_LINK}</p>"
        + "<p>-</p>"
        + f'<p><a href="{BASE}/d/{PFM_R1_UUID}">Открыть на eurmtl.me</a></p>'
        + "<p>Added by itolstov</p>"
    )
    assert "Черновик" not in html  # строка опубликована


async def test_existing_question_other_reading_uses_new_reading_rules(client, d2_stand):
    """Смена чтения: у нового чтения uuid ещё нет (заглушка), автор — тот,
    кто создаёт (сессия, с @), подвал — ссылки существующих чтений."""
    await _login(client)

    status, html = await _preview(client, uuid=PFM_R1_UUID, reading="3")

    assert status == 200
    post = _post_only(html)
    assert post == (
        "<p><b>☑️ #next</b></p>"
        + BODY
        + "<p>---</p>"
        + f"<p>{R1_LINK} | {R2_LINK}</p>"
        + "<p>-</p>"
        + f'<p><a href="{BASE}/d/{PLACEHOLDER}">Открыть на eurmtl.me</a></p>'
        + "<p>Added by @itolstov</p>"
    )


async def test_question_of_another_org_follows_its_own_rules(client, d2_stand):
    """Орга вопроса — из строки, не из воркспейса: MTLA-вопрос в сессии PFM
    собирается по правилам MTLA (тег чтения в шапке) и автору чтения."""
    from other.grist_tools import grist_manager
    from routers.decision import _d2_invalidate_cache

    await _login(client, org="PFM")
    await grist_manager.post_data(
        MTLGrist.QUESTIONS,
        {
            "records": [
                {"fields": {"NUMBER": 1, "TITLE": "МТЛА", "READING": 1, "ORG": "MTLA"}}
            ]
        },
    )
    await grist_manager.post_data(
        MTLGrist.QUESTION_DATA,
        {
            "records": [
                {
                    "fields": {
                        "QUESTION_ID": 9,
                        "READING": 1,
                        "UUID": "mtla0000000000000000000000000001",
                        "BODY": "<p>МТЛА тело</p>",
                        "STATUS": "☑️ #next",
                        "CREATED_BY": "@mtla_author",
                    }
                }
            ]
        },
    )
    _d2_invalidate_cache()

    status, html = await _preview(
        client, uuid="mtla0000000000000000000000000001", reading=""
    )

    assert status == 200
    assert _post_only(html).startswith("<p><b>☑️ #next #first_reading</b></p>" + BODY)
    assert "Added by @mtla_author</p>" in html


async def test_reading_out_of_range_or_not_a_number_is_400(client, d2_stand):
    await _login(client)

    status, html = await _preview(client, reading="4")
    assert (status, html) == (400, "Чтение должно быть от 1 до 3.")

    status, html = await _preview(client, reading="abc")
    assert (status, html) == (400, "Чтение должно быть целым числом.")


async def test_unknown_or_invisible_question_is_404(client, d2_stand):
    """Как cmd_d2_show: несуществующий и чужой (орга без адреса) uuid —
    одинаково 404, существование не палим."""
    await _login(client)

    assert await _preview(client, uuid="0" * 32) == (404, "Decision not exist =(")
    assert await _preview(client, uuid=TFM_UUID) == (404, "Decision not exist =(")


async def test_no_workspace_or_no_right_is_403(client, d2_stand):
    """Без сессии, без воркспейса и без права (не секретарь и не подписант)
    — 403; существование вопросов не раскрывает."""
    status, html = await _preview(client)
    assert (status, html) == (403, "Нет права на предпросмотр в этом воркспейсе.")

    await _login(client, org="")
    status, html = await _preview(client)
    assert (status, html) == (403, "Нет права на предпросмотр в этом воркспейсе.")

    async with client.session_transaction() as session:
        session["userdata"] = {"id": OUTSIDER_ID, "username": "attid"}
        session["user_id"] = OUTSIDER_ID
        session["d2_org"] = "PFM"
    status, html = await _preview(client, uuid=PFM_R1_UUID)
    assert status == 404  # вопрос есть, но прав на него нет — как cmd_d2_show


async def test_preview_writes_nothing(client, d2_stand):
    await _login(client, org="MTLA")
    before = {t: d2_stand.rows(t) for t in ("QUESTIONS", "QUESTION_DATA")}

    await _preview(client)
    await _preview(client, uuid=PFM_R1_UUID, reading="", as_draft="on")

    assert {t: d2_stand.rows(t) for t in before} == before


async def test_existing_draft_question_is_marked_as_draft(client, d2_stand):
    """Страница черновика, то же чтение: пометка черновика — из переключателя
    формы (as_draft), не из строки. «Черновик» — как «Сохранить черновик», без
    публикации; «Публикация в Telegram» (as_draft пуст) — без пометки, как
    уйдёт «Сохранить и опубликовать» (решение владельца 2026-12-16)."""
    await _login(client)

    status, html = await _preview(
        client, uuid=GORA_DRAFT_UUID, reading="", as_draft="on"
    )

    assert status == 200
    assert "Черновик: в Telegram этот пост не уйдёт." in html
    assert _post_only(html).startswith("<p><b>☑️ #next</b></p>" + BODY)

    status, html = await _preview(client, uuid=GORA_DRAFT_UUID, reading="")

    assert status == 200
    assert "Черновик: в Telegram этот пост не уйдёт." not in html
    assert _post_only(html).startswith("<p><b>☑️ #next</b></p>" + BODY)


async def test_reading_boundaries(client, d2_stand):
    await _login(client)
    for reading in ("0", "-1"):
        status, html = await _preview(client, reading=reading)
        assert (status, html) == (400, "Чтение должно быть от 1 до 3."), reading

    # Орга без чтений (readings=0): допустимо только 1.
    await _login(client, org="USDMM")
    status, html = await _preview(client, reading="1")
    assert status == 200
    status, html = await _preview(client, reading="2")
    assert (status, html) == (400, "Чтение должно быть от 1 до 1.")


async def test_question_without_org_uses_default_org(client, d2_stand):
    """Легаси-строка без ORG — как cmd_d2_show: орга по умолчанию (PFM,
    suffix-формат), гейты по ней."""
    from other.grist_tools import grist_manager
    from routers.decision import DEFAULT_ORG_NAME, _d2_invalidate_cache

    assert DEFAULT_ORG_NAME == "PFM"
    await _login(client)
    await grist_manager.post_data(
        MTLGrist.QUESTIONS,
        {"records": [{"fields": {"NUMBER": 1, "TITLE": "Легаси", "READING": 1}}]},
    )
    await grist_manager.post_data(
        MTLGrist.QUESTION_DATA,
        {
            "records": [
                {
                    "fields": {
                        "QUESTION_ID": 9,
                        "READING": 1,
                        "UUID": "legacy0000000000000000000000000001",
                        "BODY": "<p>Легаси тело</p>",
                        "STATUS": "❗️ #active",
                        "CREATED_BY": "@legacy_author",
                    }
                }
            ]
        },
    )
    _d2_invalidate_cache()

    status, html = await _preview(
        client, uuid="legacy0000000000000000000000000001", reading=""
    )

    assert status == 200
    assert _post_only(html).startswith("<p><b>☑️ #next</b></p>" + BODY)
    assert "Added by @legacy_author</p>" in html


async def test_forms_have_preview_button_and_modal(client, d2_stand):
    """Обе формы: кнопка [data-d2-preview] внутри form с редактором, модалка
    и обработчик. Анониму (read-only) кнопки и модалки нет."""
    await _login(client)

    form_html = await _get(client, "/d2/fragment/form")
    # Кнопка одна (селектор в JS не в счёт), без uuid — новый вопрос.
    assert form_html.count('class="btn" data-d2-preview=') == 1
    assert 'data-d2-preview=""' in form_html  # без uuid — новый вопрос
    button_at = form_html.index('class="btn" data-d2-preview=""')
    # Кнопка внутри формы вопроса (</form> после неё): body возьмётся из редактора.
    assert (
        form_html.index('<form action="/d2/add"')
        < button_at
        < form_html.index("</form>", button_at)
    )
    assert 'id="d2PreviewModal"' in form_html
    assert "/d2/preview" in form_html  # обработчик подключён

    page_html = await _get(client, f"/d2/{PFM_R1_UUID}")
    assert f'data-d2-preview="{PFM_R1_UUID}"' in page_html
    assert 'id="d2PreviewModal"' in page_html

    anon = client.app.test_client()
    anon_html = await _get(anon, f"/d2/{PFM_R1_UUID}")
    assert "data-d2-preview" not in anon_html
    assert "d2PreviewModal" not in anon_html
