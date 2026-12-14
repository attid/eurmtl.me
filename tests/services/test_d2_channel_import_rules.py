"""D2: чистые правила импорта поста канала (services/d2_channel_import).

Без I/O: валидация payload, разбор заголовка/статуса/чтения, нормализация
BODY и план записи. Сквозной путь (эндпоинт + Grist-двойник) — в
tests/routers/test_d2_channel_import.py.
"""

from datetime import datetime

import pytest

from routers.decision import statuses
from services.d2_channel_import import (
    ACTION_NEW_QUESTION,
    ACTION_NEW_READING,
    DEFAULT_STATUS,
    IGNORED_DUPLICATE_LINK,
    IGNORED_NO_FREE_READING,
    NUMBER_AHEAD_LIMIT,
    NUMBER_LOOKBACK,
    TITLE_MAX_LEN,
    ImportIgnored,
    ImportPlan,
    created_at,
    created_by,
    detect_reading,
    detect_status,
    message_text,
    normalize_body_html,
    number_ceiling,
    number_floor,
    parse_number,
    plan_import,
    plain_text_body,
    rich_message_text,
    sender_of,
    telegram_link,
    validate_channel_post_payload,
)

pytestmark = pytest.mark.core

CHAT = {"id": -1002042260878, "type": "channel"}


def _payload(**overrides) -> dict:
    payload = {"message_id": 497, "date": 1763642520, "chat": dict(CHAT)}
    payload.update(overrides)
    return payload


# ------------------------------------------------------------ Валидация


def test_minimal_payload_is_valid():
    assert validate_channel_post_payload(_payload()) is None


def test_sender_key_from_bot_api_is_accepted_too():
    payload = _payload(**{"from": {"id": 5, "is_bot": True, "first_name": "x"}})

    assert validate_channel_post_payload(payload) is None
    assert sender_of(payload)["id"] == 5


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"message_id": None}, "message_id: must be a positive integer (got None)"),
        ({"message_id": True}, "message_id: must be a positive integer (got bool)"),
        ({"message_id": 0}, "message_id: must be a positive integer (got int)"),
        ({"date": "1763642520"}, "date: must be an integer (got str)"),
        (
            {"date": 10**14},
            "date: must be a valid Unix timestamp (got 100000000000000)",
        ),
        ({"from_user": "x"}, "from_user: must be a JSON object (got str)"),
        ({"from": 5}, "from: must be a JSON object (got int)"),
        ({"chat": None}, "chat: must be a JSON object (got None)"),
        (
            {"chat": {"id": 1.5, "type": "channel"}},
            "chat.id: must be an integer (got float)",
        ),
        ({"chat": {"id": 1}}, "chat.type: must be a string (got None)"),
        (
            {"from_user": {"id": "10", "is_bot": False, "first_name": "x"}},
            "from.id: must be an integer (got str)",
        ),
        (
            {"from_user": {"id": 10, "is_bot": "no", "first_name": "x"}},
            "from.is_bot: must be a boolean (got str)",
        ),
        (
            {
                "from_user": {
                    "id": 10,
                    "is_bot": False,
                    "first_name": "x",
                    "username": 5,
                }
            },
            "from.username: must be a string (got int)",
        ),
        ({"text": 5}, "text: must be a string (got int)"),
        ({"caption": []}, "caption: must be a string (got list)"),
        ({"entities": {}}, "entities: must be an array (got dict)"),
        ({"caption_entities": "x"}, "caption_entities: must be an array (got str)"),
        ({"rich_message": []}, "rich_message: must be a JSON object (got list)"),
        (
            {"rich_message": {"blocks": 123}},
            "rich_message.blocks: must be an array (got int)",
        ),
    ],
)
def test_bad_field_types_are_reported_with_path(overrides, message):
    assert validate_channel_post_payload(_payload(**overrides)) == message


def test_non_object_payload_is_rejected():
    assert (
        validate_channel_post_payload([1, 2])
        == "message: must be a JSON object (got list)"
    )


def test_poll_of_any_shape_passes_boundary():
    # Опрос отбраковывается на сайте по одному факту наличия.
    assert validate_channel_post_payload(_payload(poll={"id": "1"})) is None


def test_sender_of_tolerates_garbage():
    assert sender_of({"from_user": "x"}) == {}
    assert sender_of({}) == {}


def test_telegram_link_matches_site_format():
    assert telegram_link(-1002042260878, 497) == "https://t.me/c/2042260878/497"


def test_created_at_and_created_by_match_site_format():
    stamp = 1763642520
    assert created_at(stamp) == datetime.fromtimestamp(stamp).isoformat()
    assert created_by({"username": "xalvara"}) == "@xalvara"
    assert created_by({"username": ""}) == ""
    assert created_by({}) == ""


