"""Страница итогов 2026 (/2026): числа авторизованного пользователя из базы,
заглушка гостю и строки D2 из Grist-двойника. Без моков: настоящие XDR из
TransactionBuilder и настоящие подписи."""

import json
import re
from datetime import datetime
from uuid import uuid4

import pytest
from stellar_sdk import (
    Account,
    Asset,
    Keypair,
    Network,
    TransactionBuilder,
)

from db.sql_models import Alerts, MMWBTransactions, Signatures, Signers, Transactions
from services import year_stats
from services.year_stats import collect_year_stats, count_d2_rows, year_title

ISSUER = Keypair.random().public_key
EURMTL = Asset("EURMTL", ISSUER)


def build(source: str, sequence: int, *operations) -> str:
    """XDR транзакции с операциями; operations — функции(builder) → builder."""
    builder = TransactionBuilder(
        Account(source, sequence), Network.PUBLIC_NETWORK_PASSPHRASE, 100
    ).set_timeout(3600)
    for operation in operations:
        builder = operation(builder)
    return builder.build().to_xdr()


def pay(destination, amount, asset=None):
    return lambda builder: builder.append_payment_op(
        destination, asset or Asset.native(), amount
    )


def path_receive(destination, send_asset, send_max, dest_asset, dest_amount):
    return lambda builder: builder.append_path_payment_strict_receive_op(
        destination, send_asset, send_max, dest_asset, dest_amount, [Asset.native()]
    )


def path_send(destination, send_asset, send_amount, dest_asset, dest_min):
    return lambda builder: builder.append_path_payment_strict_send_op(
        destination, send_asset, send_amount, dest_asset, dest_min, [Asset.native()]
    )


def snapshot(*accounts) -> str:
    """Снимок подписантов: accounts — (адрес, порог, [(ключ, вес)])."""
    return json.dumps(
        {
            address: {
                "threshold": threshold,
                "signers": [
                    [key.public_key, weight, key.signature_hint().hex()]
                    for key, weight in signers
                ],
            }
            for address, threshold, signers in accounts
        }
    )


class Seed:
    """Транзакции, подписи, ключи одного пользователя (Telegram id 12)."""

    me_a, me_b = Keypair.random(), Keypair.random()
    other, ghost = Keypair.random(), Keypair.random()

    def __init__(self, db_session):
        self.db = db_session
        self.signers = {}

    async def signer(self, key: Keypair, tg_id=None) -> Signers:
        if key.public_key not in self.signers:
            row = Signers(
                username=key.public_key[:8],
                public_key=key.public_key,
                signature_hint=key.signature_hint().hex(),
                tg_id=tg_id,
            )
            self.db.add(row)
            await self.db.flush()
            self.signers[key.public_key] = row
        return self.signers[key.public_key]

    async def transaction(
        self,
        envelope_xdr: str,
        *,
        added: datetime,
        state: int,
        sources: str,
        owner_id=None,
        d2_uuid=None,
    ) -> str:
        from stellar_sdk import TransactionEnvelope

        tx_hash = TransactionEnvelope.from_xdr(
            envelope_xdr, network_passphrase=Network.PUBLIC_NETWORK_PASSPHRASE
        ).hash_hex()
        self.db.add(
            Transactions(
                hash=tx_hash,
                description=f"tx {tx_hash[:6]}",
                body=envelope_xdr,
                json=sources,
                state=state,
                add_dt=added,
                owner_id=owner_id,
                d2_uuid=d2_uuid,
            )
        )
        await self.db.flush()
        return tx_hash

    async def signature(
        self, envelope_xdr: str, tx_hash: str, key: Keypair, at: datetime, hidden=0
    ):
        from stellar_sdk import TransactionEnvelope

        envelope = TransactionEnvelope.from_xdr(
            envelope_xdr, network_passphrase=Network.PUBLIC_NETWORK_PASSPHRASE
        )
        envelope.sign(key)
        signer = await self.signer(
            key,
            12 if key in (self.me_a, self.me_b) else 13 if key is self.other else None,
        )
        self.db.add(
            Signatures(
                signature_xdr=envelope.signatures[-1].to_xdr_object().to_xdr(),
                transaction_hash=tx_hash,
                signer_id=signer.id,
                add_dt=at,
                hidden=hidden,
            )
        )


