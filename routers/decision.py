import re
from datetime import datetime

from loguru import logger
from quart import (
    Blueprint,
    request,
    render_template,
    flash,
    jsonify,
    session,
    current_app,
    redirect,
    abort,
    Response,
)
from sulguk import SULGUK_PARSE_MODE

import urllib.parse

from other.config_reader import config
from other.cache_tools import AsyncTTLCache
from services.rich_converter import html_to_rich_message
from other.telegram_tools import skynet_bot
from other.grist_tools import DEFAULT_ORG_NAME
from services.transaction_service import TransactionService
from services.d2_history import describe_edit
from services.d2_readings import (
    SOURCE_WEB,
    Actor,
    QuestionOpError,
    can_edit_row,
    can_publish_web,
    create_question,
    next_reading_owner,
    normalize_username,
    open_next_reading,
    parse_clock,
    publish_reading,
    save_reading,
)

blueprint = Blueprint("decision", __name__)


def _d2_base_url() -> str:
    """Origin сайта для абсолютных URL картинок в rich-посте
    (Telegram скачивает /d2/img/<id> сам): request.host текущего запроса."""
    scheme = request.scheme if request else "https"
    host = request.host if request else "eurmtl.me"
    return f"{scheme}://{host}"


D2_PAGE_SIZE = 20
D2_PAGER_WINDOW = 5
D2_ACTIVE_STATUSES = ("❗️ #active", "☑️ #next", "‼️ #control")


@blueprint.app_template_global()
def d2_pager_url(page):
    args = request.args.to_dict(flat=False)
    args["page"] = [str(page)]
    return f"{request.path}?{urllib.parse.urlencode(args, doseq=True)}"