def test_default_status_is_a_real_status():
    assert DEFAULT_STATUS in statuses


# ---------------------------------------------------------------- Текст


def test_message_text_prefers_text_then_caption_then_rich():
    assert message_text({"text": "a", "caption": "c"}) == "a"
    assert message_text({"caption": "c"}) == "c"
    assert message_text({"rich_message": {"blocks": [{"text": "r"}]}}) == "r"
    assert message_text({}) == ""


def test_rich_message_text_flattens_nested_blocks():
    rich = {
        "blocks": [
            {"type": "paragraph", "text": ["жирн", {"type": "bold", "text": "ссылка"}]},
            {
                "type": "list",
                "blocks": [
                    {"type": "list_item", "text": "Пункт 1"},
                    {"type": "list_item", "text": "Пункт 2"},
                ],
            },
            {"type": "divider"},
        ]
    }

    assert rich_message_text(rich) == "жирнссылка\nПункт 1\nПункт 2"


@pytest.mark.parametrize("rich", [{"blocks": 123}, {"blocks": "x"}, {}])
def test_rich_message_text_tolerates_wrong_blocks(rich):
    # Граница такое не пропустит (400), но и внутри падать нельзя.
    assert rich_message_text(rich) == ""


@pytest.mark.parametrize(
    ("text", "status"),
    [
        ("✅ #done #decision", "✅ #done"),
        ("☑️ #next #third_reading", "☑️ #next"),
        ("  \n‼️ #control\nтекст", "‼️ #control"),
        ("✅ #doneish", DEFAULT_STATUS),
        ("Одобрено ✅ #done", DEFAULT_STATUS),
    ],
)
def test_detect_status(text, status):
    assert detect_status(text, statuses) == status


@pytest.mark.parametrize(
    ("text", "reading"),
    [
        ("☑️ #next #first_reading", 1),
        ("☑️ #next #second_reading", 2),
        ("✅ #done #THIRD_READING", 3),  # легаси-тег: пост со старым тегом не теряем
        ("✅ #done #decision", 3),  # в МТЛА третье чтение — #decision
        ("✅ #done #declined #decision", 3),
        ("☑️ #next #decision #technical", 3),  # посторонний тег не мешает
        ("☑️ #next #technical", None),  # посторонний тег — не чтение
        ("✅ #done #fourth_reading", None),
        ("✅ #done\n#second_reading во второй строке", None),
        ("✅ #done #first_readings", None),
    ],
)
def test_detect_reading(text, reading):
    assert detect_reading(text, "MTLA") == reading


def test_detect_reading_tags_belong_to_their_org():
    """#decision — тег МТЛА и RELY; для suffix-орги это посторонний тег."""
    assert detect_reading("✅ #done #decision", "RELY") == 3
    assert detect_reading("✅ #done #decision", "PFM") is None


def test_plan_decision_tag_is_third_reading_even_with_free_second_slot():
    """Раньше тег #decision не знали, и ручное решение приклеивалось первым
    свободным слотом — вторым чтением, если второе чтение ещё не в Grist."""
    questions = [_question(346, id_=7, reading=1)]
    rows = [_reading(7, 1, "https://t.me/c/2042260878/900")]

    plan = _plan("✅ #done #decision\n\nВопрос 346: Тема", questions, rows)

    assert (plan.action, plan.number, plan.reading, plan.question_reading) == (
        ACTION_NEW_READING,
        346,
        3,
        3,
    )


