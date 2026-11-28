"""D2: чистые правила импорта поста канала в вопрос — без I/O и без SDK.

Вход — словарь `Message` Bot API (пост канала, каким его прислал skynet_bot),
выход — план записи в Grist или причина отбраковки. Отбраковка по чату,
боту-автору и опросу — в роутере (routers/d2_channel_import.py): там нужны
id канала и id бота.

Решения владельца (2026-11-28, план
docs/exec-plans/active/2026-11-28-d2-channel-import.md): каждый пост не от
бота — вопрос; текст сохраняется целиком и дословно («каждую точку»), лишнее
убирает человек; ссылка на пост сразу едет в TELEGRAM_LINK.
"""

import html
import re
from dataclasses import dataclass
from datetime import datetime

from other import orgs_config

DEFAULT_STATUS = "❗️ #active"  # из routers.decision.statuses, проверяется тестом
TITLE_MAX_LEN = 200
NUMBER_SCAN_LINES = 3
# Номер не старше, чем на NUMBER_LOOKBACK позади вершины ряда: решение по
# вопросу приходит много позже вершины (по выгрузке канала совета — до 47
# номеров, решение по вопросу 288 при вершине 335), а «Вопрос 12 марта» и
# подобные случайные числа номером вопроса не бывают.
NUMBER_LOOKBACK = 60
# И не дальше NUMBER_AHEAD_LIMIT вперёд: канал ведёт номер с небольшим
# опережением (по выгрузке — до 8), а одно случайное большое число («2026»)
# иначе подняло бы вершину ряда и сорвало нумерацию следующих постов.
NUMBER_AHEAD_LIMIT = 50

ACTION_NEW_QUESTION = "new_question"
ACTION_NEW_READING = "new_reading"

IGNORED_DUPLICATE_LINK = "duplicate_link"
IGNORED_NO_FREE_READING = "no_free_reading"

# Номер вопроса — только с явным маркером в начале строки: «Вопрос»/«Question»
# (с лишним двоеточием или без) или знак «№»/«#»; разделитель после числа не
# обязателен: «Вопрос 347: тема», «Вопрос: 134: тема», «Вопрос № 252 тема»,
# «#347 тема». Голое число («346. Тема», «2026 год», «500 TT») и число внутри
# строки («перевод 340 TT») номером вопроса не считается: в канале совета
# вопросов без маркера не было, а год или сумма в начале строки сорвали бы ряд.
_NUMBER_LINE_RE = re.compile(
    r"^\s*(?:(?:вопрос|question)\s*:?\s*(?:[№#]\s*)?|[№#]\s*)(\d{1,5})\s*[:.\-–—)]?\s*(.*)$",
    re.IGNORECASE,
)
# Тег чтения — любой «#слово» первой строки; тегам чтений орги он равен только
# через orgs_config (`reading_tags`: в МТЛА третье чтение — «decision»). Плюс
# легаси «third_reading»: пост со старым тегом не должен потеряться.
_READING_TAG_RE = re.compile(r"#([a-z_]+)\b", re.IGNORECASE)
_LEGACY_READING_TAGS = {"third_reading": 3}
# Блочные теги, которые нельзя заворачивать в <p>.
_BLOCK_TAGS = ("<pre", "<blockquote")
_PRE_SPLIT_RE = re.compile(r"(<pre\b.*?</pre>)", re.IGNORECASE | re.DOTALL)


@dataclass(frozen=True)
class ImportPlan:
    """Что записать в Grist."""

    action: str
    reading: int
    status: str
    number: int  # распознанный номер или следующий в ряду
    title: str = ""
    question_id: int | None = None  # существующий вопрос для new_reading
    question_reading: int | None = None  # READING вопроса после new_reading


@dataclass(frozen=True)
class ImportIgnored:
    """Пост не становится вопросом."""

    reason: str


# ------------------------------------------------------------- Валидация


def _type_name(value) -> str:
    return "None" if value is None else type(value).__name__


def _is_timestamp(value: int) -> bool:
    try:
        datetime.fromtimestamp(value)
    except (OverflowError, OSError, ValueError):
        return False
    return True