async def seed_year(db_session) -> dict:
    """Год пользователя 12:

    - T1 (10.03, отправлена): другой подписал в 11:00, я в 12:00 — моя подпись
      замкнула порог 2; платежи 123456789 EURMTL и 100 XLM;
    - T2 (12.03, ждёт): только моя подпись в 08:05 — замкнула порог 1;
    - T3 (12.03, отменена): другой в 20:10 замкнул, я подписал 13.03 в 09:00;
    - T4 (14.03, отправлена): порог 0, моя подпись в 23:45 замкнула; 0.5 XLM
      и SetOptions (прочая операция);
    - T5: моя подпись 31.12.2025 — вне года; T6: моя подпись скрыта;
    - T7, T8: подписи пользователя 13 и ключа без Telegram id;
    - O1 (01.05, отправлена, чтение D2), O2 (ждёт), O3 (не исполнена) — мои;
      O4 добавлена в 2025 — вне года. O1: 1 EURMTL и создание счёта на 50 XLM.
    """
    seed = Seed(db_session)
    source = Keypair.random().public_key
    dest = [Keypair.random().public_key for _ in range(3)]
    me_a, me_b, other, ghost = seed.me_a, seed.me_b, seed.other, seed.ghost
    hashes = {}
    cases = [
        (
            "T1",
            build(
                source,
                1,
                pay(dest[0], "123456789", EURMTL),
                pay(dest[1], "100"),
            ),
            datetime(2026, 3, 10, 10, 0),
            2,
            snapshot((source, 2, [(me_a, 1), (other, 1), (ghost, 1)])),
            [
                (other, datetime(2026, 3, 10, 11, 0)),
                (me_a, datetime(2026, 3, 10, 12, 0)),
            ],
        ),
        (
            "T2",
            build(source, 2, pay(dest[0], "5")),
            datetime(2026, 3, 12, 8, 0),
            0,
            snapshot((Keypair.random().public_key, 1, [(me_b, 1), (other, 1)])),
            [(me_b, datetime(2026, 3, 12, 8, 5))],
        ),
        (
            "T3",
            build(source, 3, pay(dest[0], "7")),
            datetime(2026, 3, 12, 20, 0),
            3,
            snapshot((source, 1, [(me_a, 1), (other, 1)])),
            [
                (other, datetime(2026, 3, 12, 20, 10)),
                (me_a, datetime(2026, 3, 13, 9, 0)),
            ],
        ),
        (
            "T4",
            build(
                source,
                4,
                pay(dest[0], "0.5"),
                lambda builder: builder.append_set_options_op(master_weight=0),
            ),
            datetime(2026, 3, 14, 23, 30),
            2,
            snapshot((Keypair.random().public_key, 0, [(me_a, 1)])),
            [(me_a, datetime(2026, 3, 14, 23, 45))],
        ),
        (
            "T5",
            build(source, 5, pay(dest[0], "9")),
            datetime(2025, 12, 30),
            2,
            snapshot((Keypair.random().public_key, 1, [(me_a, 1)])),
            [(me_a, datetime(2025, 12, 31, 23, 0))],
        ),
        (
            "T6",
            build(source, 6, pay(dest[0], "9")),
            datetime(2026, 4, 1, 10, 0),
            1,
            snapshot((Keypair.random().public_key, 1, [(me_a, 1)])),
            [(me_a, datetime(2026, 4, 1, 11, 0), 1)],
        ),
        (
            "T7",
            build(source, 7, pay(dest[0], "9")),
            datetime(2026, 5, 5, 10, 0),
            2,
            snapshot((Keypair.random().public_key, 3, [(other, 1), (ghost, 2)])),
            [
                (ghost, datetime(2026, 5, 5, 11, 0)),
                (other, datetime(2026, 5, 5, 12, 0)),
            ],
        ),
        (
            "T8",
            build(source, 8, pay(dest[0], "9")),
            datetime(2026, 5, 6, 10, 0),
            2,
            snapshot((Keypair.random().public_key, 1, [(ghost, 1)])),
            [(ghost, datetime(2026, 5, 6, 12, 0))],
        ),
        (
            "O1",
            build(
                source,
                9,
                pay(dest[0], "1", EURMTL),
                lambda builder: builder.append_create_account_op(dest[2], "50"),
            ),
            datetime(2026, 5, 1, 9, 0),
            2,
            snapshot((Keypair.random().public_key, 2, [(other, 1), (ghost, 1)])),
            [
                (other, datetime(2026, 5, 1, 12, 0)),
                (ghost, datetime(2026, 5, 1, 13, 0)),
            ],
        ),
        (
            "O2",
            build(source, 10, pay(dest[0], "2")),
            datetime(2026, 6, 1),
            1,
            snapshot((Keypair.random().public_key, 1, [(other, 1)])),
            [],
        ),
        (
            "O3",
            build(source, 11, pay(dest[0], "3")),
            datetime(2026, 6, 2),
            10,
            snapshot((Keypair.random().public_key, 1, [(other, 1)])),
            [],
        ),
        (
            "O4",
            build(source, 12, pay(dest[0], "4")),
            datetime(2025, 7, 1),
            2,
            snapshot((Keypair.random().public_key, 1, [(other, 1)])),
            [],
        ),
    ]
    for name, xdr, added, state, sources, signatures in cases:
        own = name.startswith("O")
        tx_hash = await seed.transaction(
            xdr,
            added=added,
            state=state,
            sources=sources,
            owner_id=12 if own else None,
            d2_uuid="f" * 32 if name == "O1" else None,
        )
        hashes[name] = tx_hash
        for key, at, *hidden in signatures:
            await seed.signature(xdr, tx_hash, key, at, hidden[0] if hidden else 0)
    for at in (datetime(2026, 2, 1), datetime(2026, 8, 1), datetime(2025, 1, 1)):
        db_session.add(MMWBTransactions(tg_id=12, json="{}", dt=at))
    db_session.add(Alerts(tg_id=12, transaction_hash=hashes["T1"]))
    await db_session.commit()
    return {**hashes, "source": source}