@pytest.mark.parametrize(
    ("text", "next_number", "expected"),
    [
        # Форматы из реальной выгрузки канала совета.
        (
            "✅ #done #decision\n\nВопрос 347: О переводе\n\nТекст",
            348,
            (347, "О переводе"),
        ),
        (
            "Question 66: On updating the representative",
            70,
            (66, "On updating the representative"),
        ),
        ("Вопрос: 134: О пополнении", 140, (134, "О пополнении")),
        ("Вопрос № 252 Об обмене MTLCrowd", 255, (252, "Об обмене MTLCrowd")),
        ("#347 Тема", 348, (347, "Тема")),
        ("№ 347 Тема", 348, (347, "Тема")),
        # Голое число — не номер вопроса: год или сумма в начале строки не
        # должны поднять вершину ряда (иначе следующие посты выпадут из пола).
        ("346. Тема", 348, (None, "")),
        ("2026 год: итоги", 348, (None, "")),
        ("500 TT активистам", 348, (None, "")),
        ("#2026 отчётный год", 348, (None, "")),  # выше потолка ряда
        ("вопрос 345 - Тема", 348, (345, "Тема")),
        ("Вопрос 347 — Тема", 348, (347, "Тема")),
        (
            "Вопрос 347:\nТема на следующей строке",
            348,
            (347, "Тема на следующей строке"),
        ),
        ("Вопрос 349:", 348, (349, "")),
        ("Вопрос 350:   ", 348, (350, "")),
        # Число впереди ряда годится: канал — источник номеров, ряд догоняет.
        ("Вопрос 352: Тема", 348, (352, "Тема")),
        ("Вопрос 398: На границе", 348, (398, "На границе")),  # next + 50
        ("Вопрос 399: За границей", 348, (None, "")),
        # Позднее решение по старому вопросу — в пределах LOOKBACK от вершины.
        ("✅ #done #decision\n\nВопрос 308: Старый", 348, (308, "Старый")),
        # Заголовок на третьей строке поиска, тема — за её пределами.
        (
            "✅ #done\n\n20 ноября\n\nВопрос 347:\n\nТема на четвёртой",
            348,
            (347, "Тема на четвёртой"),
        ),
        ("a\nb\nВопрос 347: Тема", 348, (347, "Тема")),
        ("Вопрос 1: " + "y" * (TITLE_MAX_LEN + 50), 1, (1, "y" * TITLE_MAX_LEN)),
        # Не распознаётся.
        ("a\nb\nc\nВопрос 347: Тема", 348, (None, "")),  # четвёртая строка
        ("Вопрос 12 марта", 348, (None, "")),  # ниже пола ряда: случайное число
        ("Вопрос 287: Старый", 348, (None, "")),  # ниже пола ряда (288 — граница)
        ("Предлагаю вопрос 345: тема", 348, (None, "")),  # не в начале строки
        ("Перевод 345 TT активистам", 348, (None, "")),  # не в начале строки
        (
            "☑️ #next #first_reading\n1. Подписать\n2. Утвердить",
            348,
            (None, ""),
        ),  # пункты списка
        ("Вопрос _: О переводе", 348, (None, "")),  # номер не проставлен
        ("", 348, (None, "")),
    ],
)
def test_parse_number(text, next_number, expected):
    assert parse_number(text, next_number) == expected


def test_number_bounds_follow_the_row():
    assert number_floor(1) == 1  # не ниже единицы
    assert number_floor(NUMBER_LOOKBACK + 5) == 5
    assert number_floor(348) == 348 - NUMBER_LOOKBACK
    assert number_ceiling(348) == 348 + NUMBER_AHEAD_LIMIT


def test_normalize_body_html_keeps_line_breaks():
    assert normalize_body_html("a\nb") == "<p>a<br>b</p>"
    assert normalize_body_html("a\r\nb\rc") == "<p>a<br>b<br>c</p>"
    assert normalize_body_html("<b>x\ny</b>") == "<p><b>x<br>y</b></p>"
    assert normalize_body_html("&lt;tag&gt; &amp;") == "<p>&lt;tag&gt; &amp;</p>"


def test_normalize_body_html_strips_trailing_blanks_only():
    assert normalize_body_html("a\n\n") == "<p>a</p>"
    assert normalize_body_html("  a  \n ") == "<p>  a</p>"
    assert normalize_body_html("") == ""
    assert normalize_body_html("  \n") == ""


def test_normalize_body_html_leaves_block_tags_alone():
    pre = "<pre><code>a\nb</code></pre>"
    assert normalize_body_html(pre) == pre
    assert (
        normalize_body_html("<blockquote>q</blockquote>")
        == "<blockquote>q</blockquote>"
    )
    mixed = "текст\n<pre><code>a\nb</code></pre>\nхвост"
    assert normalize_body_html(mixed) == (
        "текст<br><pre><code>a\nb</code></pre><br>хвост"
    )


def test_plain_text_body_escapes_markup():
    assert plain_text_body('a < b\n c & d "q"') == '<p>a &lt; b<br> c &amp; d "q"</p>'


# ---------------------------------------------------------------- План


def _question(number, id_=1, org="MTLA", reading=1):
    return {
        "id": id_,
        "NUMBER": number,
        "TITLE": "Тема",
        "READING": reading,
        "ORG": org,
    }


def _reading(question_id, reading, link=""):
    row = {"QUESTION_ID": question_id, "READING": reading}
    if link:
        row["TELEGRAM_LINK"] = link
    return row


