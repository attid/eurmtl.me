import json
import re
from datetime import datetime
from html.parser import HTMLParser

import pytest
from stellar_sdk import Account, Keypair, Network, TransactionBuilder

from db.sql_models import Signatures, Signers, Transactions
from services.transaction_service import TransactionService

pytestmark = [pytest.mark.asyncio, pytest.mark.core]


class PageLinks(HTMLParser):
    def __init__(self, body):
        super().__init__()
        self.links = {}
        self.feed(body)

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "a" and "rel" in attributes:
            self.links[attributes["rel"]] = attributes["href"]


def envelope_for(key, sequence=1):
    return (
        TransactionBuilder(
            Account(key, sequence), Network.PUBLIC_NETWORK_PASSPHRASE, 100
        )
        .append_manage_data_op("next_divs_12", "930")
        .set_timeout(3600)
        .build()
    )


async def test_weight_by_source_includes_other_signers_under_filter(client, db_session):
    keys = [Keypair.random() for _ in range(3)]
    a, b, c = [key.public_key for key in keys]
    envelope = envelope_for(a)
    description = "Q173 dividends and a very long description beyond thirty characters"
    tx = Transactions(
        hash=envelope.hash_hex(),
        description=description,
        source_account=a,
        body=envelope.to_xdr(),
        json=json.dumps(
            {
                a: {"threshold": 5, "signers": [[a, 3], [b, 4]]},
                b: {"threshold": 9, "signers": [[b, 4], [c, 5]]},
            }
        ),
    )
    db_session.add(tx)
    for index, key in enumerate(keys):
        signer = Signers(
            username=f"signer{index}",
            public_key=key.public_key,
            signature_hint=key.signature_hint().hex(),
        )
        db_session.add(signer)
        await db_session.flush()
        envelope.sign(key)
        db_session.add(
            Signatures(
                transaction_hash=tx.hash,
                signer_id=signer.id,
                signature_xdr=envelope.signatures[-1].to_xdr_object().to_xdr(),
                hidden=int(index == 2),
            )
        )
    await db_session.commit()
    response = await client.get("/sign_all?signer_address=" + a)
    body = await response.get_data(as_text=True)
    assert response.status_code == 200
    assert description in body and f"/sign_tools/{tx.hash}" in body
    assert "7 / 5" in body and "4 / 9" in body
    assert "2 signatures" in body
    assert 'name="signer_address"' not in body
    assert "sign_tools.js" not in body


async def test_filtered_pagination_keeps_query_in_both_directions(client, db_session):
    key = Keypair.random().public_key
    xdr = envelope_for(key).to_xdr()
    for i in range(101):
        db_session.add(
            Transactions(
                hash=f"{i:064x}",
                description=f"Q & + {i}",
                source_account=key,
                owner_id=12,
                add_dt=datetime(2026, 12, 1),
                state=2,
                body=xdr,
            )
        )
    await db_session.commit()
    async with client.session_transaction() as session:
        session["user_id"] = 12
        session["userdata"] = {"id": 12, "username": "test"}
    first = await client.get(
        "/sign_all",
        query_string={
            "status": "2",
            "my_transactions": "on",
            "text": "Q & +",
            "source_account": key,
            "awaiting": "on",
        },
    )
    page = await first.get_data(as_text=True)
    assert page.count('class="tx-item"') == 100
    links = PageLinks(page).links
    assert "prev" not in links
    assert "awaiting=on" in links["next"]
    second = await client.get(links["next"])
    last = await second.get_data(as_text=True)
    assert last.count('class="tx-item"') == 1
    assert 'value="Q &amp; +"' in last and 'value="2" selected' in last
    assert 'name="my_transactions" checked' in last and f'value="{key}"' in last
    assert 'name="awaiting" checked' in last
    assert "next" not in PageLinks(last).links
    again = await client.get(PageLinks(last).links["prev"])
    assert (await again.get_data(as_text=True)).count('class="tx-item"') == 100


async def test_empty_list_can_start_transaction(client):
    page = await (await client.get("/sign_all")).get_data(as_text=True)
    assert "No transactions found" in page
    assert "Add transaction" in page