async def login(client, user_id, username):
    async with client.session_transaction() as session:
        session["user_id"] = user_id
        session["userdata"] = {"id": user_id, "username": username}


@pytest.mark.asyncio
async def test_stats_from_database(db_session):
    hashes = await seed_year(db_session)

    stats = await collect_year_stats(db_session, 12)

    assert stats["signed_transactions"] == 4 and stats["signatures"] == 4
    assert stats["months"] == [0, 0, 4, 0, 0, 0, 0, 0, 0, 0, 0, 0]
    # всего подписей года — 11: мои 4, пользователя 13 — 3, ключа без Telegram id — 2,
    # ещё 2 — на моей O1
    assert stats["total_signatures"] == 11 and stats["signers"] == 2
    assert stats["place"] == 1 and round(stats["share"], 1) == 36.4
    assert stats["closing"] == 3  # T1, T2, T4
    assert (stats["sent"], stats["waiting"], stats["failed"]) == (2, 1, 1)
    assert stats["account"] == (hashes["source"], 2)  # T1 и T3
    assert stats["avg_delay"] == "3 ч 50 мин" and stats["min_delay"] == "5 мин"
    assert stats["daytime"] == "утром"  # T2, T3 против одного днём и одного вечером
    assert stats["first_date"] == "10 марта" and stats["last_date"] == "14 марта"
    assert stats["streak"] == 3  # 12, 13, 14 марта
    assert (
        stats["added"],
        stats["added_sent"],
        stats["added_waiting"],
        stats["added_failed"],
    ) == (3, 1, 1, 1)
    assert stats["added_signers"] == 2 and stats["added_d2"] == 1
    assert stats["amounts"] == [("EURMTL", "123\u00a0456\u00a0790"), ("XLM", "150.5")]
    assert stats["other_ops"] == 1
    assert stats["keys"] == 2 and stats["top_key"] == (Seed.me_a.public_key, 3)
    assert stats["bot"] == 2 and stats["alerts"] == 1