def _plan(
    text, questions=None, rows=None, link="https://t.me/c/2042260878/1", **kwargs
):
    options = {
        "org": "MTLA",
        "org_readings": 3,
        "next_number": 348,
        "statuses": statuses,
    } | kwargs
    return plan_import(
        questions=questions or [],
        question_data=rows or [],
        text=text,
        link=link,
        **options,
    )


@pytest.mark.parametrize(
    "cell",
    [
        " https://t.me/c/2042260878/497 ",
        "https://t.me/c/2042260878/497?single",  # ссылка из альбома, вставили руками
        "https://t.me/c/2042260878/497/",
        "https://t.me/c/2042260878/497#x",
    ],
)
def test_plan_duplicate_link_is_ignored(cell):
    # Ячейку правят руками: нормализация как у сайта (_row_telegram_link).
    rows = [_reading(1, 1, link=cell)]

    plan = _plan("Вопрос 347: Тема", rows=rows, link="https://t.me/c/2042260878/497")

    assert plan == ImportIgnored(IGNORED_DUPLICATE_LINK)


def test_plan_other_post_link_is_not_a_duplicate():
    rows = [_reading(1, 1, link="https://t.me/c/2042260878/49")]

    plan = _plan("Вопрос 347: Тема", rows=rows, link="https://t.me/c/2042260878/497")

    assert plan.action == ACTION_NEW_QUESTION


def test_plan_free_number_creates_new_question():
    """Номер свободен — новый вопрос; чтение — по тегу: #decision — третье."""
    plan = _plan("✅ #done #decision\n\nВопрос 347: О переводе\n\nТекст")

    assert plan == ImportPlan(
        action=ACTION_NEW_QUESTION,
        reading=3,
        status="✅ #done",
        number=347,
        title="О переводе",
    )


def test_plan_new_question_honours_reading_tag():
    plan = _plan("☑️ #next #third_reading\n\nВопрос 345: Т")

    assert (plan.action, plan.reading, plan.status) == (
        ACTION_NEW_QUESTION,
        3,
        "☑️ #next",
    )


def test_plan_taken_number_becomes_reading_of_that_org_only():
    # Тот же номер в другой орге и строка без ORG (легаси PFM) — не этот вопрос.
    questions = [
        _question(347, id_=7, reading=2),
        _question(347, id_=8, org="GORA"),
        _question(347, id_=9, org=None),
    ]
    rows = [_reading(7, 1, "https://t.me/c/1/1"), _reading(7, 2, "https://t.me/c/1/2")]

    plan = _plan("❗️ #active\n\nВопрос 347: Тема", questions, rows)

    assert plan == ImportPlan(
        action=ACTION_NEW_READING,
        reading=3,
        status="❗️ #active",
        number=347,
        title="Тема",
        question_id=7,
        question_reading=3,
    )


def test_plan_reading_tag_is_used_only_when_that_reading_is_free():
    questions = [_question(345, id_=7, reading=3)]
    rows = [_reading(7, 1, "https://t.me/c/1/1"), _reading(7, 3, "https://t.me/c/1/3")]

    tagged_free = _plan("✅ #done #second_reading\n\nВопрос 345: Т", questions, rows)
    tagged_busy = _plan("✅ #done #first_reading\n\nВопрос 345: Т", questions, rows)

    # Занятые 1 и 3: тег на свободное 2 — верим; тег на занятое 1 — первое свободное.
    assert (tagged_free.action, tagged_free.reading) == (ACTION_NEW_READING, 2)
    assert (tagged_busy.action, tagged_busy.reading) == (ACTION_NEW_READING, 2)
    # max+1 здесь дал бы 4 — за пределы трёх чтений. READING вопроса (3) выше
    # нового чтения: поднимать нечего, PATCH в Grist не нужен.
    assert (tagged_busy.question_id, tagged_busy.question_reading) == (7, None)


def test_plan_raises_question_reading_when_new_reading_is_higher():
    questions = [_question(345, id_=7, reading=1)]
    rows = [_reading(7, 1, "https://t.me/c/1/1")]

    plan = _plan("✅ #done #third_reading\n\nВопрос 345: Т", questions, rows)

    assert (plan.action, plan.reading, plan.question_reading) == (
        ACTION_NEW_READING,
        3,
        3,
    )


def test_plan_no_free_reading_is_ignored():
    questions = [_question(345, id_=7)]
    rows = [_reading(7, number, f"https://t.me/c/1/{number}") for number in (1, 2, 3)]

    assert _plan("❗️ #active\n\nВопрос 345: Т", questions, rows) == ImportIgnored(
        IGNORED_NO_FREE_READING
    )