def _check_int(container: dict, key: str, path: str, positive: bool = False):
    value = container.get(key)
    # type(...) is int, а не isinstance: bool — подкласс int, True не число.
    if type(value) is not int or (positive and value <= 0):
        expectation = "a positive integer" if positive else "an integer"
        return f"{path}: must be {expectation} (got {_type_name(value)})"
    return None


def validate_channel_post_payload(data) -> str | None:
    """Текст ошибки для HTTP 400 или None, если payload корректен.

    Проверяет каждое поле, которое читает разбор (правило 7
    docs/architecture.md): неверный тип — 400, а не 500.
    """
    if not isinstance(data, dict):
        return f"message: must be a JSON object (got {_type_name(data)})"
    error = _check_int(data, "message_id", "message_id", positive=True)
    if error:
        return error
    error = _check_int(data, "date", "date")
    if error:
        return error
    if not _is_timestamp(data["date"]):
        # Иначе datetime.fromtimestamp уронит запрос 500 уже после границы.
        return f"date: must be a valid Unix timestamp (got {data['date']})"

    chat = data.get("chat")
    if not isinstance(chat, dict):
        return f"chat: must be a JSON object (got {_type_name(chat)})"
    error = _check_int(chat, "id", "chat.id")
    if error:
        return error
    if not isinstance(chat.get("type"), str):
        return f"chat.type: must be a string (got {_type_name(chat.get('type'))})"

    # Автор: `from_user` в дампе aiogram, `from` — в самом Bot API.
    for key in ("from_user", "from"):
        raw_sender = data.get(key)
        if raw_sender is not None and not isinstance(raw_sender, dict):
            return f"{key}: must be a JSON object (got {_type_name(raw_sender)})"
    sender = sender_of(data)
    if sender:
        error = _check_int(sender, "id", "from.id")
        if error:
            return error
        if not isinstance(sender.get("is_bot"), bool):
            return f"from.is_bot: must be a boolean (got {_type_name(sender.get('is_bot'))})"
        username = sender.get("username")
        if username is not None and not isinstance(username, str):
            return f"from.username: must be a string (got {_type_name(username)})"

    for key in ("text", "caption"):
        value = data.get(key)
        if value is not None and not isinstance(value, str):
            return f"{key}: must be a string (got {_type_name(value)})"
    for key in ("entities", "caption_entities"):
        value = data.get(key)
        if value is not None and not isinstance(value, list):
            return f"{key}: must be an array (got {_type_name(value)})"
    rich_message = data.get("rich_message")
    if rich_message is not None:
        if not isinstance(rich_message, dict):
            return (
                f"rich_message: must be a JSON object (got {_type_name(rich_message)})"
            )
        blocks = rich_message.get("blocks")
        if blocks is not None and not isinstance(blocks, list):
            return f"rich_message.blocks: must be an array (got {_type_name(blocks)})"
    return None


def sender_of(data: dict) -> dict:
    """Автор поста: `from_user` (дамп aiogram) или `from` (Bot API); {} — нет."""
    sender = data.get("from_user") or data.get("from") or {}
    return sender if isinstance(sender, dict) else {}


def telegram_link(chat_id: int, message_id: int) -> str:
    """Ссылка на пост канала в том же виде, что пишут /d2/add и publish."""
    return f"https://t.me/c/{str(chat_id).removeprefix('-100')}/{message_id}"


def _same_link(cell, link: str) -> bool:
    """Ячейка TELEGRAM_LINK — та же ссылка поста.

    Ячейку правят руками: сравниваем как сайт (_row_telegram_link в
    routers/decision.py) — без пробелов, query, якоря и хвостового «/».
    """
    normalized = str(cell or "").strip().split("?")[0].split("#")[0].rstrip("/")
    return normalized == link


def created_at(date: int) -> str:
    """Дата поста → CREATED_AT в формате сайта (datetime.now().isoformat())."""
    return datetime.fromtimestamp(date).isoformat()


def created_by(sender: dict) -> str:
    """CREATED_BY: «@username» автора; нет username (анонимный админ) — пусто."""
    username = sender.get("username")
    return f"@{username}" if isinstance(username, str) and username else ""


# --------------------------------------------------------------- Текст


def _rich_text(value) -> str:
    """RichText: строка либо список узлов смешанного абзаца (склейка без
    разделителя, как concat); узел-словарь держит текст в поле `text`."""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "".join(_rich_text(item) for item in value)
    if isinstance(value, dict) and "text" in value:
        return _rich_text(value["text"])
    return ""