@pytest.mark.asyncio
async def test_amounts_count_path_payments_to_destination(db_session):
    """Path-платежи считаются стороне получателя: строгий приём — dest_amount,
    строгий отпуск — dest_min. В проде страница падала на несуществующем
    destination_asset: ветка была без теста."""
    seed = Seed(db_session)
    source = Keypair.random().public_key
    dest = Keypair.random().public_key
    usd = Asset("USD", ISSUER)
    xdr = build(
        source,
        1,
        pay(dest, "100"),
        path_receive(dest, EURMTL, "10", usd, "2"),
        path_send(dest, EURMTL, "5", usd, "1.5"),
        lambda builder: builder.append_create_account_op(
            Keypair.random().public_key, "50"
        ),
    )
    tx_hash = await seed.transaction(
        xdr,
        added=datetime(2026, 7, 1, 10, 0),
        state=2,
        sources=snapshot((source, 1, [(seed.me_a, 1)])),
    )
    await seed.signature(xdr, tx_hash, seed.me_a, datetime(2026, 7, 1, 11, 0))
    await db_session.commit()

    stats = await collect_year_stats(db_session, 12)

    assert stats["amounts"] == [("USD", "3.5"), ("XLM", "150")]
    assert stats["other_ops"] == 0


@pytest.mark.asyncio
async def test_year_is_empty_for_user_without_activity(db_session):
    await seed_year(db_session)

    stats = await collect_year_stats(db_session, 99)

    assert stats["signed_transactions"] == 0 and stats["place"] is None
    assert stats["share"] == 0 and stats["account"] is None
    assert stats["avg_delay"] is None and stats["first_date"] is None
    assert stats["streak"] == 0 and stats["amounts"] == []


def card(body: str, caption: str) -> str:
    """Число карточки по её подписи."""
    match = re.search(
        re.escape(caption) + r"</div>\s*<div class=\"h2 mb-0\">(.*?)</div>", body, re.S
    )
    assert match, caption
    return re.sub(r"<[^>]+>", "", match.group(1)).strip()


@pytest.mark.asyncio
async def test_page_shows_my_numbers(client, db_session, d2_stand):
    """Авторизованная страница читает и Grist (строки D2) — только через двойник."""
    await seed_year(db_session)
    await login(client, 12, "test")

    response = await client.get("/2026")
    body = await response.get_data(as_text=True)

    assert response.status_code == 200 and "Вы не авторизованы" not in body
    assert "Подписант года" in body
    assert card(body, "Подписали транзакций") == "4"
    assert card(body, "Доля всех подписей года") == "36,4 %"
    assert "из 11 на сайте" in body
    assert card(body, "Место среди подписантов года") == "1-е из 2"
    assert card(body, "Сколько раз ваша подпись сделала транзакцию готовой") == "3"
    assert card(body, "От добавления до вашей подписи") == "3 ч 50 мин"
    assert "рекорд 5 мин" in body and "последняя — 14 марта" in body
    assert card(body, "Добавили транзакций") == "3"
    assert card(body, "Собрали транзакций в MyMTLWalletBot") == "2"
    assert "123\u00a0456\u00a0790" in body and ">XLM<" in body
    assert "Прочих операций — 1" in body


