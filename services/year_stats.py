"""Личные итоги 2026 года для страницы /2026: подписи, свои транзакции, суммы из
XDR, ключи, бот и отслеживания. Только база — без Horizon и кеша, числа считаются
на запрос. Строки D2 считает чистая count_d2_rows по таблицам Grist, которые
загружает роутер (там сессия и видимость организаций)."""

import json
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from statistics import median
from typing import Any

from loguru import logger
from sqlalchemy import distinct, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from stellar_sdk import (
    CreateAccount,
    Payment,
    PathPaymentStrictReceive,
    PathPaymentStrictSend,
)

from db.sql_models import Alerts, MMWBTransactions, Signatures, Signers, Transactions
from other.orgs_config import DEFAULT_ORG_NAME
from services.d2_readings import (
    is_owner,
    normalize_username,
    parse_clock,
    question_rows,
)
from services.xdr_parser import _parse_transaction_envelope

YEAR = 2026
YEAR_START = datetime(YEAR, 1, 1)
YEAR_END = datetime(YEAR + 1, 1, 1)

MONTHS = (
    "января",
    "февраля",
    "марта",
    "апреля",
    "мая",
    "июня",
    "июля",
    "августа",
    "сентября",
    "октября",
    "ноября",
    "декабря",
)
# Начальный час периода → название; время базы (серверное).
DAYTIME = ((0, "ночью"), (6, "утром"), (12, "днём"), (18, "вечером"))
NIGHT_ENDS_AT = 6
# Скорость и «решающая подпись» — только у пользователей не меньше чем с таким
# числом подписей в году: на одной-двух медианы нет.
MIN_SIGNATURES_FOR_RATE = 3
TITLES = {
    "signed_transactions": "Подписант года",
    "added": "Сборщик транзакций",
    "d2_created": "Автор вопросов",
}

# (хеш транзакции, время подписи, публичный ключ подписанта)
_Signature = tuple[str, datetime, str]
# (аккаунт, нужный вес, {ключ: вес})
_Account = tuple[str, int, dict[str, int]]


@dataclass(frozen=True)
class _Transaction:
    hash: str
    added: datetime | None
    state: int | None
    snapshot: str | None
    body: str | None
    d2_uuid: str | None


def _number(value: int) -> str:
    return _group(f"{value}")


def _group(digits: str) -> str:
    """Разряды по три неразрывным пробелом: 1234567 → 1 234 567."""
    parts = [digits[max(index - 3, 0) : index] for index in range(len(digits), 0, -3)]
    return "\u00a0".join(reversed(parts))


def _day(value: date) -> str:
    return f"{value.day} {MONTHS[value.month - 1]}"


def _duration(minutes: float) -> str:
    days, rest = divmod(int(round(minutes)), 1440)
    hours, mins = divmod(rest, 60)
    if days:
        return f"{days} дн."
    if hours:
        return f"{hours} ч {mins} мин"
    return f"{mins} мин"


def _daytime(hour: int) -> str:
    return next(label for start, label in reversed(DAYTIME) if hour >= start)


def _longest_streak(days: set[date]) -> int:
    """Самая длинная серия дней подряд с подписью."""
    best = 0
    for day in sorted(days):
        if day - timedelta(days=1) in days:
            continue  # не начало серии
        length = 1
        while day + timedelta(days=length) in days:
            length += 1
        best = max(best, length)
    return best


def _snapshot(snapshot: str | None) -> list[_Account] | None:
    """Снимок подписантов → [(аккаунт, нужный вес, {ключ: вес})]; None — не читается."""
    try:
        data = json.loads(snapshot or "")
        return [
            (
                address,
                # Как TransactionService._needed_weight: при пороге 0 сеть без
                # подписи аккаунта отвечает tx_bad_auth (решение владельца 2026-12-17).
                max(int(account["threshold"]), 1),
                {str(signer[0]): int(signer[1]) for signer in account["signers"]},
            )
            for address, account in data.items()
        ]
    except (ValueError, TypeError, KeyError, IndexError, AttributeError):
        return None


def _closing_key(accounts: list[_Account], signatures: list[tuple]) -> str | None:
    """Ключ подписи, после которой транзакция впервые набрала нужный вес по всем
    аккаунтам; None — по собранным подписям транзакция не готова."""
    weight = [0] * len(accounts)
    for _, _, public_key in signatures:
        for index, (_, _, signers) in enumerate(accounts):
            weight[index] += signers.get(public_key, 0)
        if all(got >= needed for got, (_, needed, _) in zip(weight, accounts)):
            return public_key
    return None