def _block_text(block) -> str:
    """Текст блока; вложенные блоки (элементы списка, ячейки) — через строку."""
    if isinstance(block, list):
        return "\n".join(part for part in (_block_text(item) for item in block) if part)
    if not isinstance(block, dict):
        return ""
    if "text" in block:
        return _rich_text(block["text"])
    nested = (
        _block_text(value)
        for key, value in block.items()
        if key != "type" and isinstance(value, (dict, list))
    )
    return "\n".join(part for part in nested if part)


def rich_message_text(rich: dict) -> str:
    """Текст rich-поста (Message.rich_message): блоки через строку, без форматов.

    У rich-поста пусты `text`/`caption` — контент лежит в блоках. Обратного
    конвертера «блоки → HTML редактора» нет, сохраняем хотя бы каждый символ.
    """
    blocks = rich.get("blocks")
    if not isinstance(blocks, list):
        return ""
    return "\n".join(part for part in (_block_text(block) for block in blocks) if part)


def message_text(data: dict) -> str:
    """Весь текст поста: `text`, затем `caption`; rich-пост — текст блоков."""
    text = data.get("text") or data.get("caption")
    if text:
        return text
    rich_message = data.get("rich_message")
    if isinstance(rich_message, dict):
        return rich_message_text(rich_message)
    return ""


def _lines(text: str) -> list[str]:
    return text.replace("\r\n", "\n").replace("\r", "\n").split("\n")


def _first_line(text: str) -> str:
    return next((line for line in _lines(text) if line.strip()), "")


def detect_status(text: str, statuses) -> str:
    """Статус: первая непустая строка начинается с одним из `statuses`.

    После статуса — конец строки, пробел или следующий тег: «✅ #doneish»
    статусом не считается.
    """
    line = _first_line(text).lstrip()
    for status in sorted(statuses, key=len, reverse=True):
        if line.startswith(status) and line[len(status) :][:1] in ("", " ", "\t", "#"):
            return status
    return DEFAULT_STATUS


def detect_reading(text: str, org: str) -> int | None:
    """Чтение из тега первой непустой строки.

    Теги чтений — из конфига орги (`reading_tags`: в МТЛА «#decision» —
    третье чтение), плюс легаси «#third_reading». Теги статуса (#done, #next)
    и посторонние (#technical) чтением не считаются. Нет тега — None."""
    org_obj = next((o for o in orgs_config.ORGS if o.name == org), None)
    for match in _READING_TAG_RE.finditer(_first_line(text)):
        tag = match.group(1).lower()
        reading = org_obj.reading_of_tag(tag) if org_obj else None
        if reading is None:
            reading = _LEGACY_READING_TAGS.get(tag)
        if reading is not None:
            return reading
    return None


def number_floor(next_number: int) -> int:
    """Номера ниже этого не считаются номером вопроса."""
    return max(1, next_number - NUMBER_LOOKBACK)


def number_ceiling(next_number: int) -> int:
    """Номера выше этого не считаются номером вопроса."""
    return next_number + NUMBER_AHEAD_LIMIT


def parse_number(text: str, next_number: int) -> tuple[int | None, str]:
    """(номер, тема) из строки с маркером вопроса в первых непустых строках.

    Число годится только между number_floor и number_ceiling: ряд идёт подряд,
    отставание и опережение бывают небольшими. Тема — остаток
    строки, если пуст — следующая непустая строка (даже за пределами строк
    поиска: предел относится к строке с числом, не к теме).
    Числа нет — (None, "").
    """
    floor, ceiling = number_floor(next_number), number_ceiling(next_number)
    lines = [line for line in _lines(text) if line.strip()]
    for index, line in enumerate(lines[:NUMBER_SCAN_LINES]):
        match = _NUMBER_LINE_RE.match(line)
        if match is None:
            continue
        number = int(match.group(1))
        if not floor <= number <= ceiling:
            continue
        title = match.group(2).strip()
        if not title and index + 1 < len(lines):
            title = lines[index + 1].strip()
        return number, title[:TITLE_MAX_LEN]
    return None, ""


