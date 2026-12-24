import pathlib
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from stellar_sdk import Account, Address, Keypair, TransactionEnvelope, scval
from stellar_sdk import xdr as stellar_xdr

from other.stellar_soroban import (
    prepare_contract_transaction_uri_with_footprint,
    read_contract_events,
    read_contract_instance_wasm_hash,
    read_contract_string,
    read_network_health,
    read_token_contract_display_name,
    submit_signed_transaction,
)


@pytest.mark.asyncio
async def test_read_contract_string_uses_json_rpc_simulation_payload():
    with patch(
        "other.stellar_soroban._post_json_rpc",
        new=AsyncMock(
            return_value={
                "status": 200,
                "data": {
                    "result": {
                        "results": [
                            {
                                "returnValueJson": {
                                    "string": "Long live the king",
                                }
                            }
                        ]
                    }
                },
            }
        ),
    ) as request_mock:
        result = await read_contract_string(
            rpc_url="https://soroban-rpc.mainnet.stellar.gateway.fm",
            contract_id="CAFXUALXFPTBTLSRCDSMJXNPSN3AVL2ZPXJUDDHVTUTLRX5SCNP2SISM",
            function_name="message",
        )

    assert result == "Long live the king"
    request_mock.assert_awaited_once()
    args, _ = request_mock.call_args
    assert args[0] == "https://soroban-rpc.mainnet.stellar.gateway.fm"
    assert args[1]["method"] == "simulateTransaction"
    assert args[1]["params"]["xdrFormat"] == "json"
    assert args[1]["params"]["authMode"] == ""


@pytest.mark.asyncio
async def test_read_contract_string_decodes_escaped_utf8_string_payload():
    with patch(
        "other.stellar_soroban._post_json_rpc",
        new=AsyncMock(
            return_value={
                "status": 200,
                "data": {
                    "result": {
                        "results": [
                            {
                                "returnValueJson": {
                                    "string": "\\xd0\\x99\\xd1\\x83\\xd0\\xa5",
                                }
                            }
                        ]
                    }
                },
            }
        ),
    ):
        result = await read_contract_string(
            rpc_url="https://soroban-rpc.mainnet.stellar.gateway.fm",
            contract_id="CAFXUALXFPTBTLSRCDSMJXNPSN3AVL2ZPXJUDDHVTUTLRX5SCNP2SISM",
            function_name="message",
        )

    assert result == "ЙуХ"


@pytest.mark.asyncio
async def test_read_contract_string_supports_base64_result_fallback():
    with patch(
        "other.stellar_soroban._post_json_rpc",
        new=AsyncMock(
            return_value={
                "status": 200,
                "data": {
                    "result": {
                        "results": [
                            {
                                "xdr": "AAAADgAAABYtLS0gTm8gbWVzc2FnZSB5ZXQgLS0tAAA=",
                            }
                        ]
                    }
                },
            }
        ),
    ):
        result = await read_contract_string(
            rpc_url="https://soroban-rpc.mainnet.stellar.gateway.fm",
            contract_id="CAFXUALXFPTBTLSRCDSMJXNPSN3AVL2ZPXJUDDHVTUTLRX5SCNP2SISM",
            function_name="message",
        )

    assert result == "--- No message yet ---"


@pytest.mark.asyncio
async def test_read_contract_string_surfaces_clean_errors():
    with patch(
        "other.stellar_soroban._post_json_rpc",
        new=AsyncMock(side_effect=RuntimeError("rpc down")),
    ):
        with pytest.raises(ValueError, match="rpc down"):
            await read_contract_string(
                rpc_url="https://soroban-rpc.mainnet.stellar.gateway.fm",
                contract_id="CAFXUALXFPTBTLSRCDSMJXNPSN3AVL2ZPXJUDDHVTUTLRX5SCNP2SISM",
                function_name="message",
            )