def _asset_label(asset) -> str:
    return "XLM" if asset.is_native() else asset.code


def _payments(body: str | None) -> tuple[list[tuple[str, Decimal]], int]:
    """Платежи транзакции [(актив, сумма получателю)] и число прочих операций."""
    try:
        operations = _parse_transaction_envelope(body or "").transaction.operations
    except Exception as exc:
        logger.warning(f"Year stats: unparsed transaction body: {exc}")
        return [], 0
    payments = []
    others = 0
    for operation in operations:
        if isinstance(operation, Payment):
            payments.append((_asset_label(operation.asset), Decimal(operation.amount)))
        elif isinstance(operation, CreateAccount):
            payments.append(("XLM", Decimal(operation.starting_balance)))
        elif isinstance(operation, (PathPaymentStrictSend, PathPaymentStrictReceive)):
            # Сторона получателя: строгий приём — dest_amount, строгий отпуск — dest_min.
            received = (
                operation.dest_amount
                if isinstance(operation, PathPaymentStrictReceive)
                else operation.dest_min
            )
            payments.append((_asset_label(operation.dest_asset), Decimal(received)))
        else:
            others += 1
    return payments, others


def _format_amount(value: Decimal) -> str:
    whole, _, fraction = format(value.normalize(), "f").partition(".")
    return f"{_group(whole)}.{fraction}" if fraction else _group(whole)


async def _my_keys(session: AsyncSession, user_id: int) -> set[str]:
    rows = await session.execute(
        select(Signers.public_key).where(Signers.tg_id == user_id)
    )
    return set(rows.scalars().all())


async def _my_signatures(session: AsyncSession, user_id: int) -> list[_Signature]:
    """Мои видимые подписи года по времени."""
    rows = await session.execute(
        select(Signatures.transaction_hash, Signatures.add_dt, Signers.public_key)
        .join(Signers, Signers.id == Signatures.signer_id)
        .where(
            Signers.tg_id == user_id,
            Signatures.hidden != 1,
            Signatures.add_dt >= YEAR_START,
            Signatures.add_dt < YEAR_END,
        )
        .order_by(Signatures.add_dt, Signatures.id)
    )
    return [(row[0], row[1], row[2]) for row in rows.all()]


async def _signatures_of(session: AsyncSession, hashes: set[str]) -> dict[str, list]:
    """Видимые подписи транзакций по времени: {хеш: [(время, id, ключ)]}."""
    if not hashes:
        return {}
    rows = await session.execute(
        select(
            Signatures.transaction_hash,
            Signatures.add_dt,
            Signatures.id,
            Signers.public_key,
        )
        .join(Signers, Signers.id == Signatures.signer_id)
        .where(Signatures.transaction_hash.in_(list(hashes)), Signatures.hidden != 1)
        .order_by(Signatures.add_dt, Signatures.id)
    )
    grouped: dict[str, list] = defaultdict(list)
    for tx_hash, added, signature_id, public_key in rows.all():
        grouped[tx_hash].append((added, signature_id, public_key))
    return dict(grouped)


async def _year_totals(session: AsyncSession, user_id: int) -> dict[str, Any]:
    """Все подписи года и место пользователя среди подписантов с Telegram id."""
    in_year = (
        Signatures.hidden != 1,
        Signatures.add_dt >= YEAR_START,
        Signatures.add_dt < YEAR_END,
    )
    total = await session.scalar(
        select(func.count()).select_from(Signatures).where(*in_year)
    )
    counts = (
        await session.execute(
            select(Signers.tg_id, func.count())
            .select_from(Signatures)
            .join(Signers, Signers.id == Signatures.signer_id)
            .where(Signers.tg_id.isnot(None), *in_year)
            .group_by(Signers.tg_id)
        )
    ).all()
    mine = next((count for tg_id, count in counts if tg_id == user_id), 0)
    return {
        "total": total or 0,
        "signers": len(counts),
        "place": 1 + sum(1 for _, count in counts if count > mine) if mine else None,
    }


_TX_COLUMNS = (
    Transactions.hash,
    Transactions.add_dt,
    Transactions.state,
    Transactions.json,
    Transactions.body,
    Transactions.d2_uuid,
)