def test_plan_single_reading_org_has_one_slot():
    questions = [_question(5, id_=7, org="USDMM")]
    rows = [_reading(7, 1, "https://t.me/c/1/1")]

    plan = _plan(
        "Вопрос 5: Т", questions, rows, org="USDMM", org_readings=0, next_number=6
    )

    assert plan == ImportIgnored(IGNORED_NO_FREE_READING)


def test_plan_reads_numbers_edited_by_hand():
    questions = [{"id": 7, "NUMBER": "347.0", "ORG": "MTLA"}]
    rows = [{"QUESTION_ID": "7.0", "READING": 2.0}]

    plan = _plan("Вопрос 347: Т", questions, rows)

    assert (plan.action, plan.question_id, plan.reading) == (ACTION_NEW_READING, 7, 1)


@pytest.mark.parametrize(
    ("text", "title"),
    [
        (
            "Собрание совета в субботу в 18:00\nПриходите",
            "Собрание совета в субботу в 18:00",
        ),
        # Строка после статуса становится темой.
        ("🔇 #canceled\nВопрос вынесен с повестки", "Вопрос вынесен с повестки"),
        # Номер не проставили («Вопрос _») — пост всё равно становится вопросом.
        ("☑️ #next #first_reading\nВопрос _: О переводе", "Вопрос _: О переводе"),
        ("❗️ #active", ""),
        ("x" * (TITLE_MAX_LEN + 50), "x" * TITLE_MAX_LEN),
    ],
)
def test_plan_without_recognised_number_takes_next_number(text, title):
    plan = _plan(text)

    assert plan == ImportPlan(
        action=ACTION_NEW_QUESTION,
        reading=1,
        status=detect_status(text, statuses),
        number=348,
        title=title,
    )


def test_plan_unrecognised_old_number_is_not_attached_to_old_question():
    """Ниже пола ряда (287 при следующем 348) число вопросом не считается:
    пост становится новым вопросом со следующим номером, а не чтением старого."""
    questions = [_question(287, id_=7), _question(288, id_=8, reading=2)]
    rows = [
        _reading(7, 1, "https://t.me/c/1/1"),
        _reading(8, 1, "https://t.me/c/2/1"),
        _reading(8, 2, "https://t.me/c/2/2"),
    ]

    stale = _plan("✅ #done #decision\n\nВопрос 287: Старый", questions, rows)
    late = _plan("✅ #done #decision\n\nВопрос 288: Ещё в ряду", questions, rows)

    assert (stale.action, stale.number) == (ACTION_NEW_QUESTION, 348)
    assert (late.action, late.number, late.reading, late.question_reading) == (
        ACTION_NEW_READING,
        288,
        3,
        3,
    )


def test_plan_late_decision_finds_its_old_question():
    """Реальный случай: решение по вопросу 288 (id 885) пришло, когда ряд
    дошёл до 335 — на 47 номеров позже. Оно должно попасть в вопрос 288,
    а не съесть следующий номер ряда (иначе следующий ручной вопрос приклеится
    к нему чтением)."""
    questions = [_question(288, id_=7, reading=2)] + [
        _question(n, id_=100 + n) for n in range(289, 336)
    ]
    rows = [_reading(7, 1, "https://t.me/c/1/1"), _reading(7, 2, "https://t.me/c/1/2")]

    plan = _plan(
        "✅ #done #decision\n\nВопрос 288: О довыборах",
        questions,
        rows,
        next_number=336,
    )

    assert (plan.action, plan.number, plan.question_id, plan.reading) == (
        ACTION_NEW_READING,
        288,
        7,
        3,
    )


@pytest.mark.parametrize(
    "text",
    [
        "2026 год: итоги\nТекст",  # год в начале строки
        "500 TT активистам\nТекст",  # сумма в начале строки
        "#2026 отчётный год\nТекст",  # выше потолка ряда
    ],
)
def test_plan_bare_big_number_never_wrecks_the_row(text):
    """Одно случайное большое число не должно стать №2026: вершина ряда
    улетела бы вперёд, и все следующие вопросы выпали бы из пола."""
    plan = _plan(text)

    assert (plan.action, plan.number) == (ACTION_NEW_QUESTION, 348)


def test_plan_next_number_is_int_even_if_grist_cell_is_float():
    plan = _plan("Собрание совета", next_number=348.0)

    assert plan.number == 348
    assert type(plan.number) is int


def test_plan_list_items_are_not_a_number():
    """Пункт списка в первых строках не съедает пост: он получает следующий номер."""
    plan = _plan("☑️ #next #first_reading\n1. Подписать\n2. Утвердить")

    assert (plan.action, plan.number, plan.reading) == (ACTION_NEW_QUESTION, 348, 1)