@pytest.mark.asyncio
async def test_read_token_contract_display_name_normalizes_and_caches_result():
    with patch(
        "other.stellar_soroban.read_contract_string",
        new=AsyncMock(
            return_value="EURMTL:GACKTN5DAZGWXRWB2WLM6OPBDHAMT6SJNGLJZPQMEZBUR4JUGBX2UK7V"
        ),
    ) as read_string_mock:
        first = await read_token_contract_display_name(
            rpc_url="https://soroban-rpc.mainnet.stellar.gateway.fm",
            contract_id="CDUYP3U6HGTOBUNQD2WTLWNMNADWMENROKZZIHGEVGKIU3ZUDF42CDOK",
        )
        second = await read_token_contract_display_name(
            rpc_url="https://soroban-rpc.mainnet.stellar.gateway.fm",
            contract_id="CDUYP3U6HGTOBUNQD2WTLWNMNADWMENROKZZIHGEVGKIU3ZUDF42CDOK",
        )

    assert first == "EURMTL"
    assert second == "EURMTL"
    read_string_mock.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.integration
async def test_read_token_contract_display_name_live_eurmtl_contract():
    result = await read_token_contract_display_name(
        rpc_url="https://soroban-rpc.mainnet.stellar.gateway.fm",
        contract_id="CDUYP3U6HGTOBUNQD2WTLWNMNADWMENROKZZIHGEVGKIU3ZUDF42CDOK",
    )

    assert result == "EURMTL"


@pytest.mark.asyncio
async def test_prepare_contract_transaction_uri_uses_future_approve_expiration_and_5_min_timeout():
    with patch("other.stellar_soroban.SorobanServer") as server_cls:
        server = server_cls.return_value
        server.load_account.return_value = MagicMock()
        server.get_latest_ledger.return_value = MagicMock(sequence=62090711)
        prepared_transaction = MagicMock()
        prepared_transaction.to_xdr.return_value = "AAAA"
        server.prepare_transaction.return_value = prepared_transaction

        with patch(
            "other.stellar_soroban._post_json_rpc",
            new=AsyncMock(return_value={"status": 200, "data": {"result": {}}}),
        ):
            with patch(
                "other.stellar_soroban.stellar_uri.TransactionStellarUri"
            ) as uri_cls:
                uri = uri_cls.return_value
                uri.to_uri.return_value = "web+stellar:tx?xdr=AAAA"

                await __import__(
                    "other.stellar_soroban"
                ).stellar_soroban.prepare_contract_transaction_uri(
                    rpc_url="https://soroban-rpc.mainnet.stellar.gateway.fm",
                    contract_id="CAFXUALXFPTBTLSRCDSMJXNPSN3AVL2ZPXJUDDHVTUTLRX5SCNP2SISM",
                    function_name="capture",
                    source_account_id="GAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAWHF",
                    parameters=[MagicMock(), MagicMock(), MagicMock()],
                    callback_url="https://eurmtl.me/contracts/callback/123",
                    message="Capture the mountain",
                    origin_domain="eurmtl.me",
                    signer_secret="SBADSECRET",
                    token_contract_id="CDUYP3U6HGTOBUNQD2WTLWNMNADWMENROKZZIHGEVGKIU3ZUDF42CDOK",
                    approve_expiration_ledger_offset=1000,
                )

    server.get_latest_ledger.assert_called_once()
    prepared_call = server.prepare_transaction.call_args.args[0]
    assert prepared_call.transaction.preconditions.time_bounds.max_time > 0


@pytest.mark.asyncio
async def test_submit_signed_transaction_returns_decoded_error_when_send_fails():
    with patch("other.stellar_soroban.TransactionEnvelope.from_xdr", return_value="TX"):
        with patch("other.stellar_soroban.SorobanServer") as server_cls:
            server = server_cls.return_value
            server.send_transaction.return_value = MagicMock(
                status="ERROR",
                hash="abc123",
                error_result_xdr="AAAAAAABLML////9AAAAAA==",
            )

            result = await submit_signed_transaction(
                rpc_url="https://soroban-rpc.mainnet.stellar.gateway.fm",
                signed_xdr="AAAAAA==",
            )

    assert result == {
        "ok": False,
        "tx_hash": "abc123",
        "error": "Sending transaction failed: txTOO_LATE",
    }


@pytest.mark.asyncio
async def test_submit_signed_transaction_returns_hash_when_non_pending_send_already_has_hash_and_later_succeeds():
    with patch("other.stellar_soroban.TransactionEnvelope.from_xdr", return_value="TX"):
        with patch("other.stellar_soroban.SorobanServer") as server_cls:
            server = server_cls.return_value
            server.send_transaction.return_value = MagicMock(
                status="ERROR", hash="abc123", error_result_xdr=None
            )
            server.get_transaction.side_effect = [
                MagicMock(status="NOT_FOUND"),
                MagicMock(status="SUCCESS"),
            ]

            result = await submit_signed_transaction(
                rpc_url="https://soroban-rpc.mainnet.stellar.gateway.fm",
                signed_xdr="AAAAAA==",
                poll_interval_seconds=0,
            )

    assert result == {"ok": True, "tx_hash": "abc123", "error": ""}