async def _my_transactions(session: AsyncSession, user_id: int) -> list[_Transaction]:
    """Транзакции, которые пользователь добавил в году."""
    rows = await session.execute(
        select(*_TX_COLUMNS).where(
            Transactions.owner_id == user_id,
            Transactions.add_dt >= YEAR_START,
            Transactions.add_dt < YEAR_END,
        )
    )
    return [_Transaction(*row) for row in rows.all()]


async def _load_transactions(
    session: AsyncSession, hashes: set[str]
) -> dict[str, _Transaction]:
    if not hashes:
        return {}
    rows = await session.execute(
        select(*_TX_COLUMNS).where(Transactions.hash.in_(list(hashes)))
    )
    return {row[0]: _Transaction(*row) for row in rows.all()}


async def _signers_count(session: AsyncSession, hashes: set[str]) -> int:
    """Разные подписанты, чьи видимые подписи есть на транзакциях."""
    if not hashes:
        return 0
    return (
        await session.scalar(
            select(func.count(distinct(Signers.id)))
            .join(Signatures, Signatures.signer_id == Signers.id)
            .where(
                Signatures.transaction_hash.in_(list(hashes)),
                Signatures.hidden != 1,
            )
        )
        or 0
    )


async def _count(session: AsyncSession, query) -> int:
    return (await session.scalar(query)) or 0


async def collect_year_stats(session: AsyncSession, user_id: int) -> dict[str, Any]:
    """Числа страницы итогов из базы; строки D2 и титул добавляет роутер."""
    keys = await _my_keys(session, user_id)
    signatures = await _my_signatures(session, user_id)
    signed_hashes = {tx_hash for tx_hash, _, _ in signatures}
    own = await _my_transactions(session, user_id)
    transactions = await _load_transactions(
        session, signed_hashes | {tx.hash for tx in own}
    )
    signatures_of = await _signatures_of(session, signed_hashes)
    signed = [
        transactions[tx_hash] for tx_hash in signed_hashes if tx_hash in transactions
    ]

    closing = 0
    accounts_counter: Counter = Counter()
    for tx in signed:
        accounts = _snapshot(tx.snapshot)
        if not accounts:
            continue
        accounts_counter.update(
            address
            for address, _, signers in accounts
            if any(signers.get(key, 0) > 0 for key in keys)
        )
        if _closing_key(accounts, signatures_of.get(tx.hash, [])) in keys:
            closing += 1

    delays = [
        (added - tx.added).total_seconds() / 60
        for tx_hash, added, _ in signatures
        if (tx := transactions.get(tx_hash)) and tx.added and added >= tx.added
    ]
    days = {added.date() for _, added, _ in signatures}
    months = Counter(added.month for _, added, _ in signatures)
    states = Counter(tx.state for tx in signed)

    own_states = Counter(tx.state for tx in own)
    sent_transactions = {tx.hash: tx for tx in signed + own if tx.state == 2}
    amounts: dict[str, Decimal] = defaultdict(Decimal)
    others = 0
    for tx in sent_transactions.values():
        payments, other_count = _payments(tx.body)
        others += other_count
        for label, amount in payments:
            amounts[label] += amount

    top_key = Counter(key for _, _, key in signatures).most_common(1)
    top_account = accounts_counter.most_common(1)
    totals = await _year_totals(session, user_id)

    return {
        # Подписи
        "signed_transactions": len(signed),
        "signatures": len(signatures),
        "months": [months[month] for month in range(1, 13)],
        "total_signatures": totals["total"],
        "total_label": _number(totals["total"]),
        "signers": totals["signers"],
        "place": totals["place"],
        "share": (len(signatures) / totals["total"] * 100) if totals["total"] else None,
        "closing": closing,
        "sent": states[2],
        "waiting": states[0] + states[1],
        "failed": states[3] + states[10],
        "account": top_account[0] if top_account else None,
        "avg_delay": _duration(sum(delays) / len(delays)) if delays else None,
        "min_delay": _duration(min(delays)) if delays else None,
        "daytime": (
            Counter(_daytime(added.hour) for _, added, _ in signatures).most_common(1)[
                0
            ][0]
            if signatures
            else None
        ),
        "first_date": _day(min(days)) if days else None,
        "last_date": _day(max(days)) if days else None,
        "streak": _longest_streak(days),
        # Свои транзакции
        "added": len(own),
        "added_sent": own_states[2],
        "added_waiting": own_states[0] + own_states[1],
        "added_failed": own_states[3] + own_states[10],
        "added_signers": await _signers_count(session, {tx.hash for tx in own}),
        "added_d2": sum(1 for tx in own if tx.d2_uuid),
        # Суммы, ключи, бот, отслеживания
        "amounts": sorted(
            (label, _format_amount(value)) for label, value in amounts.items()
        ),
        "other_ops": others,
        "keys": len(keys),
        "top_key": top_key[0] if top_key else None,
        "bot": await _count(
            session,
            select(func.count())
            .select_from(MMWBTransactions)
            .where(
                MMWBTransactions.tg_id == user_id,
                MMWBTransactions.dt >= YEAR_START,
                MMWBTransactions.dt < YEAR_END,
            ),
        ),
        "alerts": await _count(
            session,
            select(func.count()).select_from(Alerts).where(Alerts.tg_id == user_id),
        ),
    }