def _fallback_title(text: str, status: str) -> str:
    """Тема без распознанного номера: первая непустая строка кроме строки статуса."""
    lines = [line.strip() for line in _lines(text) if line.strip()]
    if not lines:
        return ""
    if not lines[0].startswith(status):
        return lines[0][:TITLE_MAX_LEN]
    return lines[1][:TITLE_MAX_LEN] if len(lines) > 1 else ""


def normalize_body_html(html_text: str) -> str:
    """BODY в HTML редактора: переносы строки → <br> вне <pre>, одним <p>.

    Голый «\\n» в HTML схлопывается в пробел — без этого строки в редакторе и
    в посте слипнутся. Блочные теги (<pre>, <blockquote>) в <p> не заворачиваем.
    """
    text = html_text.replace("\r\n", "\n").replace("\r", "\n").rstrip()
    if not text:
        return ""
    parts = _PRE_SPLIT_RE.split(text)
    for index in range(0, len(parts), 2):  # чётные — вне <pre>
        parts[index] = parts[index].replace("\n", "<br>")
    body = "".join(parts)
    while body.endswith("<br>"):
        body = body[: -len("<br>")].rstrip()
    if not body:
        return ""
    lowered = body.lower()
    if not any(tag in lowered for tag in _BLOCK_TAGS):
        body = f"<p>{body}</p>"
    return body


def plain_text_body(text: str) -> str:
    """BODY из простого текста: экранирование + те же переносы."""
    return normalize_body_html(html.escape(text, quote=False))


# ---------------------------------------------------------------- План


def _int_or_none(value) -> int | None:
    # Grist отдаёт числа int, float («1.0») или строкой — ячейки правят руками.
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def plan_import(
    *,
    questions: list,
    question_data: list,
    text: str,
    link: str,
    org: str,
    org_readings: int,
    next_number: int,
    statuses,
) -> ImportPlan | ImportIgnored:
    """Решение по посту: новое чтение существующего вопроса, новый вопрос или пропуск.

    Нумерация — решения владельца 2026-11-28: номер с маркером вопроса найден
    → №N (свободен → новый вопрос, занят → новое чтение вопроса №N);
    не найдено → новый вопрос со следующим номером ряда, дальше разбирается
    руками. Задача — облегчить ручной разбор на переходный период, а не строить
    второй способ ввода вопросов.
    """
    # В Grist числовая ячейка может прийти float («348.0») — номер всегда int.
    next_number = int(next_number)
    if any(_same_link(row.get("TELEGRAM_LINK"), link) for row in question_data):
        return ImportIgnored(IGNORED_DUPLICATE_LINK)

    status = detect_status(text, statuses)
    tagged = detect_reading(text, org)
    number, title = parse_number(text, next_number)
    if number is None:
        number, title = next_number, _fallback_title(text, status)

    existing = next(
        (
            question
            for question in questions
            if question.get("id") is not None
            and question.get("ORG") == org
            and _int_or_none(question.get("NUMBER")) == number
        ),
        None,
    )
    if existing is None:
        return ImportPlan(
            action=ACTION_NEW_QUESTION,
            reading=tagged or 1,
            status=status,
            number=number,
            title=title,
        )

    question_id = _int_or_none(existing["id"])
    readings = {
        reading
        for row in question_data
        if _int_or_none(row.get("QUESTION_ID")) == question_id
        and (reading := _int_or_none(row.get("READING"))) is not None
        and reading > 0
    }
    total = org_readings or 1  # 0 = одна строка-пост, одно чтение
    # Тегу верим, только если такое чтение ещё не занято; иначе — первое
    # свободное по порядку (при чтениях подряд это то же, что max+1).
    reading = next(
        (
            candidate
            for candidate in (tagged, *range(1, total + 1))
            if candidate is not None and candidate not in readings
        ),
        None,
    )
    if reading is None:
        return ImportIgnored(IGNORED_NO_FREE_READING)
    # READING вопроса поднимаем до нового чтения; если поднимать нечего —
    # None, чтобы не слать в Grist пустой PATCH (шум в аудите мутаций).
    current_reading = _int_or_none(existing.get("READING")) or 0
    return ImportPlan(
        action=ACTION_NEW_READING,
        reading=reading,
        status=status,
        number=number,
        title=title,
        question_id=existing["id"],
        question_reading=reading if reading > current_reading else None,
    )
