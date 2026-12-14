"""Привязка транзакций к чтению D2 (t_transactions.d2_uuid) — на стенде без моков:
Grist-двойник и Telegram-двойник по HTTP, публикация и правка поста идут настоящим путём.

Идентичность сида: itolstov (1837984392) — секретарь PFM, вопрос PFM №2 (id 2)
с опубликованным чтением 1.
"""

import pytest
from sqlalchemy import select
from stellar_sdk import Account, Keypair, Network, TransactionBuilder

from db.sql_models import Transactions
from other.grist_tools import MTLGrist, grist_manager
from routers.decision import _d2_invalidate_cache

pytestmark = [pytest.mark.asyncio, pytest.mark.core]

SECRETARY = {"id": 1837984392, "username": "itolstov"}
READING = "f" * 32
ACTIVE = "❗️ #active"
DONE = "✅ #done"


def _envelope(source: str, sequence: int):
    return (
        TransactionBuilder(
            Account(source, sequence), Network.PUBLIC_NETWORK_PASSPHRASE, 100
        )
        .append_manage_data_op(f"next_divs_{sequence}", str(900 + sequence))
        .set_timeout(3600)
        .build()
    )


async def _transactions(db_session):
    """Первая транзакция связывается полным хешем, вторая — 32-символьным uuid."""
    source = Keypair.random().public_key
    rows = []
    for sequence, uuid in ((1, "1" * 32), (2, "b" * 32)):
        envelope = _envelope(source, sequence)
        rows.append(
            Transactions(
                hash=envelope.hash_hex(),
                body=envelope.to_xdr(),
                uuid=uuid,
                description=f"tx {sequence}",
                source_account=source,
                json="{}",
            )
        )
    db_session.add_all(rows)
    await db_session.commit()
    return rows


async def _add_reading(uuid: str, reading: int, body: str, status: str = ACTIVE):
    await grist_manager.post_data(
        MTLGrist.QUESTION_DATA,
        {
            "records": [
                {
                    "fields": {
                        "QUESTION_ID": 2,
                        "READING": reading,
                        "UUID": uuid,
                        "BODY": body,
                        "EXTRA": "",
                        "STATUS": status,
                        "CREATED_BY": "@itolstov",
                        "CREATED_AT": "2026-12-13T00:00:00+00:00",
                    }
                }
            ]
        },
    )
    _d2_invalidate_cache()


async def _links(db_session):
    rows = await db_session.execute(
        select(Transactions.hash, Transactions.d2_uuid).where(
            Transactions.uuid.in_(["1" * 32, "b" * 32])
        )
    )
    return {row.hash: row.d2_uuid for row in rows}


async def _save(client, d2_stand, body: str, status: str):
    title = next(q for q in d2_stand.rows("QUESTIONS") if q["id"] == 2)["TITLE"]
    return await client.post(
        f"/d2/{READING}",
        form={
            "short_subject": title,
            "inquiry": body,
            "status": status,
            "reading": "2",
        },
    )


async def test_published_reading_links_its_transactions(client, db_session, d2_stand):
    first, second = await _transactions(db_session)
    async with client.session_transaction() as session:
        session["userdata"] = SECRETARY
        session["user_id"] = SECRETARY["id"]
        session["d2_org"] = "PFM"

    body = (
        f'<p>Подписать <a href="https://eurmtl.me/sign_tools/{first.hash}">первую</a>'
        f" и /sign_tools/{second.uuid}</p>"
    )
    await _add_reading(READING, 2, body)
    response = await client.post(f"/d2/{READING}/publish")
    assert response.status_code == 302
    assert await _links(db_session) == {first.hash: READING, second.hash: READING}

    # Правка опубликованного чтения: вторая ссылка ушла из текста — отвязали, первую не трогали.
    response = await _save(client, d2_stand, f"<p>/sign_tools/{first.hash}</p>", ACTIVE)
    assert response.status_code == 302
    assert await _links(db_session) == {first.hash: READING, second.hash: None}

    # Закрытие вопроса: в тексте нет ссылок, но привязку закрытого чтения не трогаем.
    response = await _save(client, d2_stand, "<p>Исполнено</p>", DONE)
    assert response.status_code == 302
    assert await _links(db_session) == {first.hash: READING, second.hash: None}