async def seed_my_transactions(db_session):
    """Пять транзакций для пользователя 12: ждёт меня, вес набран, подписал, отправлена, не моя."""
    mine, other, third = [Keypair.random() for _ in range(3)]
    signer_rows = {}
    for key, tg_id in [(mine, 12), (other, None), (third, None)]:
        row = Signers(
            username=key.public_key[:8],
            public_key=key.public_key,
            signature_hint=key.signature_hint().hex(),
            tg_id=tg_id,
        )
        db_session.add(row)
        signer_rows[key.public_key] = row
    await db_session.flush()

    async def add(description, signers, threshold, signed=(), state=0, sequence=1):
        envelope = envelope_for(mine.public_key, sequence)
        tx = Transactions(
            hash=envelope.hash_hex(),
            description=description,
            source_account=mine.public_key,
            body=envelope.to_xdr(),
            state=state,
            json=json.dumps(
                {mine.public_key: {"threshold": threshold, "signers": signers}}
            ),
        )
        db_session.add(tx)
        for key in signed:
            envelope.sign(key)
            db_session.add(
                Signatures(
                    transaction_hash=tx.hash,
                    signer_id=signer_rows[key.public_key].id,
                    signature_xdr=envelope.signatures[-1].to_xdr_object().to_xdr(),
                )
            )
        return tx

    hashes = {}
    cases = [
        ("Waiting for me", [[mine.public_key, 3], [other.public_key, 4]], 5, (), 0),
        (
            "Weight collected",
            [[mine.public_key, 3], [other.public_key, 4], [third.public_key, 4]],
            5,
            (other, third),
            0,
        ),
        ("Signed by me", [[mine.public_key, 3], [other.public_key, 4]], 5, (mine,), 0),
        ("Sent without me", [[mine.public_key, 3], [other.public_key, 4]], 5, (), 2),
        ("Not my business", [[other.public_key, 1], [third.public_key, 1]], 1, (), 0),
    ]
    for sequence, (description, signers, threshold, signed, state) in enumerate(
        cases, start=1
    ):
        tx = await add(description, signers, threshold, signed, state, sequence)
        hashes[description] = tx.hash
    await db_session.commit()
    return hashes


def badge_after(body, tx_hash):
    """Текст бейджа статуса, идущего в списке за ссылкой на транзакцию."""
    match = re.search(
        rf'/sign_tools/{tx_hash}"[^>]*>.*?</a>\s*(<span class="badge tx-my.*?</span>)?',
        body,
        re.S,
    )
    assert match, tx_hash
    return re.sub(r"<[^>]+>", "", match.group(1) or "").strip()


async def test_badges_and_awaiting_filter_follow_my_signature(client, db_session):
    hashes = await seed_my_transactions(db_session)

    body = await (await client.get("/sign_all")).get_data(as_text=True)
    assert "tx-my" not in body and 'name="awaiting"' not in body

    async with client.session_transaction() as session:
        session["user_id"] = 12
        session["userdata"] = {"id": 12, "username": "test"}
    body = await (await client.get("/sign_all")).get_data(as_text=True)
    assert body.count('class="tx-item"') == 5
    assert badge_after(body, hashes["Waiting for me"]) == "Your signature is pending"
    assert badge_after(body, hashes["Weight collected"]) == "Your signature is optional"
    assert badge_after(body, hashes["Signed by me"]) == "You have signed"
    assert badge_after(body, hashes["Sent without me"]) == ""
    assert badge_after(body, hashes["Not my business"]) == ""

    filtered = await client.get("/sign_all", query_string={"awaiting": "on"})
    body = await filtered.get_data(as_text=True)
    assert body.count('class="tx-item"') == 1
    assert f"/sign_tools/{hashes['Waiting for me']}" in body
    assert 'name="awaiting" checked' in body


