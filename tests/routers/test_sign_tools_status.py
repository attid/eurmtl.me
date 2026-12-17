import json
import os

import pytest
from quart import render_template
from stellar_sdk import Account, Keypair, Network, TransactionBuilder

from db.sql_models import Signatures, Signers, Transactions
from services.transaction_service import TransactionService

pytestmark = [pytest.mark.asyncio, pytest.mark.core]

live_only = pytest.mark.skipif(
    not os.getenv("RUN_LIVE_TESTS"), reason="Horizon read only"
)


def envelope_for(key):
    return (
        TransactionBuilder(Account(key, 1), Network.PUBLIC_NETWORK_PASSPHRASE, 100)
        .append_manage_data_op("next_divs_12", "930")
        .set_timeout(3600)
        .build()
    )


async def add_transaction(db_session, keys, threshold):
    """keys — [(Keypair, weight)]; source — первый ключ."""
    source = keys[0][0].public_key
    envelope = envelope_for(source)
    tx = Transactions(
        hash=envelope.hash_hex(),
        description="Q173 dividends",
        body=envelope.to_xdr(),
        source_account=source,
        json=json.dumps(
            {
                source: {
                    "threshold": threshold,
                    "signers": [[key.public_key, weight] for key, weight in keys],
                }
            }
        ),
    )
    db_session.add(tx)
    await db_session.flush()
    signers = []
    for key, _ in keys:
        signer = Signers(
            username=key.public_key[:8],
            public_key=key.public_key,
            signature_hint=key.signature_hint().hex(),
        )
        db_session.add(signer)
        signers.append(signer)
    await db_session.commit()
    return envelope, tx, signers


async def add_signature(db_session, envelope, key, signer, tx):
    envelope.sign(key)
    db_session.add(
        Signatures(
            transaction_hash=tx.hash,
            signer_id=signer.id,
            signature_xdr=envelope.signatures[-1].to_xdr_object().to_xdr(),
        )
    )
    await db_session.commit()


async def login(client, user_id):
    async with client.session_transaction() as session:
        session["user_id"] = user_id
        session["userdata"] = {"id": user_id, "username": "test"}


async def page(client, tx):
    response = await client.get(f"/sign_tools/{tx.hash}")
    assert response.status_code == 200
    return await response.get_data(as_text=True)


async def rendered_page(app, db_session, tx):
    """Страница по статусам сервиса: шаблон в контексте запроса, без выхода в
    Horizon (get_transaction_details ходит туда за состоянием отправки)."""
    status = (await TransactionService(db_session).transactions_by_keys([tx.hash]))[
        tx.hash
    ]
    table = [
        {"threshold": threshold, "sources": source, "has_votes": has, "signers": []}
        for source, has, threshold in status["weights"]
    ]
    async with app.test_request_context(f"/sign_tools/{tx.hash}"):
        return await render_template(
            "tabler_sign_sign.html",
            tx_description="Q173 dividends",
            tx_hash=tx.hash,
            uuid="",
            user_id=0,
            alert=None,
            my_signature=None,
            d2_question=None,
            signers_table=table,
            publish_state=(0, "Unknown"),
            tx_body=tx.body,
            bad_signers=set(),
            signatures=[],
            admin_weight=0,
        )


async def test_zero_threshold_page_waits_for_one_signature(app, db_session):
    """Порог 0 — не «подпись не нужна»: сеть без единственной подписи аккаунта
    отвечает tx_bad_auth. Без подписи страница собирает подписи, с подписью —
    готова к отправке; вес показывается реальный (0 / 0, 1 / 0)."""
    key = Keypair.random()
    envelope, tx, signers = await add_transaction(db_session, [(key, 1)], 0)

    body = await rendered_page(app, db_session, tx)
    assert "Collecting signatures" in body and "Ready to send" not in body
    assert 'btn-primary" data-bs-toggle="modal"' in body
    assert 'btn-ghost-secondary">Send to Stellar' in body
    assert "No weight required" not in body
    assert '<strong class="">0 / 0</strong>' in body

    await add_signature(db_session, envelope, key, signers[0], tx)

    body = await rendered_page(app, db_session, tx)
    assert "Ready to send" in body and "Collecting signatures" not in body
    assert 'btn-primary order-first">Send to Stellar' in body
    assert '<strong class="text-success">1 / 0</strong>' in body


