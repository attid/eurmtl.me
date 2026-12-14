"""Обратная ссылка «транзакция → вопрос» на странице Sign Tools — на стенде без моков.

Идентичности сида: itolstov (1837984392) — секретарь PFM; goramember (24680) —
подписант GORA без доступа к PFM. Маркер live — страница Sign Tools проверяет
Horizon через общий HTTP-сеанс, который в pytest не поднимается.
"""

import json
import os

import pytest
from stellar_sdk import Account, Keypair, Network, TransactionBuilder

from db.sql_models import Transactions

pytestmark = [pytest.mark.asyncio, pytest.mark.live]

live_only = pytest.mark.skipif(
    not os.getenv("RUN_LIVE_TESTS"), reason="Horizon read only"
)
PFM2_R1 = "aaaabbbbccccddddeeeeffff00005555"  # PFM вопрос 2 «Купить сервер для ноды», чтение 1
TITLE = "Купить сервер для ноды"
SECRETARY = {"id": 1837984392, "username": "itolstov"}
GORA_SIGNER = {"id": 24680, "username": "goramember"}


def _transaction(d2_uuid: str | None) -> Transactions:
    key = Keypair.random()
    envelope = (
        TransactionBuilder(
            Account(key.public_key, 1), Network.PUBLIC_NETWORK_PASSPHRASE, 100
        )
        .append_manage_data_op("next_divs_1", "901")
        .set_timeout(3600)
        .build()
    )
    return Transactions(
        hash=envelope.hash_hex(),
        body=envelope.to_xdr(),
        source_account=key.public_key,
        description="Linked",
        d2_uuid=d2_uuid,
        json=json.dumps(
            {
                key.public_key: {
                    "threshold": 1,
                    "signers": [[key.public_key, 1, key.signature_hint().hex()]],
                }
            }
        ),
    )


async def _page(client, tx: Transactions) -> str:
    response = await client.get(f"/sign_tools/{tx.hash}")
    assert response.status_code == 200
    return await response.get_data(as_text=True)


async def _login(client, user: dict) -> None:
    async with client.session_transaction() as session:
        session["userdata"] = user
        session["user_id"] = user["id"]


@live_only
async def test_question_link_shows_only_with_org_access(client, db_session, d2_stand):
    linked, plain = _transaction(PFM2_R1), _transaction(None)
    db_session.add_all([linked, plain])
    await db_session.commit()

    page = await _page(client, linked)  # аноним
    assert TITLE not in page and "/d2/" + PFM2_R1 not in page

    await _login(client, GORA_SIGNER)
    assert TITLE not in await _page(client, linked)

    await _login(client, SECRETARY)
    page = await _page(client, linked)
    assert '<span class="badge bg-primary-lt">PFM</span>' in page
    assert f'href="/d2/{PFM2_R1}">Вопрос №2 · {TITLE}</a>' in page
    assert "чтение 1" in page and "В Telegram ↗" in page

    assert TITLE not in await _page(client, plain)