class _EnumLikeStatus:
    def __init__(self, name: str):
        self.name = name

    def __str__(self) -> str:
        return f"Status.{self.name}"


@pytest.mark.asyncio
async def test_submit_signed_transaction_handles_enum_like_status_values():
    with patch("other.stellar_soroban.TransactionEnvelope.from_xdr", return_value="TX"):
        with patch("other.stellar_soroban.SorobanServer") as server_cls:
            server = server_cls.return_value
            server.send_transaction.return_value = MagicMock(
                status=_EnumLikeStatus("PENDING"), hash="abc123"
            )
            server.get_transaction.side_effect = [
                MagicMock(status=_EnumLikeStatus("NOT_FOUND")),
                MagicMock(status=_EnumLikeStatus("SUCCESS")),
            ]

            result = await submit_signed_transaction(
                rpc_url="https://soroban-rpc.mainnet.stellar.gateway.fm",
                signed_xdr="AAAAAA==",
                poll_interval_seconds=0,
            )

    assert result == {"ok": True, "tx_hash": "abc123", "error": ""}


@pytest.mark.asyncio
async def test_submit_signed_transaction_returns_hash_on_success():
    with patch("other.stellar_soroban.TransactionEnvelope.from_xdr", return_value="TX"):
        with patch("other.stellar_soroban.SorobanServer") as server_cls:
            server = server_cls.return_value
            server.send_transaction.return_value = MagicMock(
                status="PENDING", hash="abc123"
            )
            server.get_transaction.side_effect = [
                MagicMock(status="NOT_FOUND"),
                MagicMock(status="SUCCESS"),
            ]

            result = await submit_signed_transaction(
                rpc_url="https://soroban-rpc.mainnet.stellar.gateway.fm",
                signed_xdr="AAAAAA==",
                poll_interval_seconds=0,
            )

    assert result == {"ok": True, "tx_hash": "abc123", "error": ""}


@pytest.mark.asyncio
async def test_submit_signed_transaction_returns_hash_when_status_is_still_pending_after_polling():
    with patch("other.stellar_soroban.TransactionEnvelope.from_xdr", return_value="TX"):
        with patch("other.stellar_soroban.SorobanServer") as server_cls:
            server = server_cls.return_value
            server.send_transaction.return_value = MagicMock(
                status="PENDING", hash="abc123"
            )
            server.get_transaction.return_value = MagicMock(status="NOT_FOUND")

            # Все 10 попыток опроса — без продового sleep 9 с.
            result = await submit_signed_transaction(
                rpc_url="https://soroban-rpc.mainnet.stellar.gateway.fm",
                signed_xdr="AAAAAA==",
                poll_interval_seconds=0,
            )

    assert result == {"ok": True, "tx_hash": "abc123", "error": ""}


@pytest.mark.asyncio
async def test_submit_signed_transaction_returns_error_when_send_fails():
    with patch("other.stellar_soroban.TransactionEnvelope.from_xdr", return_value="TX"):
        with patch("other.stellar_soroban.SorobanServer") as server_cls:
            server = server_cls.return_value
            server.send_transaction.return_value = MagicMock(status="ERROR", hash="")

            result = await submit_signed_transaction(
                rpc_url="https://soroban-rpc.mainnet.stellar.gateway.fm",
                signed_xdr="AAAAAA==",
                poll_interval_seconds=0,
            )

    assert result == {"ok": False, "tx_hash": "", "error": "Sending transaction failed"}


