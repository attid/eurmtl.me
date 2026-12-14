import os

import pytest
import pytest_asyncio
from stellar_sdk import Account, Asset, Network, TransactionBuilder

from db.sql_models import Transactions
from other.web_tools import http_session_manager
from services.stellar_client import main_fund_address

pytestmark = [pytest.mark.asyncio, pytest.mark.core]


@pytest_asyncio.fixture
async def horizon_session():
    # Each test has its own event loop. Never reuse a session from a closed loop.
    await http_session_manager.close()
    yield
    await http_session_manager.close()


async def test_empty_analysis(client, db_session):
    tx = Transactions(hash="a" * 64, description="Test", body="invalid")
    db_session.add(tx)
    await db_session.commit()
    path = f"/sign_tools/{tx.hash}/analysis"
    assert (await client.get(path)).status_code == 200
    assert await (await client.get(path)).get_json() is None
    assert (await client.post(path)).status_code == 400
    assert (await client.get(f"/sign_tools/{'b' * 64}/analysis")).status_code == 404
    assert (
        await client.post("/sign_tools/analysis", json={"xdr": 42})
    ).status_code == 400


@pytest.mark.live
@pytest.mark.skipif(not os.getenv("RUN_LIVE_TESTS"), reason="Horizon read only")
async def test_guest_first_analysis_and_authenticated_refresh(
    client, db_session, horizon_session
):
    envelope = (
        TransactionBuilder(
            Account(main_fund_address, 1), Network.PUBLIC_NETWORK_PASSPHRASE, 100
        )
        .append_payment_op(main_fund_address, Asset.native(), "900000000000")
        .set_timeout(3600)
        .build()
    )
    tx = Transactions(
        hash=envelope.hash_hex(), body=envelope.to_xdr(), description="Read-only"
    )
    db_session.add(tx)
    await db_session.commit()
    path = f"/sign_tools/{tx.hash}/analysis"
    first = await client.post(path)
    assert first.status_code == 200
    snapshot = await first.get_json()
    assert snapshot["accounts"][main_fund_address]["available_xlm"]
    assert any(
        i["operation"] == 0 and i["code"] == "insufficient_balance"
        for i in snapshot["issues"]
    )
    assert (
        await (await client.get(f"/sign_tools/{tx.uuid}/analysis")).get_json()
        == snapshot
    )
    assert (await client.post(path)).status_code == 401
    assert (
        await client.post("/sign_tools/analysis", json={"xdr": tx.body})
    ).status_code == 401
    async with client.session_transaction() as session:
        session["userdata"] = {"id": 1}
    refreshed = await client.post(path)
    assert refreshed.status_code == 200
    assert (await refreshed.get_json())["analyzed_at"] != snapshot["analyzed_at"]


@pytest.mark.live
@pytest.mark.skipif(not os.getenv("RUN_LIVE_TESTS"), reason="Horizon read only")
async def test_draft_snapshot_follows_same_xdr(client, db_session, horizon_session):
    from infrastructure.repositories.transaction_repository import TransactionRepository
    from services.transaction_analysis import attach_draft

    envelope = (
        TransactionBuilder(
            Account(main_fund_address, 2), Network.PUBLIC_NETWORK_PASSPHRASE, 100
        )
        .append_manage_data_op("next_divs_12", "930")
        .set_timeout(3600)
        .build()
    )
    xdr = envelope.to_xdr()
    result = await client.post("/sign_tools/analysis", json={"xdr": xdr})
    assert result.status_code == 200
    snapshot = await result.get_json()
    assert "next_divs_12" in snapshot["text"]
    assert "<div" not in snapshot["text"]
    duplicate = await client.post("/sign_tools/analysis", json={"xdr": xdr})
    assert duplicate.status_code == 401
    assert (await duplicate.get_json())["snapshot"] == snapshot

    tx = Transactions(hash=envelope.hash_hex(), body=xdr, description="Draft")
    db_session.add(tx)
    await db_session.commit()
    repo = TransactionRepository(db_session)
    await attach_draft(repo, tx.hash)
    assert await repo.analysis(tx.hash) == snapshot
    assert await repo.analysis("b" * 64) is None