def d2_year_rows(
    questions: list[dict], question_data: list[dict], visible_orgs: set
) -> list[dict]:
    """Строки вопросов и чтений года — любые авторы — по вопросам видимых
    пользователю организаций."""
    rows = []
    for question in questions:
        if (question.get("ORG") or DEFAULT_ORG_NAME) not in visible_orgs:
            continue
        for row in question_rows(question.get("id"), question_data):
            moment = parse_clock(row.get("CREATED_AT"))
            if moment and moment.year == YEAR:
                rows.append(row)
    return rows


def d2_authors(rows: list[dict]) -> dict[str, int]:
    """Строки года по авторам: {username без @ и регистра: сколько строк}."""
    authors: Counter = Counter()
    for row in rows:
        author = normalize_username(row.get("CREATED_BY"))
        if author:
            authors[author] += 1
    return dict(authors)


def count_d2_rows(
    questions: list[dict], question_data: list[dict], visible_orgs: set, username: Any
) -> int:
    """Строки вопросов и чтений, созданные пользователем в году, — по вопросам
    видимых ему организаций."""
    return sum(
        1
        for row in d2_year_rows(questions, question_data, visible_orgs)
        if is_owner(row, username)
    )


# --- Сравнение с другими ----------------------------------------------------------------


def _percentile(
    values: dict, mine, *, higher_is_better=True
) -> tuple[float | None, int]:
    """Доля участников группы с худшим значением (у лучшего — 100) и размер
    группы; None — показателя у пользователя нет или он в группе один."""
    if mine is None or len(values) < 2:
        return None, len(values)
    worse = sum(
        1
        for value in values.values()
        if (value < mine if higher_is_better else value > mine)
    )
    return worse / (len(values) - 1) * 100, len(values)


async def _counts_by(session: AsyncSession, column, model) -> dict[int, int]:
    """{Telegram id: сколько} по пользователям года: column — колонка времени."""
    rows = await session.execute(
        select(model.tg_id, func.count())
        .where(
            model.tg_id.isnot(None),
            column >= YEAR_START,
            column < YEAR_END,
        )
        .group_by(model.tg_id)
    )
    return dict(rows.all())


