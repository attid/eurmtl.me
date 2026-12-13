import json
from datetime import datetime
from html.parser import HTMLParser

import pytest
from stellar_sdk import Account, Keypair, Network, TransactionBuilder

from db.sql_models import Signatures, Signers, Transactions

pytestmark = pytest.mark.asyncio


class PageLinks(HTMLParser):
    def __init__(self, body):
        super().__init__()
        self.links = {}
        self.feed(body)

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "a" and "rel" in attributes:
            self.links[attributes["rel"]] = attributes["href"]


def envelope_for(key):
    return (
        TransactionBuilder(Account(key, 1), Network.PUBLIC_NETWORK_PASSPHRASE, 100)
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
        },
    )
    page = await first.get_data(as_text=True)
    assert page.count('class="tx-item"') == 100
    links = PageLinks(page).links
    assert "prev" not in links
    second = await client.get(links["next"])
    last = await second.get_data(as_text=True)
    assert last.count('class="tx-item"') == 1
    assert 'value="Q &amp; +"' in last and 'value="2" selected' in last
    assert 'name="my_transactions" checked' in last and f'value="{key}"' in last
    assert "next" not in PageLinks(last).links
    again = await client.get(PageLinks(last).links["prev"])
    assert (await again.get_data(as_text=True)).count('class="tx-item"') == 100


async def test_empty_list_can_start_transaction(client):
    page = await (await client.get("/sign_all")).get_data(as_text=True)
    assert "No transactions found" in page
    assert "Add transaction" in page