@blueprint.app_template_global()
def d2_pager_pages(page, total_pages):
    window = D2_PAGER_WINDOW
    start = max(1, min(page - window // 2, total_pages - window + 1))
    return range(start, min(start + window - 1, total_pages) + 1)


secretary_ids_cache = AsyncTTLCache(ttl_seconds=60)  # Предвыборка секретарей
# Доверенные лица авторов (D2_DELEGATES): тот же TTL, что у секретарей —
# отзыв доверия вступает в силу в пределах минуты.
delegates_cache = AsyncTTLCache(ttl_seconds=60)


async def _secretaries_by_account() -> dict[str, set[int]]:
    """Секретари по счетам: {адрес счёта: {telegram_id}}.

    В проде берём get_secretaries() (grist_cache), в тест-режиме кеш не
    инициализируется — читаем таблицы EURMTL_secretaries/accounts/users
    напрямую через grist_manager. Результат кешируется на минуту:
    секретарские проверки зовутся несколько раз за запрос.
    """
    from other.grist_tools import get_secretaries, grist_manager, MTLGrist

    cached = await secretary_ids_cache.get("by_account")
    if cached is not None:
        return cached

    if not config.test_mode:
        secretaries = await get_secretaries()
        by_account: dict[str, set[int]] = {
            account: {int(tg) for tg in ids} for account, ids in secretaries.items()
        }
    else:
        secretary_rows = (
            await grist_manager.load_table_data(MTLGrist.EURMTL_secretaries) or []
        )
        account_rows = (
            await grist_manager.load_table_data(MTLGrist.EURMTL_accounts) or []
        )
        user_rows = await grist_manager.load_table_data(MTLGrist.EURMTL_users) or []

        account_by_id = {a["id"]: a.get("account") for a in account_rows if a.get("id")}
        user_tg_by_id = {
            u["id"]: u.get("telegram_id") for u in user_rows if u.get("id")
        }
        by_account = {}
        for record in secretary_rows:
            account = account_by_id.get(record.get("account"))
            if not account:
                continue
            telegram_ids = by_account.setdefault(account, set())
            for user_id in record.get("users") or []:
                tg_id = user_tg_by_id.get(user_id)
                if tg_id:
                    telegram_ids.add(int(tg_id))

    await secretary_ids_cache.set("by_account", by_account)
    return by_account


async def _org_secretary_addresses(org: str) -> set[int]:
    """Telegram_id секретарей счёта MAIN_ADDRESS организации org."""
    from other import orgs_config

    main_address = next(
        (o.main_address for o in orgs_config.ORGS if o.name == org), None
    )
    if not main_address:
        return set()
    by_account = await _secretaries_by_account()
    return by_account.get(main_address, set())


def _org_readings(org: str) -> int:
    """Число чтений орги (0 = чтений нет, один вопрос-пост)."""
    from other import orgs_config

    return next((o.readings for o in orgs_config.ORGS if o.name == org), 0)


async def _is_org_secretary(org: str) -> bool:
    """Текущий пользователь (по userdata.id) — секретарь счёта MAIN_ADDRESS орги."""
    # Через безопасный хелпер: битая сессия с нечисловым id не должна
    # ронять страницу с ValueError int().
    user_id = await _session_user_telegram_id()
    if user_id is None:
        return False
    return user_id in await _org_secretary_addresses(org)


async def _delegates_by_org_owner() -> dict[tuple[str, str], set[int]]:
    """Активные пары доверия: {(ORG, OWNER): {telegram_id доверенных}}.

    OWNER — @username автора в том же виде, что CREATED_BY (без '@', lower).
    Строка с ACTIVE=False — отозванное доверие — не считается. Таблицу в
    Grist создаёт владелец; пока её нет или она не читается — пусто, никому
    никаких прав не добавляется (решение владельца 2026-12-30: доверенное
    лицо имеет права автора на его вопросах, внутри одной орги).
    """
    from other.grist_tools import grist_manager, MTLGrist

    cached = await delegates_cache.get("pairs")
    if cached is not None:
        return cached
    pairs: dict[tuple[str, str], set[int]] = {}
    for record in await grist_manager.load_table_data(MTLGrist.D2_DELEGATES) or []:
        owner = normalize_username(record.get("OWNER"))
        try:
            tg_id = int(record.get("DELEGATE"))
        except (TypeError, ValueError):
            continue
        if record.get("ACTIVE") is False or not owner or tg_id <= 0:
            continue
        pairs.setdefault((str(record.get("ORG") or ""), owner), set()).add(tg_id)
    await delegates_cache.set("pairs", pairs)
    return pairs


async def _is_org_secretary_id(org: str, tg_id: int | None) -> bool:
    """Секретарь счёта MAIN_ADDRESS орги — по telegram_id, без сессии (MCP)."""
    return tg_id is not None and tg_id in await _org_secretary_addresses(org)


async def _is_delegate(org: str, row: dict | None, tg_id: int | None) -> bool:
    """Доверенное лицо автора строки в этой орге (активная пара D2_DELEGATES)."""
    owner = normalize_username((row or {}).get("CREATED_BY"))
    if not owner or tg_id is None:
        return False
    return tg_id in (await _delegates_by_org_owner()).get((org, owner), set())


async def _row_rights(
    org: str, row: dict | None, tg_id: int | None
) -> tuple[bool, bool]:
    """Права действующего на строку чтения: (секретарь орги, доверенное лицо
    автора). Одно место для веба (сессия) и MCP (владелец токена); сами
    предикаты — services/d2_readings."""
    return (
        await _is_org_secretary_id(org, tg_id),
        await _is_delegate(org, row, tg_id),
    )


async def _session_row_rights(org: str, row: dict | None) -> tuple[bool, bool]:
    """_row_rights для текущей сессии."""
    return await _row_rights(org, row, await _session_user_telegram_id())


async def _d2_edit_allowed(org: str) -> bool:
    """Гейт правок d2 (решение владельца): секретарь орги ИЛИ подписант
    её MAIN_ADDRESS."""
    if not org:
        return False
    if await _is_org_secretary(org):
        return True
    user_telegram_id = await _session_user_telegram_id()
    if user_telegram_id is None:
        return False
    from other.grist_tools import user_org_names

    return org in await user_org_names(user_telegram_id)


async def _identity_orgs(tg_id: int) -> set:
    """Орги, видимые человеку по tg_id: подписант MAIN_ADDRESS или секретарь.
    Тот же предикат, что _d2_edit_allowed (там — по сессии); нужен там, где
    сессии нет: видимость токена в MCP и список орг на /token."""
    from other import orgs_config
    from other.grist_tools import user_org_names

    visible = set(await user_org_names(tg_id))
    for org in orgs_config.ORGS:
        if org.name in visible or not org.main_address:
            continue
        if tg_id in await _org_secretary_addresses(org.name):
            visible.add(org.name)
    return visible


async def _session_user_telegram_id() -> int | None:
    """Telegram_id текущего пользователя из сессии (userdata.id)."""
    userdata = session.get("userdata")
    if not isinstance(userdata, dict):
        # Повреждённая сессия (не dict) — как аноним.
        return None
    user_id = userdata.get("id")
    if user_id in (None, ""):
        return None
    try:
        uid = int(user_id)
        # Telegram id строго положительные: 0/отрицательное — битая
        # сессия, считаем анонимом.
        return uid if uid > 0 else None
    except (TypeError, ValueError):
        return None


def _session_username() -> str:
    """Username текущего пользователя из сессии (без @, пробелов, lower)."""
    userdata = session.get("userdata")
    if not isinstance(userdata, dict):
        return ""
    username = userdata.get("username") or ""
    return str(username).strip().lstrip("@").strip().lower()


async def _session_actor() -> Actor:
    """Кто делает операцию в вебе: сессия (права и подпись CREATED_BY/EDITED_BY)."""
    return Actor(
        tg_id=(await _session_user_telegram_id()) or 0,
        username=_session_username(),
        source=SOURCE_WEB,
    )


async def _user_visible_orgs() -> set:
    """Организации, видимые текущему пользователю.

    Видимость = подписант MAIN_ADDRESS (user_org_names) ИЛИ секретарь счёта
    этой орги (EURMTL_secretaries на MAIN_ADDRESS). Секретарство одной орги
    само по себе другие орги не открывает (решение владельца, 2026-10-09).
    Неопознанный пользователь не видит ничего.
    """
    from other import orgs_config
    from other.grist_tools import user_org_names

    user_telegram_id = await _session_user_telegram_id()
    if user_telegram_id is None:
        return set()

    visible = await user_org_names(user_telegram_id)

    for org in orgs_config.ORGS:
        if org.name in visible or not org.main_address:
            continue
        if user_telegram_id in await _org_secretary_addresses(org.name):
            visible.add(org.name)
    return visible


async def _org_visible(org_name: str) -> bool:
    """Видна ли организация текущему пользователю."""
    if not org_name:
        return False
    visible_orgs = await _user_visible_orgs()
    return org_name in visible_orgs


# Открытые чтения: для них список показывает ход подписания транзакций.
D2_OPEN_STATUSES = ("❗️ #active", "‼️ #control")

statuses = (
    "❗️ #active",
    "☑️ #next",
    "✅ #done",
    "🔂 #resign",
    "‼️ #control",
    "🔇 #canceled",
)

if config.test_mode:
    chat_ids = (0, 1837984392, 1837984392, 1837984392)  # -100 test
else:
    chat_ids = (0, 1863399780, 1652080456, 1649743884)  # -100


async def resolve_channel(org_name: str | None, reading: int) -> str | None:
    """Канал публикации чтения N: из orgs_config, fallback — хардкод фонда."""
    from other.grist_tools import resolve_org_channel

    channel = resolve_org_channel(org_name, reading)
    if channel is not None:
        return channel
    if 1 <= reading <= 3:
        return str(chat_ids[reading])
    return None


def _reading_links_lines(links_url, reading: int = 0) -> list[str]:
    """HTML-ссылки чтений для подвала поста: БЕЗ чтения самого поста
    (self-link исключён — «мы же там находимся», решение владельца
    2026-11-04); пусто — [] (строки чтений в подвале не будет)."""
    return [
        f'<a href="{link[0]}">{label}</a>'
        for i, (label, link) in enumerate(
            zip(("Первое чтение", "Второе чтение", "Третье чтение"), links_url)
        )
        if link and i != reading - 1
    ]


# Хештеги поста (решение владельца 2026-11-28): свободный набор, хранится
# в D2_QUESTION_DATA.TAGS строкой «#technical #membership», в посте — конец
# строки статуса после тега чтения. Подсказки формы — теги вопросов текущей
# орги из Grist, без хардкода.
TAG_MAX_COUNT = 5
TAG_MAX_LEN = 32  # символов после «#»
TAG_HINTS_MAX = 30
_TAG_RE = re.compile(r"#\w+", re.UNICODE)  # буквы (любые), цифры, «_»


class TagError(ValueError):
    """Недопустимый тег: в сообщении — сам токен (для флеша)."""


def parse_tags(raw: str) -> list[str]:
    """Строку формы → список тегов: «#technical membership» →
    ['#technical', '#membership']. «#» добавляется, дубликаты убираются,
    порядок сохраняется. TagError — недопустимый токен, слишком длинный
    тег или тегов больше TAG_MAX_COUNT."""
    tags: list[str] = []
    for token in (raw or "").split():
        tag = token if token.startswith("#") else "#" + token
        if not _TAG_RE.fullmatch(tag) or len(tag) - 1 > TAG_MAX_LEN:
            raise TagError(token)
        if tag not in tags:
            tags.append(tag)
        if len(tags) > TAG_MAX_COUNT:
            raise TagError(token)
    return tags


def tags_cell(tags: list[str]) -> str:
    """Значение колонки TAGS по списку тегов."""
    return " ".join(tags)


def tags_from_cell(value) -> list[str]:
    """Список тегов из ячейки TAGS (рукописные значения не теряем, но
    мусор вида «##» или «#a b» отсеиваем — в пост оно не попадёт)."""
    return [tag for tag in str(value or "").split() if _TAG_RE.fullmatch(tag)]


async def _org_tag_hints(org: str) -> list[str]:
    """Подсказки поля «Хештеги»: различные TAGS чтений вопросов орги — по
    частоте, затем по алфавиту, до TAG_HINTS_MAX. Теги захваченных из канала
    постов не входят (их TAGS пуст)."""
    questions, question_data, _ = await _load_question_tables()
    org_question_ids = {
        q["id"] for q in questions if (q.get("ORG") or DEFAULT_ORG_NAME) == org
    }
    counts: dict[str, int] = {}
    for row in question_data:
        if row.get("QUESTION_ID") not in org_question_ids:
            continue
        for tag in tags_from_cell(row.get("TAGS")):
            counts[tag] = counts.get(tag, 0) + 1
    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    return [tag for tag, _ in ranked[:TAG_HINTS_MAX]]


def _tags_text(tags) -> str:
    """Хвост строки статуса: « #technical #membership» либо пусто."""
    return (" " + " ".join(tags)) if tags else ""


def get_full_text(
    status, start_text, links_url, uuid_url, username, reading=0, tags=()
):
    """Legacy-текст поста (sendMessage+SULGUK). reading — номер чтения
    поста: ссылка на само чтение в подвал не выводится, ссылки остальных
    — одной строкой через « | »; ссылок нет — строки чтений нет вовсе.
    tags — в конец строки статуса."""
    full_text = [
        status + _tags_text(tags),
        start_text.replace("<p><br></p>", ""),
        "---",
    ]

    reading_links = _reading_links_lines(links_url, reading)
    if reading_links:
        full_text.append(" | ".join(reading_links))

    full_text.append("-")
    full_text.append(
        f'<a href="http://eurmtl.me/d/{uuid_url}">Открыть на eurmtl.me</a>'
    )
    full_text.append(f"Added by {username}")
    return "<br>".join(full_text)


D2_RICH_ENABLED = True  # kill-switch пилота rich-постов


# uuid-заглушка предпросмотра нового вопроса/чтения: реальный uuid появится
# при публикации, а строка «Открыть на eurmtl.me» в посте будет уже сейчас.
PREVIEW_UUID_PLACEHOLDER = "0" * 32


def _d2_post_html(
    status: str,
    inquiry: str,
    org: str = "",
    reading: int = 1,
    links_url=((), (), ()),
    uuid_url: str = "",
    username: str = "",
    tags=(),
) -> str:
    """HTML поста в том виде, в каком он уйдёт в Telegram. Единственный
    источник шапки, тела и подвала: публикация (_d2_rich_blocks, legacy
    get_full_text рядом) и предпросмотр (/d2/preview) собирают пост только
    здесь. Первая строка — статус: "suffix" (PFM и др.) просто статус,
    "prefix" (MTLA/RELY) — "<статус> #<тег чтения>" (управляющая штука,
    решение владельца 2026-11-04); тег — из orgs_config (`reading_tags`):
    в МТЛА и RELY третье чтение — #decision. Затем хештеги поста (tags,
    колонка TAGS): в конец строки статуса. Дальше — BODY строго как в редакторе
    (1:1, никаких авто-добавлений текста), затем подвал: ссылки чтений
    ОДНОЙ строкой через « | » (без ссылки на само чтение поста — «мы же там
    находимся», решение владельца 2026-11-04; ссылок нет — строки нет),
    Открыть на eurmtl.me, Added by."""
    from other import orgs_config

    org_obj = next((o for o in orgs_config.ORGS if o.name == org), None)
    if org_obj and org_obj.hash_position == "prefix":
        tag = org_obj.reading_tag(reading)
        html = f"<p><b>{status} #{tag}{_tags_text(tags)}</b></p>{inquiry}"
    else:
        html = f"<p><b>{status}{_tags_text(tags)}</b></p>{inquiry}"
    html += "<p>---</p>"
    reading_links = _reading_links_lines(links_url, reading)
    if reading_links:
        html += "<p>" + " | ".join(reading_links) + "</p>"
    html += "<p>-</p>"
    if uuid_url:
        # /d/<uuid> — целевой URL навсегда: после cutover'а (вырезание d1)
        # этот роут станет d2-механизмом, посты править не придётся.
        # «Открыть», не «Edit»: по ссылке приходят и читатели-анонимы
        # (read-only просмотр, решение владельца 2026-11-05).
        html += (
            f'<p><a href="{_d2_base_url()}/d/{uuid_url}">Открыть на eurmtl.me</a></p>'
        )
    if username:
        html += f"<p>Added by {username}</p>"
    return html


def _d2_rich_blocks(
    status: str,
    inquiry: str,
    org: str = "",
    reading: int = 1,
    links_url=((), (), ()),
    uuid_url: str = "",
    username: str = "",
    tags=(),
):
    """Блоки InputRichMessage из HTML поста (_d2_post_html).
    None — конвертация не удалась (фолбэк sendMessage+SULGUK)."""
    if not D2_RICH_ENABLED:
        return None
    html = _d2_post_html(
        status,
        inquiry,
        org=org,
        reading=reading,
        links_url=links_url,
        uuid_url=uuid_url,
        username=username,
        tags=tags,
    )
    try:
        blocks = html_to_rich_message(html, _d2_base_url())["blocks"]
    except Exception as e:
        logger.warning(f"D2 rich convert failed, fallback to sulguk: {e}")
        return None
    if not blocks:
        logger.warning("D2 rich convert produced no blocks, fallback to sulguk")
        return None
    return blocks


async def _d2_send_rich(
    channel: str,
    status: str,
    inquiry: str,
    org: str = "",
    reading: int = 1,
    question_number=None,
    links_url=((), (), ()),
    uuid_url: str = "",
    username: str = "",
    tags=(),
):
    """sendRichMessage в канал. Возвращает message_id или None (ошибка уже
    залогирована warning'ом — вызывающий решает про фолбэк)."""
    blocks = _d2_rich_blocks(
        status,
        inquiry,
        org,
        reading,
        links_url=links_url,
        uuid_url=uuid_url,
        username=username,
        tags=tags,
    )
    if blocks is None:
        return None
    try:
        msg = await skynet_bot.send_rich_message(
            chat_id=int(f"-100{channel}"),
            rich_message={"blocks": blocks},
        )
        logger.info(
            f"D2 TG rich OK: chat=-100{channel} message_id={msg.message_id} "
            f"[{org}] №{question_number} r{reading} status={status!r}"
        )
        return msg.message_id
    except Exception as e:
        logger.warning(
            f"D2 TG rich FAIL: chat=-100{channel} [{org}] №{question_number} "
            f"r{reading}: {e}"
        )
        return None


async def _d2_edit_rich(
    channel: str,
    message_id,
    status: str,
    inquiry: str,
    org: str = "",
    reading: int = 1,
    question_number=None,
    links_url=((), (), ()),
    uuid_url: str = "",
    username: str = "",
    tags=(),
) -> bool:
    """editMessageText(rich_message=...) опубликованного поста. message_id
    передаётся строкой как есть (из TELEGRAM_LINK), приводим к int.
    False — не получилось (включая «старый пост был не rich»): вызывающий
    републикует или падает в фолбэк."""
    blocks = _d2_rich_blocks(
        status,
        inquiry,
        org,
        reading,
        links_url=links_url,
        uuid_url=uuid_url,
        username=username,
        tags=tags,
    )
    if blocks is None:
        return False
    try:
        await skynet_bot.edit_message_text(
            chat_id=int(f"-100{channel}"),
            message_id=int(message_id),
            rich_message={"blocks": blocks},
        )
        logger.info(
            f"D2 TG edit OK: chat=-100{channel} message_id={message_id} "
            f"[{org}] №{question_number} r{reading}"
        )
        return True
    except Exception as e:
        logger.warning(
            f"D2 TG edit FAIL: chat=-100{channel} message_id={message_id} "
            f"[{org}] №{question_number} r{reading}: {e}"
        )
        return False


async def _d2_send_legacy(channel: str, text: str):
    """Старый путь: sendMessage + SULGUK. Возвращает message_id или None."""
    try:
        msg = await skynet_bot.send_message(
            chat_id=int(f"-100{channel}"),
            text=text,
            parse_mode=SULGUK_PARSE_MODE,
            disable_web_page_preview=True,
        )
        logger.info(f"D2 TG legacy OK: chat=-100{channel} message_id={msg.message_id}")
        return msg.message_id
    except Exception as e:
        logger.warning(f"D2 TG legacy FAIL: chat=-100{channel}: {e}")
        return None


@blueprint.route("/decision", methods=("GET", "POST"))
@blueprint.route("/d", methods=("GET", "POST"))
async def cmd_add_decision():
    """Cutover (решение владельца 2026-10-11): создание вопроса — d2.
    GET: на фрагмент-форму d2 (воркспейс выберет/сохранится). POST: старая
    d1-форма больше не поддерживается — на фрагмент-форму."""
    return redirect("/d2/fragment/new")


def _org_next_number(questions: list, org: str) -> int:
    """Следующий номер вопроса: max(NUMBER)+1 внутри орги (per-org нумерация
    с 1 — решение владельца 2026-10-09), номера разных орг независимы."""
    numbers = [
        q.get("NUMBER")
        for q in questions
        if (q.get("ORG") or DEFAULT_ORG_NAME) == org and q.get("NUMBER") is not None
    ]
    return max(numbers, default=0) + 1


@blueprint.route("/d2", methods=("GET",), strict_slashes=False)
async def cmd_d2_index():
    session_org = await _d2_session_org()
    if session_org:
        return redirect("/d2/fragment/edit?status=active")

    visible = await _user_visible_orgs()
    return await render_template(
        "d2_workspace.html",
        org_names=sorted(visible),
        no_orgs=not visible,
    )


async def _d2_session_org() -> str | None:
    """Текущий воркспейс из сессии; None, если не выбран или невалиден."""
    org = (session.get("d2_org") or "").strip()
    if org and await _org_visible(org):
        return org
    return None


async def _d2_workspace_context() -> dict:
    """render-контекст шапки: текущая орга + видимые для переключателя."""
    return {
        "org": await _d2_session_org(),
        "org_names": await _org_names(),
    }


@blueprint.route("/d2/workspace", methods=("POST",))
async def cmd_d2_workspace():
    form_data = await request.form
    org = (form_data.get("org") or "").strip()
    if await _org_visible(org):
        session["d2_org"] = org
        return redirect("/d2/fragment/edit?status=active")
    await flash("Такая организация вам недоступна.")
    return redirect("/d2")


@blueprint.route("/d2/delegates", methods=("GET", "POST"))
async def cmd_d2_delegates():
    """«Кому доверяю править мои вопросы» в воркспейсе (решение владельца
    2026-12-30). Доверие — внутри одной орги (колонка ORG), действует на все
    вопросы автора; доверенному — права автора. Список — подписанты текущей
    орги, кроме себя. Отзыв — ACTIVE=False в строке пары (строка не удаляется:
    повторное доверие поднимает её обратно)."""
    from other.grist_tools import grist_manager, MTLGrist, org_signer_users

    org = await _d2_session_org()
    if not org:
        await flash("Сначала выберите организацию (воркспейс).")
        return redirect("/d2")
    owner = normalize_username(_session_username())
    if not owner:
        # Пользователей без Telegram-username в совете не бывает (решение
        # 2026-11-28) — но пустого владельца пары в таблицу не пишем.
        await flash(
            "У вашего профиля нет имени пользователя Telegram — доверить правку нельзя."
        )
        return redirect("/d2")
    own_tg = await _session_user_telegram_id()
    signers = await org_signer_users(org)
    signer_ids = {p["telegram_id"] for p in signers}

    if request.method == "POST":
        form_data = await request.form
        if form_data.get("org") != org:
            await flash(
                "Организация изменилась. Права не сохранены. Проверьте выбранную организацию."
            )
            return redirect("/d2/delegates")
        wanted = {int(v) for v in form_data.getlist("delegate") if str(v).isdigit()}
        # Доверить можно только подписанту этой орги: ручной POST с чужим id
        # ничего не даёт (гейт орги всё равно закроет), но и мусора не пишем.
        wanted &= signer_ids
        # Таблица читается без кеша: страница — источник изменений.
        mine: dict[int, dict] = {}
        for record in await grist_manager.load_table_data(MTLGrist.D2_DELEGATES) or []:
            if (
                record.get("ORG") != org
                or normalize_username(record.get("OWNER")) != owner
            ):
                continue
            try:
                mine[int(record.get("DELEGATE"))] = record
            except (TypeError, ValueError):
                continue
        to_add = sorted(wanted - set(mine))
        to_raise = sorted(
            t for t in wanted & set(mine) if mine[t].get("ACTIVE") is False
        )
        to_revoke = sorted(
            t for t in set(mine) - wanted if mine[t].get("ACTIVE") is not False
        )
        try:
            if to_add:
                await grist_manager.post_data(
                    MTLGrist.D2_DELEGATES,
                    {
                        "records": [
                            {
                                "fields": {
                                    "ORG": org,
                                    "OWNER": "@" + owner,
                                    "DELEGATE": tg_id,
                                    "ACTIVE": True,
                                }
                            }
                            for tg_id in to_add
                        ]
                    },
                )
            if to_raise or to_revoke:
                await grist_manager.patch_data(
                    MTLGrist.D2_DELEGATES,
                    {
                        "records": [
                            {"id": mine[t]["id"], "fields": {"ACTIVE": True}}
                            for t in to_raise
                        ]
                        + [
                            {"id": mine[t]["id"], "fields": {"ACTIVE": False}}
                            for t in to_revoke
                        ]
                    },
                )
        except Exception as e:
            # Grist недоступен / таблицы нет: честный отказ, права не меняются.
            logger.warning(f"D2 delegates save error [{org}] by @{owner}: {e}")
            await flash(
                "Не удалось сохранить доверенных — ошибка Grist. Попробуйте ещё раз."
            )
            return redirect("/d2/delegates")
        _d2_invalidate_cache()
        await flash("Доверенные сохранены.", "good")
        return redirect("/d2/delegates")

    delegates = (await _delegates_by_org_owner()).get((org, owner), set())
    people = [
        {**p, "checked": p["telegram_id"] in delegates}
        for p in signers
        if p["telegram_id"] != own_tg
    ]
    return await render_template(
        "d2_delegates.html",
        people=sorted(people, key=lambda person: not person["checked"]),
        selected_count=sum(p["checked"] for p in people),
        d2_hide_delegates_link=True,
        **await _d2_workspace_context(),
    )


question_tables_cache = AsyncTTLCache(ttl_seconds=5)


async def _load_question_tables():
    """Возвращает (questions, question_data, templates) из Grist.

    Кеш 5 секунд: один пользовательский проход (список → вопрос → сохранение)
    не дёргает Grist по несколько раз. После записи сбрасывается
    (_d2_invalidate_cache), свои правки видны сразу.
    """
    cached = await question_tables_cache.get("tables")
    if cached is not None:
        return cached
    from other.grist_tools import grist_manager, MTLGrist

    tables = (
        await grist_manager.load_table_data(MTLGrist.QUESTIONS) or [],
        await grist_manager.load_table_data(MTLGrist.QUESTION_DATA) or [],
        await grist_manager.load_table_data(MTLGrist.QUESTION_TEMPLATES) or [],
    )
    await question_tables_cache.set("tables", tables)
    return tables


def _d2_invalidate_cache() -> None:
    """Сброс кеша после записи в D2_* таблицы."""
    question_tables_cache.cache.clear()
    delegates_cache.cache.clear()


def _readings_int(row) -> int | None:
    try:
        val = (row or {}).get("READING")
        # Grist числовые отдаёт и float'ами/строковыми float («1.0»):
        # int("1.0") бросил бы ValueError и чтение пропало из nav;
        # inf → OverflowError тоже ловим.
        return int(float(val)) if val is not None else None
    except (AttributeError, TypeError, ValueError, OverflowError):
        return None


async def _find_question_row(question_uuid: str):
    """Ищет строку QUESTION_DATA по UUID, возвращает (data_row, question)."""
    questions, question_data, _ = await _load_question_tables()
    row = next((r for r in question_data if r.get("UUID") == question_uuid), None)
    if row is None:
        return None, None
    question = next(
        (q for q in questions if q.get("id") == row.get("QUESTION_ID")), None
    )
    return row, question


def _is_telegram_link(link: str | None) -> bool:
    """Валидная ссылка на ПОСТ Telegram: whitelist схемы + числовой id
    сообщения в конце. Ссылка на сам канал (…/c/<chat_id>, 5 частей)
    постом не считается — иначе message_id = chat_id;
    «https://t.me/draft» без id ломает edit и кнопку."""
    if not link:
        return False
    # Валидатор автономен: сам отсекает query/якорь.
    link = str(link).strip().split("?")[0].split("#")[0].rstrip("/")
    if not link.lower().startswith(("https://t.me/", "https://telegram.me/")):
        return False
    parts = link.rstrip("/").split("/")
    if len(parts) < 5 or not parts[-1].isdigit():
        return False
    if parts[3].lower() == "c" and len(parts) < 6:
        return False
    return True


def _row_telegram_link(row) -> str:
    """Нормализованный TELEGRAM_LINK строки QUESTION_DATA: без пробелов
    и без query/якоря («…/11?single» из альбомов) — они не нужны ни
    кнопке, ни message_id. Пустая строка — черновик (в Grist ячейки
    правят руками, пробел при очистке — обычное дело): единый
    strip-предикат."""
    link = str((row or {}).get("TELEGRAM_LINK") or "").strip()
    return link.split("?")[0].split("#")[0].rstrip("/")


def _row_is_published(row) -> bool:
    """Чтение опубликовано: есть ВАЛИДНАЯ t.me-ссылка. Опечатка в ячейке
    (t.me/... без схемы, «draft») = черновик, а не «зависшее» состояние
    без кнопки канала и без кнопки «Опубликовать»."""
    return _is_telegram_link(_row_telegram_link(row))


def _question_links(question_id: int, question_data: list) -> tuple:
    """TELEGRAM_LINK'и всех чтений вопроса: (first, second, third).
    Только валидные t.me-ссылки — whitelist как в d2_public: ячейку
    правят руками, javascript:/фишинг-URL на публичной странице
    недопустимы."""
    links = [None, None, None]
    for row in question_data:
        if row.get("QUESTION_ID") != question_id:
            continue
        reading = _readings_int(row)
        if reading and 1 <= reading <= 3 and _row_is_published(row):
            links[reading - 1] = (_row_telegram_link(row),)
    return tuple(links)


async def _org_names() -> list[str]:
    """Имена организаций, видимых текущему пользователю (для переключателя
    воркспейса в шапке)."""
    return sorted(await _user_visible_orgs())


async def _d2_not_found(method: str):
    """404 для /d2/<uuid>: несуществующий и чужой вопрос неотличимы.
    GET — страница с шапкой сайта и дорогой назад (голая строка была
    тупиком); POST — как раньше, текст (его читает только форма)."""
    if method == "GET":
        return await render_template(
            "d2_not_found.html", **await _d2_workspace_context()
        ), 404
    return "Decision not exist =(", 404


@blueprint.route("/d2/<question_uuid>", methods=("GET", "POST"))
async def cmd_d2_show(question_uuid):
    # Read-only по ссылке (решение владельца 2026-11-05, вариант B):
    # аноним с неугадываемой ссылкой (uuid 32-hex, из поста канала) читает
    # вопрос без кнопок правки; несуществующие uuid не палим — тот же 404.
    # Залогиненные: прежние гейты — чужая орга как несуществующая.
    # Аноним = нет валидного telegram id (userdata {} после прерванного
    # OAuth — тоже аноним).
    anon = await _session_user_telegram_id() is None
    data_row, question = await _find_question_row(question_uuid)
    if data_row is None or question is None:
        return await _d2_not_found(request.method)
    org = question.get("ORG") or DEFAULT_ORG_NAME
    if not anon and not await _org_visible(org):
        # Чужая организация — как несуществующая, существование не палить.
        return await _d2_not_found(request.method)
    readonly_view = anon
    # return_to после всех гейтов и только для GET: битая/чужая ссылка не
    # должна подменять точку возврата после логина.
    if request.method == "GET":
        session["return_to"] = request.url

    questions, question_data, _ = await _load_question_tables()
    links_url = _question_links(question["id"], question_data)
    # Все чтения вопроса для навигации на экране: [(reading, uuid), ...].
    # Анониму чужие черновики в навигации не светим:
    # только опубликованные + текущее чтение, по прямой ссылке он пришёл.
    readings_nav = sorted(
        (
            reading,
            r.get("UUID") or "",
            not _row_is_published(r),  # is_draft
        )
        for r in question_data
        if r.get("QUESTION_ID") == question["id"]
        and (reading := _readings_int(r)) is not None
        and reading > 0
        and (
            not readonly_view or _row_is_published(r) or r.get("UUID") == question_uuid
        )
    )

    question_number = question.get("NUMBER")
    short_subject = question.get("TITLE") or ""
    inquiry = data_row.get("BODY") or ""
    reading = _readings_int(data_row) or 1
    status = data_row.get("STATUS") or ""

    # Право правки — явный предикат (не шорткат от anon): абстракция
    # прав доступа не должна зависеть от видимости орги. Мутации — автору
    # строки, секретарю орги (решение владельца 2026-12-01) и доверенному
    # лицу автора в этой орге (2026-12-30): предикат
    # services.d2_readings.can_edit_row.
    is_secretary, is_delegate = await _session_row_rights(org, data_row)
    user_weight = (
        1
        if not anon
        and can_edit_row(
            is_secretary=is_secretary,
            row=data_row,
            username=_session_username(),
            is_delegate=is_delegate,
        )
        else 0
    )
    if request.method == "POST":
        if user_weight < 1:
            # Чужой вопрос — как несуществующий: POST не должен отвечать 200.
            return "Decision not exist =(", 404
        form_data = await request.form
        short_subject = form_data["short_subject"]
        inquiry = form_data["inquiry"]
        status = form_data["status"]
        new_reading = int(form_data.get("reading", reading))
        # Чекбокс «новое чтение как черновик»: строка создаётся без
        # публикации, автостатус прошлого не трогается (решение
        # владельца 2026-10-11: #next — только при публикации).
        as_draft = form_data.get("as_draft") == "on"
        try:
            tags = parse_tags(form_data.get("tags", ""))
        except TagError as e:
            await flash(
                f"Хештег «{e}» не подходит: буквы, цифры и «_», "
                f"до {TAG_MAX_LEN} символов, до {TAG_MAX_COUNT} тегов."
            )
            return redirect(f"/d2/{question_uuid}")
        actor = await _session_actor()
        if new_reading == reading:
            # Черновик в положении «Публикация в Telegram» (переключатель
            # формы): сохранить правки и опубликовать сохранённое — одной
            # кнопкой, без потери несохранённого текста (решение владельца
            # 2026-12-16).
            publish_now = form_data.get("publish") == "on" and not _row_is_published(
                data_row
            )
            if publish_now and not can_publish_web(
                is_secretary=is_secretary,
                row=data_row,
                username=_session_username(),
                is_delegate=is_delegate,
            ):
                await flash(
                    "Публиковать могут только секретари (автор и его доверенные — свой черновик)."
                )
                return redirect(f"/d2/{question_uuid}")
            # Правка того же чтения: Grist + правка поста в TG (сервис).
            result = await save_reading(
                data_row,
                question,
                body=inquiry,
                status=status,
                tags=tags,
                title=short_subject,
                actor=actor,
            )
            if publish_now:
                # Строка перечитывается: публикация берёт текст из Grist.
                saved_row, saved_question = await _find_question_row(question_uuid)
                return await _publish_row(
                    question_uuid, saved_row, saved_question, actor
                )
            if result.telegram_updated is False:
                await flash("Вопрос сохранён, но правка в Telegram не прошла.")
            await flash("Вопрос успешно обновлён.", "good")
            return redirect(f"/d2/{question_uuid}")
        # Смена чтения (перенос): сервис публикует новое чтение и переводит
        # прошлое в #next — сначала новый пост, потом правка старого
        # (порядок определил владелец 2026-10-10).
        try:
            result = await open_next_reading(
                data_row,
                question,
                body=inquiry,
                status=status,
                tags=tags,
                title=short_subject,
                reading=new_reading,
                as_draft=as_draft,
                actor=actor,
                # Доверенное лицо открывает чтение на авторе вопроса.
                owner=next_reading_owner(data_row, _session_username(), is_delegate),
            )
        except QuestionOpError as e:
            if e.code == "reading_exists":
                await flash(
                    "Такое чтение уже существует, редактировать надо по ссылке из него"
                )
            elif e.code == "reading_range":
                await flash(f"Чтение должно быть от 1 до {e.details['max']}.")
            elif e.code == "channel_missing":
                await flash("Канал Telegram для этой организации и чтения не настроен.")
            else:
                raise
            return redirect(f"/d2/{question_uuid}")
        if (
            not as_draft
            and result.previous is not None
            and not result.previous_post_updated
        ):
            await flash(
                "Чтение переключено, но статус в старом посте Telegram "
                "обновить не удалось."
            )
        if as_draft and result.reused:
            await flash(f"Черновик чтения {new_reading} обновлён.", "good")
        elif as_draft:
            await flash(
                f"Чтение {new_reading} сохранено как черновик "
                f"(без публикации, прошлый статус не менялся).",
                "good",
            )
        elif result.message_id is None:
            await flash("Чтение создано, но публикация в Telegram не прошла.")
        await flash("Вопрос успешно обновлён.", "good")
        return redirect(f"/d2/{result.uuid}")

    statuses_list = [
        (status_, "selected" if status_ == status else "") for status_ in statuses
    ]
    readings_total = _org_readings(org)
    is_draft = not _row_is_published(data_row)
    # Републикация опубликованного чтения (правка поста на месте) — секретарю:
    # у автора этого права нет, у его доверенного лица — тоже.
    can_republish = (
        not readonly_view
        and not is_draft
        and can_publish_web(
            is_secretary=is_secretary,
            row=data_row,
            username=_session_username(),
            is_delegate=is_delegate,
        )
    )
    # Транзакции чтения — справочно в редакторе; у черновика без привязок —
    # последнего опубликованного чтения этого вопроса.
    transactions: list[dict] = []
    transactions_note = ""
    if not readonly_view:
        async with current_app.db_pool() as db_session:
            service = TransactionService(db_session)
            user_id = int(session.get("userdata", {}).get("id", 0))
            transactions = await service.reading_transactions([question_uuid], user_id)
            transactions = transactions.get(question_uuid, [])
            if not transactions:
                previous = [
                    (r, u)
                    for r, u, draft in readings_nav
                    if u and not draft and r < reading
                ]
                if previous:
                    prev_reading, prev_uuid = max(previous)
                    found = await service.reading_transactions([prev_uuid], user_id)
                    transactions = found.get(prev_uuid, [])
                    if transactions:
                        transactions_note = f"С прошлого чтения (№{prev_reading})"
    workspace_ctx = {} if readonly_view else await _d2_workspace_context()
    return await render_template(
        "d2_question.html",
        can_republish=can_republish,
        transactions=transactions,
        transactions_note=transactions_note,
        question_number=question_number,
        row_uuid=question_uuid,
        statuses=statuses_list,
        user_weight=user_weight,
        short_subject=short_subject,
        inquiry=inquiry,
        reading=reading,
        readings_total=readings_total,
        readings_nav=readings_nav,
        links_url=links_url,
        is_draft=is_draft,
        readonly_view=readonly_view,
        tags=data_row.get("TAGS") or "",
        tag_hints=await _org_tag_hints(org),
        # Орга вопроса — отдельной переменной: бейдж вопроса показывает
        # РЕАЛЬНУЮ оргу вопроса, а не сессионную из шапки воркспейса
        # (та затирала её: «None» у анонима / чужая орга). Шапка
        # (d2_header_buttons) продолжает жить по сессионному воркспейсу —
        # иначе рассинхрон кнопок с сессией. Анониму контекст шапки не
        # нужен (шапка скрыта).
        **(workspace_ctx | {"question_org": org}),
    )


def _d2_fmt_dt(value) -> str:
    """ISO-время из Grist → «30.12.2026 14:05 UTC»; пустое/битое — «—»."""
    parsed = parse_clock(value)
    return parsed.strftime("%d.%m.%Y %H:%M UTC") if parsed else "—"


def _d2_history_groups(
    question: dict, question_data: list[dict], logs: list[dict], current_uuid: str
) -> list[dict]:
    """История текста вопроса группами по чтениям (решение владельца
    2026-12-30): чтение, с которого открыли, — первым, далее старшие чтения.
    В группе версии от новой к старой: текущая — текст строки (кто менял
    последним — из новейшей записи лога этого чтения), затем записи
    D2_QUESTION_LOG этого чтения — каждая это текст ДО правки, EDITED_BY и
    EDITED_AT в ней — кто и когда его заменил. Чистая функция: сборка
    проверяется без стенда."""
    rows = [
        r for r in question_data if str(r.get("QUESTION_ID")) == str(question["id"])
    ]
    rows.sort(
        key=lambda r: (str(r.get("UUID") or "") == current_uuid, _readings_int(r) or 0),
        reverse=True,
    )
    logged: dict[str, list[dict]] = {}
    for entry in logs:
        if str(entry.get("QUESTION_ID")) != str(question["id"]):
            continue
        logged.setdefault(str(entry.get("UUID") or ""), []).append(entry)
    current_title = question.get("TITLE") or ""
    # Тема общая для вопроса. Следующее событие может быть в другом чтении.
    next_title = current_title
    titles_after = {}
    for event in sorted(
        (e for entries in logged.values() for e in entries),
        key=lambda e: int(e.get("id") or 0),
        reverse=True,
    ):
        titles_after[event["id"]] = next_title
        next_title = event.get("TITLE") or ""
    groups = []
    for row in rows:
        uuid_ = str(row.get("UUID") or "")
        # Новые записи лога — большие id: порядок вставки надёжнее времени.
        entries = sorted(
            logged.get(uuid_, []), key=lambda e: int(e.get("id") or 0), reverse=True
        )
        if entries:
            head = entries[0]
            current = {
                "label": "Текущая версия",
                "by": head.get("EDITED_BY") or "",
                "at": head.get("EDITED_AT") or "",
                "source": head.get("SOURCE") or "",
            }
        else:
            current = {
                "label": "Исходный текст (правок не было)",
                "by": row.get("CREATED_BY") or "",
                "at": row.get("CREATED_AT") or "",
                "source": "",
            }
        current.update(current=True, title=current_title, body=row.get("BODY") or "")
        versions = [current]
        for entry in entries:
            previous = {
                "label": "Версия до правки",
                "current": False,
                "by": entry.get("EDITED_BY") or "",
                "at": entry.get("EDITED_AT") or "",
                "source": entry.get("SOURCE") or "",
                "title": entry.get("TITLE") or "",
                "body": entry.get("BODY") or "",
            }
            after = {"title": titles_after[entry["id"]], "body": versions[-1]["body"]}
            versions.append(previous | describe_edit(previous, after))
        groups.append(
            {
                "reading": _readings_int(row) or 0,
                "uuid": uuid_,
                "is_current": uuid_ == current_uuid,
                "is_draft": not _row_is_published(row),
                "versions": versions,
            }
        )
    return groups


@blueprint.route("/d2/<question_uuid>/history", methods=("GET",))
async def cmd_d2_history(question_uuid):
    """История изменений текста вопроса (решение владельца 2026-12-30): все
    чтения вопроса группами, версии от новой к старой. Только просмотр и
    копирование — кнопок отката нет. Доступ — право правки чтения, с которого
    открыли (автор, его доверенное лицо, секретарь орги); остальным — как
    несуществующее. return_to не пишем: страница — тупик навигации, назад
    ведёт хлебная крошка."""
    from other.grist_tools import grist_manager, MTLGrist

    anon = await _session_user_telegram_id() is None
    data_row, question = await _find_question_row(question_uuid)
    if data_row is None or question is None:
        return await _d2_not_found("GET")
    org = question.get("ORG") or DEFAULT_ORG_NAME
    is_secretary, is_delegate = await _session_row_rights(org, data_row)
    if (
        anon
        or not await _org_visible(org)
        or not can_edit_row(
            is_secretary=is_secretary,
            row=data_row,
            username=_session_username(),
            is_delegate=is_delegate,
        )
    ):
        return await _d2_not_found("GET")
    _, question_data, _ = await _load_question_tables()
    logs = (
        await grist_manager.load_table_data(
            MTLGrist.D2_QUESTION_LOG, filter_dict={"QUESTION_ID": [question["id"]]}
        )
        or []
    )
    groups = _d2_history_groups(
        question, question_data, logs, str(data_row.get("UUID") or "")
    )
    for group in groups:
        for version in group["versions"]:
            version["at_fmt"] = _d2_fmt_dt(version["at"])
    return await render_template(
        "d2_history.html",
        groups=groups,
        question_title=question.get("TITLE") or "",
        question_number=question.get("NUMBER"),
        row_uuid=question_uuid,
        versions_total=sum(len(g["versions"]) for g in groups),
        **(await _d2_workspace_context() | {"question_org": org}),
    )


@blueprint.route("/d2/<question_uuid>/publish", methods=("POST",))
async def cmd_d2_publish(question_uuid):
    # Меню «…» → «Опубликовать повторно»: единственный способ восстановить
    # удалённый в канале пост (docs/conventions.md — не удалять).
    # return_to здесь не пишем: POST-only роут, чужой/битый запрос после
    # логина уводил бы на 405. Точку возврата ставит GET cmd_d2_show.

    data_row, question = await _find_question_row(question_uuid)
    if data_row is None or question is None:
        return "Decision not exist =(", 404
    org = question.get("ORG") or DEFAULT_ORG_NAME
    if not await _org_visible(org):
        return "Decision not exist =(", 404
    # Секретарь — всегда (в т.ч. републикация удалённого поста); автор —
    # только публикацию своего черновика (решение владельца 2026-10-15), его
    # доверенное лицо — то же, что автор (2026-12-30).
    is_secretary, is_delegate = await _session_row_rights(org, data_row)
    if not can_publish_web(
        is_secretary=is_secretary,
        row=data_row,
        username=_session_username(),
        is_delegate=is_delegate,
    ):
        await flash(
            "Публиковать могут только секретари (автор и его доверенные — свой черновик)."
        )
        return redirect(f"/d2/{question_uuid}")
    return await _publish_row(question_uuid, data_row, question, await _session_actor())


async def _publish_row(
    question_uuid: str, data_row: dict | None, question: dict | None, actor: Actor
):
    """publish_reading + флеш результата и редирект на страницу вопроса.
    Черновик → «опубликован»; опубликованное → правка поста на месте или
    восстановление удалённого. Общее для меню «Опубликовать повторно» и
    кнопки сохранения с переключателем «Публикация в Telegram»."""
    if data_row is None or question is None:
        return "Decision not exist =(", 404
    is_draft = not _row_is_published(data_row)
    try:
        result = await publish_reading(data_row, question, actor)
    except QuestionOpError as e:
        if e.code != "channel_missing":
            raise
        # Канал для орги/чтения не настроен — молчаливый редирект без
        # объяснения недопустим.
        await flash("Канал Telegram для этой организации и чтения не настроен.")
        return redirect(f"/d2/{question_uuid}")
    if result.message_id is None:
        await flash("Публикация в Telegram не прошла.")
        return redirect(f"/d2/{question_uuid}")
    if not is_draft:
        if result.telegram_link == _row_telegram_link(data_row):
            # Републикация: существующий пост правился на месте.
            await flash("Пост в Telegram обновлён.", "good")
        else:
            # Пост был мёртв или не rich — опубликован заново.
            await flash("Пост был удалён в Telegram — опубликован заново.", "good")
    else:
        await flash("Вопрос опубликован в Telegram.", "good")
    if result.previous is not None and not result.previous_post_updated:
        await flash(
            "Чтение переключено, но статус в старом посте Telegram обновить не удалось."
        )
    return redirect(f"/d2/{question_uuid}")


@blueprint.route("/d2/fragment/form", methods=("GET",))
async def cmd_d2_form():
    # Форма живёт в воркспейсе: нет валидной сессии — на выбор воркспейса.
    org = await _d2_session_org()
    if not org:
        return redirect("/d2")

    template_id = request.args.get("template_id", type=int)

    template_title, inquiry = (
        "",
        (
            "<br>"
            "<b>Предложение:</b> <br><br>"
            "<b>Обоснование:</b> <br><br>"
            "<b>Примечание:</b> <br><br>"
            "<b>Имплементация:</b> <br><br>"
        ),
    )
    if template_id is not None:
        _, _, templates = await _load_question_tables()
        template = next((t for t in templates if t.get("id") == template_id), None)
        # Шаблон чужой орги (или без орги) — игнорируем: чистая форма.
        if template and (template.get("ORG") or DEFAULT_ORG_NAME) == org:
            template_title = template.get("TITLE") or ""
            inquiry = template.get("BODY") or ""

    user_weight = 1 if await _d2_edit_allowed(org) else 0
    statuses_list = [(status_, "") for status_ in statuses]

    from other.grist_tools import grist_manager, MTLGrist

    questions = await grist_manager.load_table_data(MTLGrist.QUESTIONS) or []
    next_number = _org_next_number(questions, org)

    return await render_template(
        "d2_form.html",
        question_number=next_number,
        short_subject="",
        inquiry=inquiry,
        template_title=template_title,
        reading=1,
        readings_total=_org_readings(org),
        statuses=statuses_list,
        user_weight=user_weight,
        tags="",
        tag_hints=await _org_tag_hints(org),
        **await _d2_workspace_context(),
    )


@blueprint.route("/d2/number", methods=("GET",))
async def cmd_d2_get_number():
    from other.grist_tools import grist_manager, MTLGrist

    org = await _d2_session_org()
    if not org:
        return jsonify({"number": "1"})
    questions = await grist_manager.load_table_data(MTLGrist.QUESTIONS) or []
    return jsonify({"number": str(_org_next_number(questions, org))})


@blueprint.route("/d2/preview", methods=("POST",))
async def cmd_d2_preview():
    """HTML-фрагмент модалки «Предпросмотр»: пост в том виде, в каком его
    соберёт публикация (_d2_post_html — тот же источник, что /d2/add и
    POST /d2/<uuid>). Поля — те же, что форма нового вопроса / страницы
    вопроса; uuid — для существующего вопроса. Гейты — как у правок: без
    воркспейса или права → 403, чужой или несуществующий вопрос → 404 (как
    cmd_d2_show, существование не палим). Ничего не пишет: ни Grist, ни
    Telegram. Конвертацию в rich-блоки не проверяет: html_to_rich_message
    отказоустойчив (не роняет и не теряет пост), а шапка и подвал есть
    всегда — «пустых блоков», как в _d2_rich_blocks, тут не бывает."""
    form_data = await request.form
    status = form_data.get("status") or ""
    inquiry = form_data.get("inquiry") or ""
    as_draft = form_data.get("as_draft") == "on"
    raw_tags = form_data.get("tags") or ""
    # У нового вопроса/чтения uuid ещё нет — заглушка: строка «Открыть на
    # eurmtl.me» показывается, как будет в посте (ссылки в баббле некликабельны).
    preview_uuid = PREVIEW_UUID_PLACEHOLDER
    username = ""
    links_url = (None, None, None)
    tags: list[str] = []
    same_reading = False
    raw_reading = form_data.get("reading")

    question_uuid = (form_data.get("uuid") or "").strip()
    if question_uuid:
        data_row, question = await _find_question_row(question_uuid)
        if data_row is None or question is None:
            return "Decision not exist =(", 404
        org = question.get("ORG") or DEFAULT_ORG_NAME
        is_secretary, is_delegate = await _session_row_rights(org, data_row)
        if not await _org_visible(org) or not can_edit_row(
            is_secretary=is_secretary,
            row=data_row,
            username=_session_username(),
            is_delegate=is_delegate,
        ):
            # Тот же предикат, что и сохранение (та же форма).
            return "Decision not exist =(", 404
        _, question_data, _ = await _load_question_tables()
        links_url = _question_links(question["id"], question_data)
        # Радиокнопка опубликованного чтения disabled и в форму не попадает
        # — как в cmd_d2_show, берём чтение строки.
        row_reading = _readings_int(data_row) or 1
        try:
            reading = int(raw_reading) if raw_reading else row_reading
        except (TypeError, ValueError):
            return "Чтение должно быть целым числом.", 400
        same_reading = reading == row_reading
        if same_reading:
            # Правка того же чтения: ссылка и автор — как у поста. Пометка
            # черновика — из переключателя формы (as_draft), а не из строки:
            # у черновика в положении «Публикация в Telegram» предпросмотр без
            # пометки — как уйдёт «Сохранить и опубликовать» (решение владельца
            # 2026-12-16).
            preview_uuid = question_uuid
            username = data_row.get("CREATED_BY") or ""
        else:
            # Новое чтение: автор — тот, кто его создаёт (как в cmd_d2_show);
            # доверенное лицо открывает его на авторе вопроса.
            username = next_reading_owner(
                data_row, _session_username(), is_delegate
            ) or ("@" + _session_username())
        # Теги существующего вопроса — из формы: с ними «Сохранить и
        # обновить в Telegram» соберёт пост и запишет TAGS (кнопка
        # «Опубликовать» форму не шлёт — берёт TAGS из строки).
        try:
            tags = parse_tags(raw_tags)
        except TagError as e:
            return f"Хештег «{e}» не подходит.", 400
    else:
        org = await _d2_session_org()
        if not org or not await _d2_edit_allowed(org):
            return "Нет права на предпросмотр в этом воркспейсе.", 403
        try:
            reading = int(raw_reading) if raw_reading else 1
        except (TypeError, ValueError):
            return "Чтение должно быть целым числом.", 400
        try:
            tags = parse_tags(raw_tags)
        except TagError as e:
            return f"Хештег «{e}» не подходит.", 400
        # Как в /d2/add. Пользователей без Telegram-username в совете не бывает
        # (решение владельца 2026-11-28), отдельной защиты нет.
        username = "@" + session["userdata"]["username"]
    max_reading = _org_readings(org)
    if not same_reading and not 1 <= reading <= (max_reading or 1):
        return f"Чтение должно быть от 1 до {max_reading or 1}.", 400

    # Автоматические пометки после ссылок на Sign Tools — как уйдут при сохранении.
    from services.d2_marks import apply_marks

    inquiry = await apply_marks(inquiry)
    html = _d2_post_html(
        status,
        inquiry,
        org=org,
        reading=reading,
        links_url=links_url,
        uuid_url=preview_uuid,
        username=username,
        tags=tags,
    )
    return await render_template(
        "d2_preview_fragment.html",
        post_html=html,
        is_draft=as_draft,
    )


@blueprint.route("/d2/add", methods=("POST",))
async def cmd_d2_add():
    # return_to (POST-only) не пишем: после логина GET на /d2/add дал бы
    # 405; точка возврата для создания — GET /d2/fragment/new.

    # Орга вопроса — воркспейс из сессии, org из формы не читается.
    org = await _d2_session_org()
    if not org:
        await flash("Сначала выберите организацию (воркспейс).")
        return redirect("/d2")

    form_data = await request.form
    question_number = form_data["question_number"]
    short_subject = form_data["short_subject"]
    inquiry = form_data["inquiry"]
    status = form_data["status"]
    reading = int(form_data["reading"])
    # Радиокнопки формы дают 1..readings_total (readings=0 → hidden 1);
    # ручной POST с чтением вне диапазона не должен писать мусор в Grist
    # и публиковаться в клампнутый канал (симметрия с гвардом смены
    # чтения в cmd_d2_show).
    max_reading = _org_readings(org)
    if not 1 <= reading <= (max_reading or 1):
        await flash(f"Чтение должно быть от 1 до {max_reading or 1}.")
        return redirect("/d2/fragment/form")
    as_draft = form_data.get("as_draft") == "on"
    try:
        tags = parse_tags(form_data.get("tags", ""))
    except TagError as e:
        await flash(
            f"Хештег «{e}» не подходит: буквы, цифры и «_», "
            f"до {TAG_MAX_LEN} символов, до {TAG_MAX_COUNT} тегов."
        )
        return redirect("/d2/fragment/form")

    if not await _d2_edit_allowed(org):
        return redirect("/d2")

    try:
        created = await create_question(
            org,
            title=short_subject,
            body=inquiry,
            status=status,
            tags=tags,
            reading=reading,
            number=int(question_number),
            as_draft=as_draft,
            actor=await _session_actor(),
        )
    except QuestionOpError as e:
        if e.code == "number_taken":
            # Номер уникален внутри орги (per-org нумерация); совпадение в
            # чужой орге не конфликт.
            link = f"/d2/{e.details['uuid']}" if e.details.get("uuid") else "/d2"
            await flash(
                f"Вопрос с номером {e.details['number']} уже существует. "
                f'<a href="{link}">Редактировать существующий вопрос</a> '
                f"или создайте новый с другим номером."
            )
            return redirect("/d2/fragment/form")
        if e.code == "reading_range":
            await flash(f"Чтение должно быть от 1 до {e.details['max']}.")
            return redirect("/d2/fragment/form")
        raise

    d_uuid = created.uuid
    if as_draft:
        await flash("Черновик сохранён без публикации в Telegram.", "good")
    elif created.message_id is None:
        await flash("Error with telegram publishing")
    else:
        await flash("Вопрос успешно добавлен.", "good")
    return redirect(f"/d2/{d_uuid}")


D2_IMAGE_MAX_SIZE = 5 * 1024 * 1024  # 5 МБ
D2_IMAGE_TYPES = {
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
    "image/gif": "gif",
}
# Магические байты: content-type клиенту не доверяем, но расширение/тип
# определяем по заголовку файла (sniffing).
D2_IMAGE_MAGIC = (
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
)


def _d2_sniff_image_type(data: bytes) -> str | None:
    """MIME по магическим байтам; webp определяется по RIFF-контейнеру."""
    for magic, mime in D2_IMAGE_MAGIC:
        if data.startswith(magic):
            return mime
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


@blueprint.route("/d2/upload_image", methods=("POST",))
async def cmd_d2_upload_image():
    org = await _d2_session_org()
    if not org or not await _d2_edit_allowed(org):
        return jsonify({"error": "forbidden"}), 403

    files = await request.files
    upload = files.get("file")
    if upload is None or not upload.filename:
        return jsonify({"error": "no file"}), 400

    content_type = (upload.content_type or "").split(";")[0].strip().lower()
    if content_type not in D2_IMAGE_TYPES:
        return jsonify({"error": "unsupported type"}), 400

    data = upload.read()
    if len(data) > D2_IMAGE_MAX_SIZE:
        return jsonify({"error": "too large"}), 413
    if _d2_sniff_image_type(data) is None:
        return jsonify({"error": "not an image"}), 400

    from other.grist_tools import grist_manager, MTLGrist

    try:
        row_id = await grist_manager.post_attachment(
            MTLGrist.D2_IMAGES,
            data,
            upload.filename,
            {
                "ORG": org,
                "UPLOADED_BY": "@" + session["userdata"]["username"],
                "CREATED_AT": datetime.now().isoformat(),
            },
        )
    except Exception as e:
        logger.info(f"D2 image upload error: {e}")
        return jsonify({"error": "upload failed"}), 502
    return jsonify({"url": f"/d2/img/{row_id}"})


@blueprint.route("/d2/img/<int:row_id>", methods=("GET",))
async def cmd_d2_img(row_id: int):
    """Публичная отдача картинки (анонимы из TG-поста); прокси к Grist."""
    from other.grist_tools import grist_manager, MTLGrist

    try:
        records = await grist_manager.load_table_data(MTLGrist.D2_IMAGES) or []
    except Exception as e:
        logger.info(f"D2 image lookup error: {e}")
        return abort(404)
    record = next((r for r in records if r.get("id") == row_id), None)
    # Attachment-поле Grist приходит в разных формах: 4, [4], {"id": 4} или
    # ['L', 4] (внутренний формат CelldRef: 'L' — тип, далее число).
    file_ref = (record or {}).get("FILE")

    def _extract_int(ref):
        if isinstance(ref, int):
            return ref
        if isinstance(ref, dict):
            return ref.get("id")
        if isinstance(ref, (list, tuple)):
            ints = [x for x in ref if isinstance(x, int)]
            return ints[0] if ints else None
        return None

    file_ref = _extract_int(file_ref)
    if not isinstance(file_ref, int):
        return abort(404)

    try:
        data = await grist_manager.get_attachment(MTLGrist.D2_IMAGES, file_ref)
    except Exception as e:
        logger.info(f"D2 image fetch error: {e}")
        return abort(404)

    media_type = _d2_sniff_image_type(data) or "application/octet-stream"
    return Response(
        data,
        mimetype=media_type,
        headers={"Cache-Control": "public, max-age=31536000, immutable"},
    )


@blueprint.route("/d2/copy", methods=("GET",))
async def cmd_d2_copy():
    data_row, question = await _find_question_row(request.args.get("uuid", ""))
    if data_row is None or question is None:
        return "Decision not exist =(", 404
    org = question.get("ORG") or DEFAULT_ORG_NAME
    if not await _org_visible(org):
        return "Decision not exist =(", 404

    user_weight = 1 if await _d2_edit_allowed(org) else 0
    statuses_list = [(status_, "") for status_ in statuses]

    from other.grist_tools import grist_manager, MTLGrist

    questions = await grist_manager.load_table_data(MTLGrist.QUESTIONS) or []
    # Копия живёт в орге исходного вопроса — номер следующий в этой орге.
    next_number = _org_next_number(questions, org)

    return await render_template(
        "d2_form.html",
        question_number=next_number,
        short_subject=(question.get("TITLE") or "") + " (копия)",
        inquiry=data_row.get("BODY") or "",
        template_title=f"Копия вопроса №{question.get('NUMBER')}",
        reading=1,
        readings_total=_org_readings(org),
        statuses=statuses_list,
        user_weight=user_weight,
        tags="",
        tag_hints=await _org_tag_hints(org),
        **await _d2_workspace_context(),
    )


@blueprint.route("/d2/template/from", methods=("POST",))
async def cmd_d2_template_from():
    form_data = await request.form
    template_uuid = form_data.get("uuid", "")
    title = (form_data.get("title") or "").strip()

    data_row, question = await _find_question_row(template_uuid)
    if data_row is None or question is None:
        return "Decision not exist =(", 404
    org = question.get("ORG") or DEFAULT_ORG_NAME
    if not await _org_visible(org):
        return "Decision not exist =(", 404

    from other.grist_tools import grist_manager, MTLGrist

    await grist_manager.post_data(
        MTLGrist.QUESTION_TEMPLATES,
        {
            "records": [
                {
                    "fields": {
                        "TITLE": title or (question.get("TITLE") or ""),
                        "BODY": data_row.get("BODY") or "",
                    }
                }
            ]
        },
    )
    _d2_invalidate_cache()
    await flash("Шаблон сохранён.", "good")
    return redirect(f"/d2/{template_uuid}")


async def _d2_transactions(rows: list[dict]) -> dict:
    """Транзакции открытых чтений строк списка одним пакетом (для залогиненного — с моим статусом)."""
    uuids = [
        row["published_uuid"]
        for row in rows
        if row["published_uuid"] and row["published_status"] in D2_OPEN_STATUSES
    ]
    async with current_app.db_pool() as db_session:
        return await TransactionService(db_session).reading_transactions(
            uuids, int(session.get("userdata", {}).get("id", 0))
        )


def _has_ready(row: dict, tx_by_reading: dict) -> bool:
    return any(tx["ready"] for tx in tx_by_reading.get(row["published_uuid"], []))


@blueprint.route("/d2/fragment/edit", methods=("GET",))
async def cmd_d2_edit():
    # Список живёт в воркспейсе: нет валидной сессии — на выбор воркспейса.
    session_org = await _d2_session_org()
    if not session_org:
        return redirect("/d2")

    from other.grist_tools import grist_manager, MTLGrist

    questions = await grist_manager.load_table_data(MTLGrist.QUESTIONS) or []
    question_data = await grist_manager.load_table_data(MTLGrist.QUESTION_DATA) or []

    data_by_question = {}
    for row in question_data:
        question_id = row.get("QUESTION_ID")
        reading = row.get("READING")
        if question_id is None or reading is None:
            continue
        try:
            reading_int = int(reading)
        except (TypeError, ValueError):
            continue
        data_by_question.setdefault(question_id, []).append(
            {
                "reading": reading_int,
                "status": row.get("STATUS") or "",
                "uuid": row.get("UUID") or "",
                "telegram_link": row.get("TELEGRAM_LINK") or "",
            }
        )

    items = []
    for question in questions:
        number = question.get("NUMBER")
        title = question.get("TITLE") or ""
        question_id = question.get("id")
        org = question.get("ORG") or DEFAULT_ORG_NAME
        readings = data_by_question.get(question_id, [])
        published = [r for r in readings if r["telegram_link"]]
        max_reading = max((r["reading"] for r in readings), default=0)
        status = ""
        for r in readings:
            if r["reading"] == max_reading:
                status = r["status"]
                break
        items.append(
            {
                "number": number,
                "title": title,
                "reading": max_reading,
                "status": status,
                "org": org,
                "readings_count": len(readings),
                "uuids": [r["uuid"] for r in data_by_question.get(question_id, [])],
                # Клик по теме — на последнее чтение (текущая работа).
                "first_uuid": (
                    sorted(readings, key=lambda r: r["reading"])[-1]["uuid"]
                    if readings
                    else ""
                ),
                # Последнее опубликованное чтение: привязки транзакций живут у опубликованных.
                "published_uuid": (
                    sorted(published, key=lambda r: r["reading"])[-1]["uuid"]
                    if published
                    else ""
                ),
                "published_status": (
                    sorted(published, key=lambda r: r["reading"])[-1]["status"]
                    if published
                    else ""
                ),
                "is_draft": bool(readings)
                and all(not r["telegram_link"] for r in readings),
            }
        )

    items.sort(key=lambda row: (row["number"] is None, row["number"]), reverse=True)

    # Воркспейс-модель: только вопросы текущей организации.
    items = [row for row in items if row["org"] == session_org]

    status_param = request.args.get("status")
    query = (request.args.get("q") or "").strip().lower()
    tx_by_reading: dict = {}
    explicit_status = bool(status_param)  # владелец сам выбрал статус
    # Статус применяется только если юзер ВЫБРАЛ его в комбобоксе
    # (onchange ставит status_changed=1). Enter в поле поиска сабмитит
    # форму без флага — тогда q ищет по всем, что бы ни было отрисовано
    # в селекте (иначе дефолтный «Требует внимания» тащился бы в каждый
    # поиск; решение владельца 2026-10-11).
    status_selected = request.args.get("status_changed") == "1"
    if not status_selected:
        status_param = None
        explicit_status = False
    # Поиск (решение владельца 2026-10-11): ищем по всем вопросам всех
    # статусов. Явный статус ПОВЕРХ поиска сужает найденное (выбрал
    # «Требует внимания» после поиска → из найденных только active/control).
    # Поиск без явного статуса — просто по всем.
    if query:
        filtered = items
        if explicit_status:
            if status_param == "active":
                filtered = [row for row in items if row["status"] in D2_OPEN_STATUSES]
            elif status_param == "drafts":
                filtered = [row for row in items if row["is_draft"]]
            elif status_param == "all":
                pass
            elif status_param == "ready":
                tx_by_reading = await _d2_transactions(filtered)
                filtered = [row for row in filtered if _has_ready(row, tx_by_reading)]
            elif status_param in statuses:
                filtered = [row for row in items if row["status"] == status_param]
    else:
        # Явный выбор статуса — уважается всегда. Без параметров — дефолт
        # вида «Требует внимания» с ПРИМЕНЁННЫМ фильтром (active+control),
        # иначе вид показывает один статус, а данные — все.
        if status_param == "active" or not status_param:
            # «Требует внимания»: активные + контроль (решение владельца
            # 2026-10-10; ☑️ #next — конечный статус, в агрегат не входит).
            filtered = [row for row in items if row["status"] in D2_OPEN_STATUSES]
        elif status_param == "drafts":
            # Черновики: все чтения без TELEGRAM_LINK.
            filtered = [row for row in items if row["is_draft"]]
        elif status_param == "all":
            filtered = items
        elif status_param == "ready":
            tx_by_reading = await _d2_transactions(items)
            filtered = [row for row in items if _has_ready(row, tx_by_reading)]
        elif status_param in statuses:
            filtered = [row for row in items if row["status"] == status_param]
        else:
            filtered = items

    if query:
        filtered = [
            row
            for row in filtered
            if query in str(row["title"]).lower() or query in str(row["number"]).lower()
        ]

    try:
        page = max(int(request.args.get("page", 1)), 1)
    except (TypeError, ValueError):
        page = 1
    try:
        per_page = int(request.args.get("per_page", D2_PAGE_SIZE))
    except (TypeError, ValueError):
        per_page = D2_PAGE_SIZE
    per_page = min(max(per_page, 1), 500)
    total_pages = max((len(filtered) + per_page - 1) // per_page, 1)
    page = min(page, total_pages)
    page_items = filtered[(page - 1) * per_page : page * per_page]
    if status_param != "ready":
        tx_by_reading = await _d2_transactions(page_items)

    if query and not explicit_status:
        # Поиск без явного статуса: комбобокс на «Все» (фильтр не применён).
        status_filter = "all"
    elif status_param == "drafts":
        status_filter = "drafts"
    elif not explicit_status:
        # Нет явного выбора: дефолт вида «Активные», но фильтр статуса не применён
        # (поиск без статуса ищет по всем).
        status_filter = "active"
    else:
        status_filter = status_param

    return await render_template(
        "d2_frag_edit.html",
        items=page_items,
        current_uuid=request.args.get("uuid"),
        page=page,
        total_pages=total_pages,
        total_items=len(filtered),
        status_filter=status_filter,
        query=query,
        statuses=statuses,
        status_selected=status_selected,
        tx_by_reading=tx_by_reading,
        d2_hide_list_link=True,
        **await _d2_workspace_context(),
    )


@blueprint.route("/d2/fragment/new", methods=("GET",))
async def cmd_d2_new():
    # Пикер живёт в воркспейсе: нет валидной сессии — на выбор воркспейса.
    session_org = await _d2_session_org()
    if not session_org:
        return redirect("/d2")

    from other.grist_tools import grist_manager, MTLGrist

    templates = await grist_manager.load_table_data(MTLGrist.QUESTION_TEMPLATES) or []
    items = []
    for template in templates:
        # Чужие шаблоны прячутся целиком (решение владельца, раунд 1 Q4).
        if (template.get("ORG") or DEFAULT_ORG_NAME) != session_org:
            continue
        items.append(
            {
                "id": template.get("id"),
                "title": template.get("TITLE") or "",
                "body": template.get("BODY") or "",
            }
        )

    items.sort(key=lambda row: row["title"].lower())
    # Ни одного шаблона у орги — показываем простой дефолт (решение
    # владельца 2026-10-09); есть хоть один — дефолт не показываем.
    show_default = not items
    return await render_template(
        "d2_frag_new.html",
        templates=items,
        show_default=show_default,
        **await _d2_workspace_context(),
    )


@blueprint.route("/d/<decision_id>", methods=("GET", "POST"))
async def cmd_show_decision(decision_id):
    """Cutover-алиас (решение владельца 2026-10-11): /d/<uuid> отдаёт d2.
    Старые ссылки из постов (в т.ч. будущие rich-подвалы /d/<uuid>) ведут
    в d2-механизм; после вырезания d1 роут остаётся каноничным."""
    if len(decision_id) != 32:
        abort(404)
    return redirect(f"/d2/{decision_id}")