@pytest.mark.asyncio
async def test_read_contract_instance_wasm_hash_decodes_instance_entry():
    # Настоящая запись инстанса testnet-фабрики краудфандинга (getLedgerEntries).
    entry_xdr = (
        pathlib.Path("tests/fixtures/xdr/crowdfunding_factory_instance_entry.xdr")
        .read_text()
        .strip()
    )

    with patch(
        "other.stellar_soroban._post_json_rpc",
        new=AsyncMock(
            return_value={
                "status": 200,
                "data": {"result": {"entries": [{"xdr": entry_xdr}]}},
            }
        ),
    ) as request_mock:
        wasm_hash = await read_contract_instance_wasm_hash(
            rpc_url="https://soroban-testnet.stellar.org",
            contract_id="CBFDMVVYQRLZJ6OG2JMV5LX6WUURW7DXRW6DRF2M6XOSZPIQOTNQT7RJ",
        )

    assert (
        wasm_hash == "b692b6269edf3d3934fdcb77ae5ca50a936b9de047ead586577543fcda650d2d"
    )
    args, _ = request_mock.call_args
    assert args[1]["method"] == "getLedgerEntries"
    assert len(args[1]["params"]["keys"]) == 1


@pytest.mark.asyncio
async def test_read_contract_instance_wasm_hash_reports_missing_instance():
    with patch(
        "other.stellar_soroban._post_json_rpc",
        new=AsyncMock(
            return_value={"status": 200, "data": {"result": {"entries": []}}}
        ),
    ):
        with pytest.raises(ValueError, match="not found"):
            await read_contract_instance_wasm_hash(
                rpc_url="https://soroban-testnet.stellar.org",
                contract_id="CBFDMVVYQRLZJ6OG2JMV5LX6WUURW7DXRW6DRF2M6XOSZPIQOTNQT7RJ",
            )


@pytest.mark.asyncio
async def test_prepare_contract_transaction_uri_with_footprint_sets_resources_and_auth():
    signer = Keypair.random()
    source = Keypair.random()
    factory_id = "CBFDMVVYQRLZJ6OG2JMV5LX6WUURW7DXRW6DRF2M6XOSZPIQOTNQT7RJ"
    salt = bytes([3] * 32)
    read_only = [
        stellar_xdr.LedgerKey(
            type=stellar_xdr.LedgerEntryType.CONTRACT_CODE,
            contract_code=stellar_xdr.LedgerKeyContractCode(
                hash=stellar_xdr.Hash(bytes([1] * 32))
            ),
        )
    ]
    read_write = [
        stellar_xdr.LedgerKey(
            type=stellar_xdr.LedgerEntryType.CONTRACT_DATA,
            contract_data=stellar_xdr.LedgerKeyContractData(
                contract=Address(factory_id).to_xdr_sc_address(),
                key=stellar_xdr.SCVal(
                    type=stellar_xdr.SCValType.SCV_LEDGER_KEY_CONTRACT_INSTANCE
                ),
                durability=stellar_xdr.ContractDataDurability.PERSISTENT,
            ),
        )
    ]

    with patch("other.stellar_soroban.SorobanServer") as server_cls:
        server_cls.return_value.load_account.return_value = Account(
            source.public_key, sequence=42
        )
        result = await prepare_contract_transaction_uri_with_footprint(
            rpc_url="https://soroban-testnet.stellar.org",
            contract_id=factory_id,
            function_name="create_campaign",
            source_account_id=source.public_key,
            parameters=[scval.to_bytes(salt)],
            footprint_read_only=read_only,
            footprint_read_write=read_write,
            resources={
                "instructions": 20_000_000,
                "disk_read_bytes": 100_000,
                "write_bytes": 20_000,
                "resource_fee": 1_000_000,
            },
            callback_url="https://eurmtl.me/contracts/callback/req-1",
            message="Create campaign",
            origin_domain="eurmtl.me",
            signer_secret=signer.secret,
            network_passphrase="Test SDF Network ; September 2015",
        )

    envelope = TransactionEnvelope.from_xdr(
        result["xdr"], "Test SDF Network ; September 2015"
    )
    transaction = envelope.transaction
    assert transaction.sequence == 43
    assert transaction.fee == 10_000 + 1_000_000
    assert transaction.soroban_data.resource_fee.int64 == 1_000_000
    assert transaction.soroban_data.resources.instructions.uint32 == 20_000_000
    assert transaction.soroban_data.resources.disk_read_bytes.uint32 == 100_000
    assert transaction.soroban_data.resources.write_bytes.uint32 == 20_000
    assert (
        transaction.soroban_data.resources.footprint.read_only[0].to_xdr_bytes()
        == read_only[0].to_xdr_bytes()
    )
    assert (
        transaction.soroban_data.resources.footprint.read_write[0].to_xdr_bytes()
        == read_write[0].to_xdr_bytes()
    )
    operation = transaction.operations[0]
    assert operation.auth[0].credentials.type == (
        stellar_xdr.SorobanCredentialsType.SOROBAN_CREDENTIALS_SOURCE_ACCOUNT
    )
    assert (
        operation.auth[0].root_invocation.function.contract_fn.function_name.sc_symbol
        == b"create_campaign"
    )
    assert result["uri"].startswith("web+stellar:tx?")
    assert (
        "callback=url%3Ahttps%3A%2F%2Feurmtl.me%2Fcontracts%2Fcallback%2Freq-1"
        in result["uri"]
    )
    assert "origin_domain=eurmtl.me" in result["uri"]
    assert (
        "network_passphrase=Test%20SDF%20Network%20%3B%20September%202015"
        in result["uri"]
    )


