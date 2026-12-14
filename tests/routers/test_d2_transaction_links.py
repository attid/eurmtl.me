"""Привязка транзакций к чтению D2 (t_transactions.d2_uuid) — на стенде без моков:
Grist-двойник и Telegram-двойник по HTTP, публикация и правка поста идут настоящим путём.

Идентичность сида: itolstov (1837984392) — секретарь PFM, вопрос PFM №2 (id 2)
с опубликованным чтением 1.
"""

import json

import pytest
from sqlalchemy import select
from stellar_sdk import Account, Keypair, Network, TransactionBuilder

from db.sql_models import Signatures, Signers, Transactions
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
    """Две транзакции одного счёта с порогом 1: у первой есть подпись (готова),
    у второй нет (0 / 1). Первая связывается полным хешем, вторая — 32-символьным uuid."""
    source = Keypair.random()
    public = source.public_key
    hint = source.signature_hint().hex()
    snapshot = json.dumps({public: {"threshold": 1, "signers": [[public, 1, hint]]}})
    signer = Signers(username="signer", public_key=public, signature_hint=hint)
    db_session.add(signer)
    await db_session.flush()
    rows = []
    for sequence, uuid in ((1, "1" * 32), (2, "b" * 32)):
        envelope = _envelope(public, sequence)
        row = Transactions(
            hash=envelope.hash_hex(),
            body=envelope.to_xdr(),
            uuid=uuid,
            description=f"tx {sequence}",
            source_account=public,
            json=snapshot,
        )
        rows.append(row)
        if sequence == 1:
            envelope.sign(source)
            db_session.add(
                Signatures(
                    transaction_hash=row.hash,
                    signer_id=signer.id,
                    signature_xdr=envelope.signatures[-1].to_xdr_object().to_xdr(),
                )
            )
    db_session.add_all(rows)
    await db_session.commit()
    return rows


async def _list(client, query_string=None):
    response = await client.get("/d2/fragment/edit", query_string=query_string)
    assert response.status_code == 200
    return await response.get_data(as_text=True)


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

    # Список вопросов: под темой — ход подписания каждой транзакции чтения.
    page = await _list(client)
    row = page[page.index("Купить сервер для ноды") :]
    row = row[: row.index("</tr>")]  # строка вопроса №2 целиком
    assert f'/sign_tools/{first.hash}" class="tname">tx 1</a>' in row
    assert "1 / 1" in row and "Готова к отправке" in row
    assert f'/sign_tools/{second.hash}" class="tname">tx 2</a>' in row
    assert "0 / 1" in row and "Сбор подписей" in row
    ready = await _list(client, {"status": "ready", "status_changed": "1"})
    assert "Купить сервер для ноды" in ready and "/sign_tools/" + first.hash in ready
    # Вопрос без готовых транзакций в фильтр не попадает.
    assert "Обновить сайт фонда" not in ready

    # Редактор чтения: панель «Транзакции» — справочно, те же карточки; анониму её нет.
    editor = await client.get(f"/d2/{READING}")
    assert editor.status_code == 200
    page = await editor.get_data(as_text=True)
    assert (
        "Транзакции" in page
        and '<span class="badge bg-secondary-lt ms-auto">0 / 2</span>' in page
    )
    assert (
        f'/sign_tools/{first.hash}" class="tname">tx 1</a>' in page
        and "Готова к отправке" in page
    )

    # Правка опубликованного чтения: вторая ссылка ушла из текста — отвязали, первую не трогали.
    response = await _save(client, d2_stand, f"<p>/sign_tools/{first.hash}</p>", ACTIVE)
    assert response.status_code == 302
    assert await _links(db_session) == {first.hash: READING, second.hash: None}

    # Закрытие вопроса: в тексте нет ссылок, но привязку закрытого чтения не трогаем.
    response = await _save(client, d2_stand, "<p>Исполнено</p>", DONE)
    assert response.status_code == 302
    assert await _links(db_session) == {first.hash: READING, second.hash: None}
    closed = await _list(client, {"status": DONE, "status_changed": "1"})
    assert "Купить сервер для ноды" in closed and "/sign_tools/" not in closed
