import asyncio
import json
import os
import re
from datetime import datetime

import pytest
from sqlalchemy import select
from stellar_sdk import Keypair, Network, Server, TransactionEnvelope

from db.sql_models import Signatures, Signers, Transactions
from other.web_tools import http_session_manager

pytestmark = [pytest.mark.asyncio, pytest.mark.core]

live_only = pytest.mark.skipif(
    not os.getenv("RUN_LIVE_TESTS"), reason="Horizon read only"
)
PASSPHRASE = Network.PUBLIC_NETWORK_PASSPHRASE


def latest_simple_transactions(count):
    """Свежие mainnet-транзакции без fee bump и без источников у операций."""
    server = Server(horizon_url="https://horizon.stellar.org")
    records = (
        server.transactions().limit(200).order("desc").call()["_embedded"]["records"]
    )
    found = []
    for record in records:
        try:
            envelope = TransactionEnvelope.from_xdr(
                record["envelope_xdr"], network_passphrase=PASSPHRASE
            )
        except ValueError:
            continue
        if all(op.source is None for op in envelope.transaction.operations):
            source = envelope.transaction.source.account_id
            found.append(
                (record, envelope, server.accounts().account_id(source).call())
            )
            if len(found) == count:
                return found
    raise AssertionError(f"only {len(found)} simple transactions among the latest 200")


async def signatures_of(db_session, tx_hash):
    return (
        (
            await db_session.execute(
                select(Signatures).where(Signatures.transaction_hash == tx_hash)
            )
        )
        .scalars()
        .all()
    )


@pytest.mark.live
@live_only
async def test_published_transaction_imports_on_chain_signatures(client, db_session):
    """Два просмотра реальной транзакции: подписант известен сайту и неизвестен."""
    # Общий aiohttp-сеанс остаётся от чужого event loop — пересоздаём на этом.
    await http_session_manager.close()
    cases = await asyncio.to_thread(latest_simple_transactions, 2)
    seeded = []
    for record, envelope, account in cases:
        source = envelope.transaction.source.account_id
        signers = [
            [
                row["key"],
                row["weight"],
                Keypair.from_public_key(row["key"]).signature_hint().hex(),
            ]
            for row in account["signers"]
        ]
        threshold = account["thresholds"]["med_threshold"]
        envelope.signatures.clear()
        seeded.append((record, envelope, signers, threshold))
        db_session.add(
            Transactions(
                hash=record["hash"],
                body=envelope.to_xdr(),
                source_account=source,
                description="Signed outside the site",
                json=json.dumps({source: {"threshold": threshold, "signers": signers}}),
            )
        )
    first_record, first_envelope, first_signers, _ = seeded[0]
    own = [
        row
        for row in first_signers
        if row[0] == first_envelope.transaction.source.account_id
    ]
    if own:
        # Одному подписанту первой транзакции строка в t_signers уже есть,
        # для второй импорт зарегистрирует всех сам.
        db_session.add(
            Signers(username="known", public_key=own[0][0], signature_hint=own[0][2])
        )
    await db_session.commit()

    for record, envelope, signers, threshold in seeded:
        response = await client.get(f"/sign_tools/{record['hash']}")
        assert response.status_code == 200
        body = await response.get_data(as_text=True)
        assert "Published" in body

        on_chain = TransactionEnvelope.from_xdr(
            record["envelope_xdr"], network_passphrase=PASSPHRASE
        )
        by_hint = {row[2]: row for row in signers}
        matched = [
            by_hint[s.signature_hint.hex()]
            for s in on_chain.signatures
            if s.signature_hint.hex() in by_hint
        ]
        assert matched, "у свежей транзакции есть подпись подписанта из снимка"
        rows = await signatures_of(db_session, record["hash"])
        assert len(rows) == len(matched) and all(row.signer_id for row in rows)
        ledger_time = datetime.strptime(record["created_at"][:19], "%Y-%m-%dT%H:%M:%S")
        assert {row.add_dt for row in rows} == {ledger_time}
        keys = (
            (
                await db_session.execute(
                    select(Signers.public_key).where(
                        Signers.public_key.in_([row[0] for row in matched])
                    )
                )
            )
            .scalars()
            .all()
        )
        assert set(keys) == {row[0] for row in matched}
        counter = re.search(r'<strong class="[^"]*">(\d+) / (\d+)</strong>', body)
        assert counter and counter.groups() == (
            str(sum(row[1] for row in matched)),
            str(threshold),
        )
        assert (await db_session.get(Transactions, record["hash"])).state == 2

        again = await client.get(f"/sign_tools/{record['hash']}")
        assert again.status_code == 200
        assert len(await signatures_of(db_session, record["hash"])) == len(matched)