@pytest.mark.live
@live_only
async def test_status_follows_my_signature(client, db_session):
    keys = [Keypair.random() for _ in range(3)]
    envelope, tx, signers = await add_transaction(
        db_session, [(key, weight) for key, weight in zip(keys, (3, 4, 4))], 5
    )
    signers[0].tg_id = 12
    await db_session.commit()

    body = await page(client, tx)
    assert "my-signature" not in body

    await login(client, 12)
    body = await page(client, tx)
    assert "Your signature is pending" in body and "Your weight: 3" in body
    assert "my-signature bg-warning-lt" in body
    assert 'btn-primary" data-bs-toggle="modal"' in body

    for index in (1, 2):
        await add_signature(db_session, envelope, keys[index], signers[index], tx)
    body = await page(client, tx)
    assert "Your signature is optional" in body and "my-signature bg-info-lt" in body

    await add_signature(db_session, envelope, keys[0], signers[0], tx)
    body = await page(client, tx)
    assert "You have signed" in body and "my-signature bg-success-lt" in body
    assert "Your weight: 3" in body and "Waiting for" not in body


@pytest.mark.live
@live_only
async def test_sign_button_is_secondary_once_i_signed(client, db_session):
    keys = [Keypair.random() for _ in range(2)]
    envelope, tx, signers = await add_transaction(
        db_session, [(keys[0], 3), (keys[1], 10)], 10
    )
    signers[0].tg_id = 12
    await db_session.commit()
    await login(client, 12)

    assert 'btn-primary" data-bs-toggle="modal"' in await page(client, tx)

    await add_signature(db_session, envelope, keys[0], signers[0], tx)
    body = await page(client, tx)
    assert "You have signed" in body and "Collecting signatures" in body
    assert 'btn-primary" data-bs-toggle="modal"' not in body
    assert 'data-bs-target="#signModal">Sign transaction</button>' in body


@pytest.mark.live
@live_only
async def test_status_for_user_without_keys(client, db_session):
    key = Keypair.random()
    _, tx, _ = await add_transaction(db_session, [(key, 1)], 1)
    await login(client, 99)

    body = await page(client, tx)
    assert "You are not a signer" in body and "my-signature bg-secondary-lt" in body
    assert "Your weight" not in body


@pytest.mark.live
@live_only
async def test_status_names_waiting_key(client, db_session):
    keys = [Keypair.random() for _ in range(3)]
    envelope, tx, signers = await add_transaction(
        db_session, [(key, weight) for key, weight in zip(keys, (3, 4, 4))], 5
    )
    signers[0].tg_id = signers[2].tg_id = 12
    await db_session.commit()
    await login(client, 12)

    body = await page(client, tx)
    assert "Your signature is pending · 0 of 2 keys" in body
    assert "Your weight: 7" in body and body.count("Waiting for") == 2

    await add_signature(db_session, envelope, keys[0], signers[0], tx)
    body = await page(client, tx)
    assert "Your signature is pending · 1 of 2 keys" in body
    waiting = keys[2].public_key
    assert body.count("Waiting for") == 1
    assert f">{waiting[:5]}…{waiting[-5:]}</a> · 4" in body


@pytest.mark.live
@live_only
async def test_sign_block_has_quick_variants_for_remembered_method(client, db_session):
    """Блок подписания: кнопка по умолчанию «Sign transaction» (разметка прежняя)
    и рядом скрытые быстрые элементы для запомненного способа (localStorage):
    три внешние кнопки, форма на месте для вставки XDR и ключа, «Other ways…»;
    окно способов с пятью кнопками на месте."""
    keys = [Keypair.random() for _ in range(2)]
    envelope, tx, signers = await add_transaction(
        db_session, [(keys[0], 3), (keys[1], 10)], 10
    )
    signers[0].tg_id = 12
    await db_session.commit()
    await login(client, 12)

    body = await page(client, tx)
    assert 'data-bs-target="#signModal">Sign transaction</button>' in body
    for method in ("mmwb", "sep07", "lab"):
        assert f'hidden data-sign-method="{method}"' in body
    assert "Sign with MyMTLWalletBot ↗" in body
    assert "Sign with wallet / SEP-07" in body
    assert "Sign in Stellar Laboratory ↗" in body
    assert 'id="quickForm" class="sign-quick" hidden' in body
    assert 'id="q_private_key"' in body and 'id="q_tx_body" name="tx_body"' in body
    assert "Other ways…" in body and "data-sign-other" in body
    assert "localStorage.setItem('signMethod'" in body
    for label in ("MyMTLWalletBot ↗", "Wallet / SEP-07", "Stellar Laboratory ↗"):
        assert label in body
    assert "Paste signed XDR" in body and "Sign with private key" in body