@pytest.mark.asyncio
async def test_guest_sees_only_not_authorized(client):
    response = await client.get("/2026")
    body = await response.get_data(as_text=True)

    assert response.status_code == 200 and "Вы не авторизованы" in body
    assert "Подписали транзакций" not in body and "Тихий год" not in body
    assert (await client.get("/2027")).status_code == 404
    # Битая сессия (id не число) — как гость.
    await login(client, "abc", "test")
    body = await (await client.get("/2026")).get_data(as_text=True)
    assert "Вы не авторизованы" in body and "Подписали транзакций" not in body


def test_title_and_d2_rows_follow_largest_number():
    assert year_title({"signed_transactions": 3, "added": 2, "d2_created": 5}) == (
        "Автор вопросов"
    )
    assert year_title({"signed_transactions": 2, "added": 2}) == "Подписант года"
    assert year_title({"signed_transactions": 0, "added": 0, "d2_created": 0}) == (
        "Тихий год"
    )
    questions = [{"id": 1, "ORG": "PFM"}, {"id": 2, "ORG": "GORA"}, {"id": 3}]
    rows = [
        {"QUESTION_ID": 1, "CREATED_BY": "@itolstov", "CREATED_AT": "2026-10-07 22:00"},
        {"QUESTION_ID": 1, "CREATED_BY": "Itolstov", "CREATED_AT": "2025-12-31"},
        {"QUESTION_ID": 1, "CREATED_BY": "someone", "CREATED_AT": "2026-10-07"},
        {"QUESTION_ID": 2, "CREATED_BY": "itolstov", "CREATED_AT": "2026-10-08"},
        {"QUESTION_ID": 2, "CREATED_BY": "itolstov", "CREATED_AT": "сегодня"},
        {"QUESTION_ID": 3, "CREATED_BY": "itolstov", "CREATED_AT": "2026-10-09"},
    ]
    # GORA не видна; вопрос без ORG — организация по умолчанию (PFM), она видна.
    assert count_d2_rows(questions, rows, {"PFM"}, "itolstov") == 2
    assert count_d2_rows(questions, rows, {"GORA", "PFM"}, "@itolstov") == 3
    assert count_d2_rows(questions, rows, {"PFM"}, "@other") == 0
    assert year_stats.DEFAULT_ORG_NAME == "PFM"


@pytest.mark.asyncio
async def test_page_counts_d2_rows_from_grist_for_visible_orgs(
    client, db_session, d2_stand
):
    """Строки D2 — из Grist по видимим организациям: пользователь 24680 —
    подписант MAIN_ADDRESS организации GORA и не секретарь, видит только её."""
    from other.grist_tools import MTLGrist, grist_manager
    from routers.decision import _d2_invalidate_cache

    for question_id, author, created in [
        (5, "@gora_user", "2026-07-01T10:00:00+00:00"),
        (5, "Gora_User", "2025-12-31T23:00:00+00:00"),
        (5, "@someone", "2026-07-02T10:00:00+00:00"),
        (2, "@gora_user", "2026-07-03T10:00:00+00:00"),
    ]:
        await grist_manager.post_data(
            MTLGrist.QUESTION_DATA,
            {
                "records": [
                    {
                        "fields": {
                            "QUESTION_ID": question_id,
                            "READING": 2,
                            "UUID": uuid4().hex,
                            "BODY": "текст",
                            "EXTRA": "",
                            "STATUS": "❗️ #active",
                            "CREATED_BY": author,
                            "CREATED_AT": created,
                        }
                    }
                ]
            },
        )
    _d2_invalidate_cache()
    await login(client, 24680, "gora_user")

    response = await client.get("/2026")
    body = await response.get_data(as_text=True)

    assert response.status_code == 200
    assert "Автор вопросов" in body  # единственное число года
    assert card(body, "Создали вопросов и чтений D2") == "1"