async def collect_year_compare(
    session: AsyncSession,
    user_id: int,
    authors_d2: dict[str, int] | None,
    username: Any,
) -> list[dict[str, Any]]:
    """Сравнение с другими пользователями года: «больше или быстрее, чем у N %
    группы». Группа у каждого показателя своя и названа в тексте; скорость —
    по всем подписям, включая свои транзакции (часть транзакций добавлена
    анонимно, автора не узнать — решение владельца 2026-12-17)."""
    rows = (
        await session.execute(
            select(
                Signatures.transaction_hash,
                Signatures.add_dt,
                Signers.public_key,
                Signers.tg_id,
            )
            .join(Signers, Signers.id == Signatures.signer_id)
            .where(
                Signatures.hidden != 1,
                Signatures.add_dt >= YEAR_START,
                Signatures.add_dt < YEAR_END,
            )
        )
    ).all()
    transactions = await _load_transactions(session, {row[0] for row in rows})
    signatures_of = await _signatures_of(session, set(transactions))
    accounts_of = {
        tx_hash: _snapshot(tx.snapshot) for tx_hash, tx in transactions.items()
    }
    key_user: dict[str, int] = {}  # ключ → Telegram id, только ключи с пользователем
    keys_of_user: dict[int, set[str]] = defaultdict(set)
    for public_key, tg_id in (
        await session.execute(
            select(Signers.public_key, Signers.tg_id).where(Signers.tg_id.isnot(None))
        )
    ).all():
        key_user[public_key] = tg_id
        keys_of_user[tg_id].add(public_key)
    closing_user = {
        tx_hash: key_user.get(_closing_key(accounts, signatures_of.get(tx_hash, [])))
        for tx_hash, accounts in accounts_of.items()
        if accounts
    }

    counts: Counter = Counter()
    night: Counter = Counter()
    closing: Counter = Counter()
    delays: dict[int, list[float]] = defaultdict(list)
    days: dict[int, set[date]] = defaultdict(set)
    accounts_seen: dict[int, set[str]] = defaultdict(set)
    for tx_hash, added, _, tg_id in rows:
        if tg_id is None:
            continue
        counts[tg_id] += 1
        night[tg_id] += added.hour < NIGHT_ENDS_AT
        days[tg_id].add(added.date())
        if closing_user.get(tx_hash) == tg_id:
            closing[tg_id] += 1
        accounts_seen[tg_id].update(
            address
            for address, _, signers in accounts_of.get(tx_hash) or []
            if any(signers.get(key, 0) > 0 for key in keys_of_user[tg_id])
        )
        tx = transactions.get(tx_hash)
        if tx and tx.added and added >= tx.added:
            delays[tg_id].append((added - tx.added).total_seconds() / 60)

    def rated(values: dict[int, Any]) -> dict[int, Any]:
        """Только пользователи с пороговым числом подписей."""
        return {
            tg: value
            for tg, value in values.items()
            if counts[tg] >= MIN_SIGNATURES_FOR_RATE
        }

    speed = rated({tg: median(value) for tg, value in delays.items() if value})
    decisive = rated({tg: closing[tg] / count for tg, count in counts.items()})
    active_days = {tg: len(value) for tg, value in days.items()}
    streaks = {tg: _longest_streak(value) for tg, value in days.items()}
    breadth = {tg: len(value) for tg, value in accounts_seen.items()}
    night_share = {tg: night[tg] / count for tg, count in counts.items()}
    own = dict(
        (
            await session.execute(
                select(Transactions.owner_id, func.count())
                .where(
                    Transactions.owner_id.isnot(None),
                    Transactions.add_dt >= YEAR_START,
                    Transactions.add_dt < YEAR_END,
                )
                .group_by(Transactions.owner_id)
            )
        ).all()
    )
    bot = await _counts_by(session, MMWBTransactions.dt, MMWBTransactions)
    authors = authors_d2 or {}

    def item(label: str, who: str, values: dict, mine, *, higher_is_better=True):
        percent, total = _percentile(values, mine, higher_is_better=higher_is_better)
        if percent is None:
            return None
        return {
            "label": label,
            "who": who,
            "percent": round(percent, 1),
            "total": total,
        }

    candidates = [
        item("Подписали больше, чем", "подписантов года", counts, counts.get(user_id)),
        item(
            "Подписываете быстрее, чем",
            "подписантов года с тремя и более подписями",
            speed,
            speed.get(user_id),
            higher_is_better=False,
        ),
        item("Добавили транзакций больше, чем", "авторов года", own, own.get(user_id)),
        item(
            "Подписывали в большем числе дней, чем",
            "подписантов года",
            active_days,
            active_days.get(user_id),
        ),
        item(
            "Серия дней с подписью длиннее, чем у",
            "подписантов года",
            streaks,
            streaks.get(user_id),
        ),
        item(
            "Подписывали для большего числа счетов, чем",
            "подписантов года",
            breadth,
            breadth.get(user_id),
        ),
        item(
            "Ваша подпись была решающей чаще, чем у",
            "подписантов года с тремя и более подписями",
            decisive,
            decisive.get(user_id),
        ),
        item(
            "Собрали транзакций в MyMTLWalletBot больше, чем",
            "пользователей бота в этом году",
            bot,
            bot.get(user_id),
        ),
        item(
            "Создали вопросов и чтений D2 больше, чем",
            "авторов ваших организаций",
            authors,
            authors.get(normalize_username(username)),
        ),
        item(
            "Подписывали ночью чаще, чем",
            "подписантов года",
            night_share,
            night_share.get(user_id),
        ),
    ]
    return [candidate for candidate in candidates if candidate]


def year_title(stats: dict[str, Any]) -> str:
    """Титул по большему из трёх чисел; при равенстве — подписи, потом свои
    транзакции; всё по нулю — «Тихий год»."""
    best = max(TITLES, key=lambda name: stats.get(name) or 0)
    return TITLES[best] if stats.get(best) else "Тихий год"