@pytest.mark.asyncio
async def test_read_network_health_returns_ledger_window():
    with patch(
        "other.stellar_soroban._post_json_rpc",
        new=AsyncMock(
            return_value={
                "status": 200,
                "data": {
                    "result": {
                        "status": "healthy",
                        "oldestLedger": 6272262,
                        "latestLedger": 6393221,
                        "latestLedgerCloseTime": "1797989762",
                    }
                },
            }
        ),
    ) as request_mock:
        health = await read_network_health("https://soroban-testnet.stellar.org")

    assert health["latestLedger"] == 6393221
    assert request_mock.call_args.args[1]["method"] == "getHealth"


@pytest.mark.asyncio
async def test_read_contract_events_filters_contract_and_snake_case_topic():
    campaign_id = "CC6NUF2E66PIADZ5LNIKQ4MTPEDDGIALZFSDHZEC3XX55YU4UPK4UIUA"
    with patch(
        "other.stellar_soroban._post_json_rpc",
        new=AsyncMock(return_value={"status": 200, "data": {"result": {"events": []}}}),
    ) as request_mock:
        await read_contract_events(
            rpc_url="https://soroban-testnet.stellar.org",
            contract_id=campaign_id,
            topic_symbol="invested",
            start_ledger=6391100,
            end_ledger=6391200,
        )

    params = request_mock.call_args.args[1]["params"]
    assert request_mock.call_args.args[1]["method"] == "getEvents"
    assert params["startLedger"] == 6391100
    assert params["endLedger"] == 6391200
    assert params["pagination"] == {"limit": 1000}
    event_filter = params["filters"][0]
    assert event_filter["type"] == "contract"
    assert event_filter["contractIds"] == [campaign_id]
    # Тема — XDR symbol нижним регистром, как её называет контракт.
    assert event_filter["topics"] == [[scval.to_symbol("invested").to_xdr()]]


@pytest.mark.asyncio
async def test_read_contract_events_continues_with_cursor_without_bounds():
    with patch(
        "other.stellar_soroban._post_json_rpc",
        new=AsyncMock(return_value={"status": 200, "data": {"result": {"events": []}}}),
    ) as request_mock:
        await read_contract_events(
            rpc_url="https://soroban-testnet.stellar.org",
            contract_id="CC6NUF2E66PIADZ5LNIKQ4MTPEDDGIALZFSDHZEC3XX55YU4UPK4UIUA",
            topic_symbol="invested",
            start_ledger=6391100,
            end_ledger=6391200,
            cursor="0027451665724510208-0000000001",
        )

    params = request_mock.call_args.args[1]["params"]
    assert "startLedger" not in params
    assert "endLedger" not in params
    assert params["pagination"]["cursor"] == "0027451665724510208-0000000001"


@pytest.mark.asyncio
async def test_read_contract_events_reports_rpc_errors():
    with patch(
        "other.stellar_soroban._post_json_rpc",
        new=AsyncMock(
            return_value={
                "status": 200,
                "data": {
                    "error": {
                        "code": -32600,
                        "message": "startLedger must be within the ledger range: 6272237 - 6393196",
                    }
                },
            }
        ),
    ):
        with pytest.raises(ValueError, match="ledger range"):
            await read_contract_events(
                rpc_url="https://soroban-testnet.stellar.org",
                contract_id="CC6NUF2E66PIADZ5LNIKQ4MTPEDDGIALZFSDHZEC3XX55YU4UPK4UIUA",
                topic_symbol="invested",
                start_ledger=1,
            )