async def test_zero_threshold_waits_for_one_signature(client, db_session):
    """Порог 0 — не «подпись не нужна»: сеть без единственной подписи аккаунта
    отвечает tx_bad_auth. Без подписей транзакция ждёт меня и стоит в «awaiting»,
    после чужой подписи вес набран и меня больше не ждут."""
    mine, other = Keypair.random(), Keypair.random()
    rows = {}
    for key, tg_id in [(mine, 12), (other, None)]:
        row = Signers(
            username=key.public_key[:8],
            public_key=key.public_key,
            signature_hint=key.signature_hint().hex(),
            tg_id=tg_id,
        )
        db_session.add(row)
        rows[key.public_key] = row
    await db_session.flush()
    envelope = envelope_for(mine.public_key)
    tx = Transactions(
        hash=envelope.hash_hex(),
        description="Debt repayment on zero threshold",
        source_account=mine.public_key,
        body=envelope.to_xdr(),
        json=json.dumps(
            {
                mine.public_key: {
                    "threshold": 0,
                    "signers": [[mine.public_key, 1], [other.public_key, 1]],
                }
            }
        ),
    )
    db_session.add(tx)
    await db_session.commit()
    async with client.session_transaction() as session:
        session["user_id"] = 12
        session["userdata"] = {"id": 12, "username": "test"}

    body = await (await client.get("/sign_all")).get_data(as_text=True)
    assert "No weight required" not in body and ">0 / 0</span>" in body
    assert 'text-success">0 / 0' not in body
    assert badge_after(body, tx.hash) == "Your signature is pending"
    awaiting = await client.get("/sign_all", query_string={"awaiting": "on"})
    assert tx.hash in await awaiting.get_data(as_text=True)

    envelope.sign(other)
    db_session.add(
        Signatures(
            transaction_hash=tx.hash,
            signer_id=rows[other.public_key].id,
            signature_xdr=envelope.signatures[-1].to_xdr_object().to_xdr(),
        )
    )
    await db_session.commit()

    body = await (await client.get("/sign_all")).get_data(as_text=True)
    assert 'text-success">1 / 0</span>' in body
    assert badge_after(body, tx.hash) == "Your signature is optional"
    awaiting = await client.get("/sign_all", query_string={"awaiting": "on"})
    assert tx.hash not in await awaiting.get_data(as_text=True)


async def test_awaiting_filter_pages_over_candidates(db_session):
    mine, other = Keypair.random(), Keypair.random()
    me = Signers(
        username="mine",
        public_key=mine.public_key,
        signature_hint=mine.signature_hint().hex(),
        tg_id=12,
    )
    db_session.add(me)
    await db_session.flush()
    for sequence in range(1, 6):
        envelope = envelope_for(mine.public_key, sequence)
        tx = Transactions(
            hash=envelope.hash_hex(),
            description=f"tx {sequence}",
            source_account=mine.public_key,
            body=envelope.to_xdr(),
            state=2 if sequence == 4 else 0,
            json=json.dumps(
                {
                    mine.public_key: {
                        "threshold": 5,
                        "signers": [[mine.public_key, 3], [other.public_key, 4]],
                    }
                }
            ),
        )
        db_session.add(tx)
        if sequence == 3:
            envelope.sign(mine)
            db_session.add(
                Signatures(
                    transaction_hash=tx.hash,
                    signer_id=me.id,
                    signature_xdr=envelope.signatures[-1].to_xdr_object().to_xdr(),
                )
            )
    await db_session.commit()
    service = TransactionService(db_session)

    filters = {"user_id": 12, "awaiting": True}
    first = await service.search_transactions(filters, 2, 0)
    second = await service.search_transactions(filters, 2, 2)
    # tx 3 подписан, tx 4 отправлен — в кандидаты не попадают; остальные режутся по 2.
    assert len(first) == 2 and len(second) == 1
    assert {tx.description for tx in first + second} == {"tx 1", "tx 2", "tx 5"}
    assert all(tx.my_signature["status"] == "pending" for tx in first + second)

    everything = await service.search_transactions({"user_id": 12}, 100, 0)
    statuses = {
        tx.description: tx.my_signature and tx.my_signature["status"]
        for tx in everything
    }
    assert statuses["tx 3"] == "signed" and statuses["tx 4"] is None
    assert statuses["tx 1"] == "pending"
    anonymous = await service.search_transactions(
        {"user_id": 0, "awaiting": True}, 100, 0
    )
    assert len(anonymous) == 5 and all(tx.my_signature is None for tx in anonymous)
