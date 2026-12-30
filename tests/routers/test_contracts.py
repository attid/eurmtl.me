from unittest.mock import AsyncMock, patch

import pytest
from stellar_sdk import Keypair

FIRST_CONTRACT_ID = "CAFXUALXFPTBTLSRCDSMJXNPSN3AVL2ZPXJUDDHVTUTLRX5SCNP2SISM"
SWAP_CONTRACT_ID = "CCEBV2EC6Z6TE2632XXTEBD6KA2U57LRIEDGV2SU77BOF2HKKB4HDIM2"
HIDDEN_CONTRACT_ID = "CBHIDDENCONTRACTXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXX"
VALID_USER = Keypair.random().public_key


@pytest.mark.asyncio
async def test_contracts_index_lists_public_contracts(client):
    response = await client.get("/contracts")

    assert response.status_code == 200
    body = await response.get_data(as_text=True)
    assert "Contracts" in body
    assert "King of the Mountain" in body
    assert "USDM / EURMTL Swap" in body
    assert FIRST_CONTRACT_ID in body
    assert SWAP_CONTRACT_ID in body


@pytest.mark.asyncio
async def test_swap_contract_detail_renders_overview_and_swap_blocks(client):
    with patch(
        "routers.contracts.load_swap_pool_overview",
        new=AsyncMock(
            return_value={
                "contract_name": "StandardLiquidityPool",
                "pool_type": "constant_product",
                "tokens": ["USDM", "EURMTL"],
                "reserves": ["1721.4781021", "1441.5383509"],
                "fee_fraction": 10,
            }
        ),
    ):
        response = await client.get(f"/contracts/{SWAP_CONTRACT_ID}")

    assert response.status_code == 200
    body = await response.get_data(as_text=True)
    assert "Pool overview" in body
    assert "Exact in" in body
    assert "Exact out" in body
    assert "USDM" in body
    assert "EURMTL" in body
    assert "EURMTL → USDM" in body
    assert "USDM → EURMTL" in body
    assert 'name="from_token"' not in body
    assert 'name="to_token"' not in body
    assert 'name="direction"' in body
    assert 'name="user"' in body
    assert 'name="slippage"' in body
    assert 'id="exact-in-form"' in body
    assert 'id="exact-out-form"' in body
    assert 'id="exact-in-sep7-button"' in body
    assert 'id="exact-out-sep7-button"' in body
    assert 'id="contractsMmwbGenerateButton"' in body
    assert 'id="contractsMmwbOpenLink"' in body
    assert "valid for 5 minutes" in body


@pytest.mark.asyncio
async def test_mountain_contract_detail_explains_raw_amount_units(client):
    with (
        patch(
            "routers.contracts.load_range",
            new=AsyncMock(
                return_value={
                    "ok": True,
                    "min_amount_raw": "10000000",
                    "max_amount_raw": "25000000",
                    "min_amount_eurmtl": "1",
                    "max_amount_eurmtl": "2.5",
                    "error": "",
                }
            ),
        ),
        patch(
            "routers.contracts.notify_mountain_message_change",
            new=AsyncMock(
                return_value={"created": False, "reason": "grist", "error": ""}
            ),
        ),
    ):
        response = await client.get(f"/contracts/{FIRST_CONTRACT_ID}")

    assert response.status_code == 200
    body = await response.get_data(as_text=True)
    assert "Amount (in raw units. 1 unit = 0.0000001 EURMTL)" in body
    assert "Amount uses raw token units" in body
    assert "1 EURMTL = 10,000,000 raw units" in body
    assert "1 raw unit = 0.0000001 EURMTL" in body
    assert "Allowed capture range" in body
    assert "10000000" in body
    assert "25000000" in body
    assert "1 EURMTL" in body
    assert "2.5 EURMTL" in body
    assert 'id="message-result"' in body
    assert "white-space: pre-wrap" in body
    assert f'href="https://viewer.eurmtl.me/contract/{FIRST_CONTRACT_ID}"' in body


@pytest.mark.asyncio
async def test_mountain_contract_detail_exposes_current_user_address_without_prefill(
    client,
):
    async with client.session_transaction() as session:
        session["user_id"] = "42"
        session["userdata"] = {"id": "42", "photo_url": "", "username": "tester"}

    with (
        patch(
            "routers.contracts.load_user_from_grist",
            new=AsyncMock(
                return_value=type(
                    "User",
                    (),
                    {"account_id": VALID_USER},
                )()
            ),
        ),
        patch(
            "routers.contracts.load_range",
            new=AsyncMock(
                return_value={
                    "ok": True,
                    "min_amount_raw": "10",
                    "max_amount_raw": "20",
                    "min_amount_eurmtl": "0.000001",
                    "max_amount_eurmtl": "0.000002",
                    "error": "",
                }
            ),
        ),
    ):
        response = await client.get(f"/contracts/{FIRST_CONTRACT_ID}")

    body = await response.get_data(as_text=True)
    assert 'id="field-user" name="user"' in body
    assert f'const prefillUser = "{VALID_USER}"' in body
    assert f'value="{VALID_USER}"' not in body


@pytest.mark.asyncio
async def test_mountain_contract_detail_notifies_on_page_load_when_message_loaded(
    client,
):
    with (
        patch(
            "routers.contracts.load_message",
            new=AsyncMock(return_value={"ok": True, "message": "Changed", "error": ""}),
        ),
        patch(
            "routers.contracts.load_range",
            new=AsyncMock(
                return_value={
                    "ok": True,
                    "min_amount_raw": "1",
                    "max_amount_raw": "2",
                    "min_amount_eurmtl": "0.0000001",
                    "max_amount_eurmtl": "0.0000002",
                    "error": "",
                }
            ),
        ),
        patch(
            "routers.contracts.notify_mountain_message_change",
            new=AsyncMock(
                return_value={"created": True, "reason": "posted", "error": ""}
            ),
        ) as notify_mock,
    ):
        response = await client.get(f"/contracts/{FIRST_CONTRACT_ID}")

    assert response.status_code == 200
    notify_mock.assert_awaited_once_with("Changed")


@pytest.mark.asyncio
async def test_contracts_index_hides_internal_contracts(client):
    response = await client.get("/contracts")

    assert response.status_code == 200
    body = await response.get_data(as_text=True)
    assert HIDDEN_CONTRACT_ID not in body
    assert "Hidden test contract" not in body


@pytest.mark.asyncio
async def test_hidden_contract_detail_is_reachable_by_direct_url(client):
    response = await client.get(f"/contracts/{HIDDEN_CONTRACT_ID}")

    assert response.status_code == 200
    body = await response.get_data(as_text=True)
    assert "Hidden test contract" in body


@pytest.mark.asyncio
async def test_unknown_contract_returns_404(client):
    response = await client.get("/contracts/UNKNOWN")

    assert response.status_code == 404


@pytest.mark.asyncio
async def test_capture_prepare_returns_request_id_uri_and_stores_last_used_address(
    client,
):
    with (
        patch(
            "routers.contracts.load_range",
            new=AsyncMock(
                return_value={
                    "ok": True,
                    "min_amount_raw": "10",
                    "max_amount_raw": "20",
                    "min_amount_eurmtl": "0.000001",
                    "max_amount_eurmtl": "0.000002",
                    "error": "",
                }
            ),
        ),
        patch(
            "routers.contracts.prepare_capture_flow",
            new=AsyncMock(
                return_value={
                    "request_id": "req-1",
                    "uri": "web+stellar:tx?xdr=AAAA",
                    "qr_url": "/static/qr/req-1.png",
                }
            ),
        ),
    ):
        response = await client.post(
            f"/contracts/{FIRST_CONTRACT_ID}/actions/capture/prepare",
            form={"user": VALID_USER, "amount": "10", "msg": "For glory"},
        )

    assert response.status_code == 200
    data = await response.get_json()
    assert data == {
        "ok": True,
        "request_id": "req-1",
        "uri": "web+stellar:tx?xdr=AAAA",
        "qr_url": "/static/qr/req-1.png",
        "qr_error": "",
    }

    async with client.session_transaction() as session:
        assert session["contracts_last_used_address"] == VALID_USER


@pytest.mark.asyncio
async def test_capture_prepare_rejects_invalid_payload(client):
    response = await client.post(
        f"/contracts/{FIRST_CONTRACT_ID}/actions/capture/prepare",
        form={"user": "", "amount": "0", "msg": ""},
    )

    assert response.status_code == 400
    assert await response.get_json() == {
        "ok": False,
        "error": "user, amount and msg are required",
    }


@pytest.mark.asyncio
async def test_flow_status_returns_current_state_for_same_session(client):
    async with client.session_transaction() as session:
        session["contracts_session_marker"] = "session-1"

    with patch(
        "routers.contracts.ContractsFlowService.get_flow",
        return_value={
            "request_id": "req-1",
            "status": "submitted",
            "tx_hash": "abc123",
            "error_message": "",
            "signed_xdr": "AAAA",
        },
    ):
        response = await client.get("/contracts/flow/req-1/status")

    assert response.status_code == 200
    assert await response.get_json() == {
        "ok": True,
        "flow": {
            "request_id": "req-1",
            "status": "submitted",
            "tx_hash": "abc123",
            "error_message": "",
            "signed_xdr": "AAAA",
        },
    }


@pytest.mark.asyncio
async def test_flow_status_rejects_request_from_another_session(client):
    async with client.session_transaction() as session:
        session["contracts_session_marker"] = "session-2"

    with patch("routers.contracts.ContractsFlowService.get_flow", return_value=None):
        response = await client.get("/contracts/flow/req-1/status")

    assert response.status_code == 404
    assert await response.get_json() == {"ok": False, "error": "Flow not found"}


@pytest.mark.asyncio
async def test_message_action_returns_latest_message_json(client):
    with (
        patch(
            "routers.contracts.load_message",
            new=AsyncMock(
                return_value={"ok": True, "message": "Long live the king", "error": ""}
            ),
        ),
        patch(
            "routers.contracts.notify_mountain_message_change",
            new=AsyncMock(
                return_value={"created": False, "reason": "grist", "error": ""}
            ),
        ) as notify_mock,
    ):
        response = await client.get(f"/contracts/{FIRST_CONTRACT_ID}/actions/message")

    assert response.status_code == 200
    assert await response.get_json() == {
        "ok": True,
        "message": "Long live the king",
        "error": "",
    }
    notify_mock.assert_awaited_once_with("Long live the king")


@pytest.mark.asyncio
async def test_range_action_returns_latest_range_json(client):
    with patch(
        "routers.contracts.load_range",
        new=AsyncMock(
            return_value={
                "ok": True,
                "min_amount_raw": "10000000",
                "max_amount_raw": "25000000",
                "min_amount_eurmtl": "1",
                "max_amount_eurmtl": "2.5",
                "error": "",
            }
        ),
    ):
        response = await client.get(f"/contracts/{FIRST_CONTRACT_ID}/actions/range")

    assert response.status_code == 200
    assert await response.get_json() == {
        "ok": True,
        "min_amount_raw": "10000000",
        "max_amount_raw": "25000000",
        "min_amount_eurmtl": "1",
        "max_amount_eurmtl": "2.5",
        "error": "",
    }


@pytest.mark.asyncio
async def test_swap_estimate_action_returns_human_readable_quote(client):
    with patch(
        "routers.contracts.estimate_swap_exact_in",
        new=AsyncMock(
            return_value={
                "ok": True,
                "amount_in": "1",
                "estimated_out": "0.8364215",
                "from_token": "USDM",
                "to_token": "EURMTL",
            }
        ),
    ):
        response = await client.post(
            f"/contracts/{SWAP_CONTRACT_ID}/actions/estimate-swap",
            form={"direction": "USDM_TO_EURMTL", "amount_in": "1"},
        )

    assert response.status_code == 200
    assert await response.get_json() == {
        "ok": True,
        "amount_in": "1",
        "estimated_out": "0.8364215",
        "from_token": "USDM",
        "to_token": "EURMTL",
    }


@pytest.mark.asyncio
async def test_swap_prepare_action_returns_request_id_uri_and_stores_last_used_address(
    client,
):
    with patch(
        "routers.contracts.prepare_swap_flow",
        new=AsyncMock(
            return_value={
                "request_id": "swap-req-1",
                "uri": "web+stellar:tx?xdr=AAAA",
                "qr_url": "/static/qr/swap-req-1.png",
            }
        ),
    ):
        response = await client.post(
            f"/contracts/{SWAP_CONTRACT_ID}/actions/swap/prepare",
            form={
                "user": VALID_USER,
                "direction": "USDM_TO_EURMTL",
                "amount_in": "1",
                "slippage": "1",
            },
        )

    assert response.status_code == 200
    assert await response.get_json() == {
        "ok": True,
        "request_id": "swap-req-1",
        "uri": "web+stellar:tx?xdr=AAAA",
        "qr_url": "/static/qr/swap-req-1.png",
        "qr_error": "",
    }
    async with client.session_transaction() as session:
        assert session["contracts_last_used_address"] == VALID_USER


@pytest.mark.asyncio
async def test_swap_strict_receive_prepare_action_returns_request_id_uri(client):
    with patch(
        "routers.contracts.prepare_swap_flow",
        new=AsyncMock(
            return_value={
                "request_id": "swap-req-2",
                "uri": "web+stellar:tx?xdr=BBBB",
                "qr_url": "/static/qr/swap-req-2.png",
            }
        ),
    ):
        response = await client.post(
            f"/contracts/{SWAP_CONTRACT_ID}/actions/swap-strict-receive/prepare",
            form={
                "user": VALID_USER,
                "direction": "USDM_TO_EURMTL",
                "amount_out": "1",
                "slippage": "3",
            },
        )

    assert response.status_code == 200
    assert await response.get_json() == {
        "ok": True,
        "request_id": "swap-req-2",
        "uri": "web+stellar:tx?xdr=BBBB",
        "qr_url": "/static/qr/swap-req-2.png",
        "qr_error": "",
    }


@pytest.mark.asyncio
async def test_swap_prepare_action_returns_uri_even_when_qr_generation_fails(client):
    with (
        patch(
            "routers.contracts.prepare_swap_exact_in_flow",
            new=AsyncMock(
                return_value={"uri": "web+stellar:tx?xdr=LONG", "xdr": "AAAA"}
            ),
        ),
        patch(
            "routers.contracts.ContractsFlowService.create_flow",
            return_value={
                "request_id": "swap-req-long",
                "session_marker": "session-1",
                "contract_id": SWAP_CONTRACT_ID,
                "action_name": "swap",
                "form_data": {},
                "status": "created",
                "tx_hash": "",
                "error_message": "",
                "signed_xdr": "",
                "unsigned_xdr": "",
                "uri": "",
                "qr_url": "",
            },
        ),
        patch(
            "routers.contracts.create_beautiful_code",
            side_effect=ValueError("Invalid version (was 41, expected 1 to 40)"),
        ),
    ):
        response = await client.post(
            f"/contracts/{SWAP_CONTRACT_ID}/actions/swap/prepare",
            form={
                "user": VALID_USER,
                "direction": "USDM_TO_EURMTL",
                "amount_in": "1",
                "slippage": "5",
            },
        )

    assert response.status_code == 200
    assert await response.get_json() == {
        "ok": True,
        "request_id": "swap-req-long",
        "uri": "web+stellar:tx?xdr=LONG",
        "qr_url": "",
        "qr_error": "URI too long for QR generation",
    }


@pytest.mark.asyncio
async def test_swap_prepare_action_rejects_invalid_payload(client):
    response = await client.post(
        f"/contracts/{SWAP_CONTRACT_ID}/actions/swap/prepare",
        form={
            "user": "",
            "direction": "USDM_TO_EURMTL",
            "amount_in": "0",
            "slippage": "1",
        },
    )

    assert response.status_code == 400
    assert await response.get_json() == {
        "ok": False,
        "error": "user and amount are required",
    }


@pytest.mark.asyncio
async def test_swap_strict_receive_estimate_action_returns_human_readable_quote(client):
    with patch(
        "routers.contracts.estimate_swap_exact_out",
        new=AsyncMock(
            return_value={
                "ok": True,
                "amount_out": "1",
                "estimated_in": "1.1948132",
                "from_token": "USDM",
                "to_token": "EURMTL",
            }
        ),
    ):
        response = await client.post(
            f"/contracts/{SWAP_CONTRACT_ID}/actions/estimate-swap-strict-receive",
            form={"direction": "USDM_TO_EURMTL", "amount_out": "1"},
        )

    assert response.status_code == 200
    assert await response.get_json() == {
        "ok": True,
        "amount_out": "1",
        "estimated_in": "1.1948132",
        "from_token": "USDM",
        "to_token": "EURMTL",
    }


@pytest.mark.asyncio
async def test_contract_detail_renders_interactive_contract_ui(client):
    with (
        patch(
            "routers.contracts.load_message",
            new=AsyncMock(
                return_value={"ok": True, "message": "Live message", "error": ""}
            ),
        ),
        patch(
            "routers.contracts.load_range",
            new=AsyncMock(
                return_value={
                    "ok": True,
                    "min_amount_raw": "10000000",
                    "max_amount_raw": "25000000",
                    "min_amount_eurmtl": "1",
                    "max_amount_eurmtl": "2.5",
                    "error": "",
                }
            ),
        ),
    ):
        response = await client.get(f"/contracts/{FIRST_CONTRACT_ID}")

    body = await response.get_data(as_text=True)
    assert 'id="message-refresh-button"' in body
    assert 'id="capture-form"' in body
    assert 'id="contractsSep7QrImg"' in body
    assert 'id="contractsFlowStatus"' in body
    assert 'id="contractsResult"' in body
    assert "Use my address" in body
    assert 'id="range-result"' in body
    assert "refreshRange" in body
    assert "addEventListener" not in body
    assert 'onclick="refreshMountainState()"' in body
    assert 'onclick="fillCurrentUserAddress()"' in body
    assert 'onsubmit="submitCaptureForm(event)"' in body
    assert "Loading latest contract state..." in body
    assert "Could not fill your address automatically." in body


@pytest.mark.asyncio
async def test_contract_detail_use_my_address_button_uses_prefill_user(client):
    async with client.session_transaction() as session:
        session["contracts_last_used_address"] = VALID_USER

    with patch(
        "routers.contracts.load_range",
        new=AsyncMock(
            return_value={
                "ok": True,
                "min_amount_raw": "10000000",
                "max_amount_raw": "25000000",
                "min_amount_eurmtl": "1",
                "max_amount_eurmtl": "2.5",
                "error": "",
            }
        ),
    ):
        response = await client.get(f"/contracts/{FIRST_CONTRACT_ID}")

    body = await response.get_data(as_text=True)
    assert f"const prefillUser = {VALID_USER!r};".replace("'", '"') in body
    assert "prefillUser || detectedAddress || ''" in body


@pytest.mark.asyncio
async def test_mountain_contract_detail_disables_capture_when_range_loading_fails(
    client,
):
    with patch(
        "routers.contracts.load_range",
        new=AsyncMock(
            return_value={
                "ok": False,
                "min_amount_raw": "",
                "max_amount_raw": "",
                "min_amount_eurmtl": "",
                "max_amount_eurmtl": "",
                "error": "range unavailable",
            }
        ),
    ):
        response = await client.get(f"/contracts/{FIRST_CONTRACT_ID}")

    assert response.status_code == 200
    body = await response.get_data(as_text=True)
    assert "range unavailable" in body
    assert 'id="capture-submit-button"' in body
    assert "disabled" in body


@pytest.mark.asyncio
async def test_capture_prepare_rejects_out_of_range_amount(client):
    with patch(
        "routers.contracts.load_range",
        new=AsyncMock(
            return_value={
                "ok": True,
                "min_amount_raw": "10",
                "max_amount_raw": "20",
                "min_amount_eurmtl": "0.000001",
                "max_amount_eurmtl": "0.000002",
                "error": "",
            }
        ),
    ):
        response = await client.post(
            f"/contracts/{FIRST_CONTRACT_ID}/actions/capture/prepare",
            form={"user": VALID_USER, "amount": "9", "msg": "For glory"},
        )

    assert response.status_code == 400
    assert await response.get_json() == {
        "ok": False,
        "error": "amount must be between 10 and 20 raw units",
    }


@pytest.mark.asyncio
async def test_capture_prepare_rejects_when_range_lookup_fails(client):
    with patch(
        "routers.contracts.load_range",
        new=AsyncMock(
            return_value={
                "ok": False,
                "min_amount_raw": "",
                "max_amount_raw": "",
                "min_amount_eurmtl": "",
                "max_amount_eurmtl": "",
                "error": "range unavailable",
            }
        ),
    ):
        response = await client.post(
            f"/contracts/{FIRST_CONTRACT_ID}/actions/capture/prepare",
            form={"user": VALID_USER, "amount": "10", "msg": "For glory"},
        )

    assert response.status_code == 400
    assert await response.get_json() == {
        "ok": False,
        "error": "range unavailable",
    }


@pytest.mark.asyncio
async def test_contracts_send_page_renders_hidden_submit_form(client):
    response = await client.get("/contracts/send")

    assert response.status_code == 200
    body = await response.get_data(as_text=True)
    assert "Contracts Send" in body
    assert 'name="signed_xdr"' in body
    assert "Hidden helper page" in body


@pytest.mark.asyncio
async def test_contracts_send_page_submits_signed_xdr_and_renders_result(client):
    with patch(
        "routers.contracts.submit_signed_transaction",
        new=AsyncMock(return_value={"ok": True, "tx_hash": "abc123", "error": ""}),
    ):
        response = await client.post(
            "/contracts/send",
            form={"signed_xdr": "AAAAAA=="},
        )

    assert response.status_code == 200
    body = await response.get_data(as_text=True)
    assert "abc123" in body
    assert "submitted" in body
    assert "Open in Stellar Expert" in body


@pytest.mark.asyncio
async def test_contracts_send_page_renders_validation_error(client):
    response = await client.post(
        "/contracts/send",
        form={"signed_xdr": "bad!!!"},
    )

    assert response.status_code == 200
    body = await response.get_data(as_text=True)
    assert "Invalid or missing base64 data" in body


@pytest.mark.asyncio
async def test_contracts_flow_mmwb_returns_generated_bot_link(client):
    async with client.session_transaction() as session:
        session["contracts_session_marker"] = "session-1"

    with (
        patch(
            "routers.contracts.ContractsFlowService.get_flow",
            return_value={"request_id": "req-1", "uri": "web+stellar:tx?xdr=AAAA"},
        ),
        patch(
            "routers.contracts.http_session_manager.get_web_request",
            new=AsyncMock(
                return_value=type(
                    "Resp",
                    (),
                    {
                        "status": 200,
                        "data": {
                            "SUCCESS": True,
                            "url": "https://t.me/MyMTLWalletBot?start=uri_abc",
                        },
                    },
                )()
            ),
        ),
    ):
        response = await client.post("/contracts/flow/req-1/mmwb")

    assert response.status_code == 200
    assert await response.get_json() == {
        "ok": True,
        "url": "https://t.me/MyMTLWalletBot?start=uri_abc",
    }


@pytest.mark.asyncio
async def test_contracts_flow_mmwb_rejects_unknown_flow(client):
    async with client.session_transaction() as session:
        session["contracts_session_marker"] = "session-1"

    with patch("routers.contracts.ContractsFlowService.get_flow", return_value=None):
        response = await client.post("/contracts/flow/missing/mmwb")

    assert response.status_code == 404
    assert await response.get_json() == {"ok": False, "error": "Flow not found"}


@pytest.mark.asyncio
async def test_contracts_callback_marks_flow_submitted_when_submit_succeeds(client):
    flow = {
        "request_id": "req-1",
        "status": "created",
        "tx_hash": "",
        "error_message": "",
        "signed_xdr": "",
    }

    with patch("routers.contracts.is_valid_base64", return_value=True):
        with patch(
            "routers.contracts.ContractsFlowService.get_flow_for_callback",
            return_value=flow,
        ):
            with patch(
                "routers.contracts.submit_signed_transaction",
                new=AsyncMock(
                    return_value={"ok": True, "tx_hash": "abc123", "error": ""}
                ),
            ):
                with patch(
                    "routers.contracts.ContractsFlowService.update_flow_result",
                    return_value={
                        **flow,
                        "status": "submitted",
                        "tx_hash": "abc123",
                        "error_message": "",
                        "signed_xdr": "AAAAAA==",
                    },
                ):
                    response = await client.post(
                        "/contracts/callback/req-1",
                        form={"xdr": "AAAAAA=="},
                    )

    assert response.status_code == 200
    assert await response.get_json() == {
        "ok": True,
        "status": "submitted",
        "tx_hash": "abc123",
    }


@pytest.mark.asyncio
async def test_contracts_callback_stores_failure_payload_when_submit_fails(client):
    flow = {
        "request_id": "req-1",
        "status": "created",
        "tx_hash": "",
        "error_message": "",
        "signed_xdr": "",
    }

    with patch("routers.contracts.is_valid_base64", return_value=True):
        with patch(
            "routers.contracts.ContractsFlowService.get_flow_for_callback",
            return_value=flow,
        ):
            with patch(
                "routers.contracts.submit_signed_transaction",
                new=AsyncMock(
                    return_value={"ok": False, "tx_hash": "", "error": "submit failed"}
                ),
            ):
                with patch(
                    "routers.contracts.ContractsFlowService.update_flow_result",
                    return_value={
                        **flow,
                        "status": "failed",
                        "tx_hash": "",
                        "error_message": "submit failed",
                        "signed_xdr": "AAAAAA==",
                    },
                ):
                    response = await client.post(
                        "/contracts/callback/req-1",
                        form={"xdr": "AAAAAA=="},
                    )

    assert response.status_code == 400
    assert await response.get_json() == {
        "ok": False,
        "status": "failed",
        "error": "submit failed",
    }


@pytest.mark.asyncio
async def test_contracts_callback_rejects_malformed_base64(client):
    response = await client.post("/contracts/callback/req-1", form={"xdr": "bad!!!"})

    assert response.status_code == 400
    assert await response.get_json() == {
        "ok": False,
        "error": "Invalid or missing base64 data",
    }


@pytest.mark.asyncio
async def test_contracts_callback_rejects_unknown_or_foreign_flow(client):
    with patch("routers.contracts.is_valid_base64", return_value=True):
        with patch(
            "routers.contracts.ContractsFlowService.get_flow_for_callback",
            return_value=None,
        ):
            response = await client.post(
                "/contracts/callback/req-1", form={"xdr": "AAAAAA=="}
            )

    assert response.status_code == 404
    assert await response.get_json() == {"ok": False, "error": "Flow not found"}


CROWDFUNDING_FACTORY_ID = "CBFDMVVYQRLZJ6OG2JMV5LX6WUURW7DXRW6DRF2M6XOSZPIQOTNQT7RJ"
CAMPAIGN_ID = "CAWJLCMR46RJI2TO3BJOY4NRUP3JDNQ3AI6AD2OESZ2GOPCSPJX32BNG"
CROWDFUNDING_NETWORK = {
    "factory_id": CROWDFUNDING_FACTORY_ID,
    "rpc_url": "https://soroban-testnet.stellar.org",
    "network_passphrase": "Test SDF Network ; September 2015",
    "label": "Test network",
    "explorer": "testnet",
}
VALID_BENEFICIARY = "GBL5IU5BSAEJAZYMGBYNCDL3T4QC3FNGIMCK3AU7JVLELM3CFVYW7RVC"
CREATE_FORM = {
    "creator": str(VALID_USER),
    "name": "New playground",
    "description": "Equipment for the yard",
    "beneficiary": VALID_BENEFICIARY,
    "target": "300",
    "deadline": "2030-01-01T12:00",
}


def _crowdfunding_network():
    return patch(
        "routers.contracts.get_crowdfunding_network", return_value=CROWDFUNDING_NETWORK
    )


def _campaign_detail() -> dict:
    return {
        "address": CAMPAIGN_ID,
        "factory_address": CROWDFUNDING_FACTORY_ID,
        "index": 6,
        "deposit": 0,
        "deposit_display": "0",
        "max_refund_batch": 32,
        "refund_chunk_count": 1,
        "can_invest": True,
        "can_finalize": False,
        "can_refund": False,
        "summary": {
            "name": "New playground",
            "description": "Equipment for the yard",
            "status": "active",
            "status_label": "Active",
            "beneficiary": VALID_BENEFICIARY,
            "creator": str(VALID_USER),
            "target": 3000000000,
            "total": 1050000000,
            "target_display": "300",
            "total_display": "105",
            "remaining": 1950000000,
            "remaining_display": "195",
            "is_full": False,
            "deadline": 1893499200,
            "deadline_display": "2030-01-01 12:00 UTC",
            "created_at_display": "2026-12-22 14:00 UTC",
            "investor_count": 3,
            "allow_oversubscription": False,
            "force_payout": False,
            "progress_percent": 35.0,
        },
    }


@pytest.mark.asyncio
async def test_contracts_index_lists_crowdfunding_section(client):
    response = await client.get("/contracts")

    body = await response.get_data(as_text=True)
    assert "Crowdfunding" in body
    assert 'href="/contracts/crowdfunding"' in body


@pytest.mark.asyncio
async def test_crowdfunding_index_lists_active_campaigns_with_inline_create(client):
    campaigns = [{**_campaign_detail()["summary"], "address": CAMPAIGN_ID}]
    with _crowdfunding_network():
        with patch(
            "routers.contracts.load_active_campaigns",
            new=AsyncMock(return_value=campaigns),
        ):
            with patch(
                "routers.contracts.load_creation_terms",
                new=AsyncMock(return_value=_terms()),
            ):
                response = await client.get("/contracts/crowdfunding")

    assert response.status_code == 200
    body = await response.get_data(as_text=True)
    assert "Test network" in body
    assert 'data-cf-toggle="cf-create"' in body
    assert "New playground" in body
    assert '<span class="cf-amount">105</span>' in body
    assert "of 300" in body
    assert "35.0%" in body
    assert f'href="/contracts/crowdfunding/{CAMPAIGN_ID}"' in body
    assert "Invest →" in body
    assert "Factory details" in body
    assert CROWDFUNDING_FACTORY_ID in body
    assert "Could not load" not in body


def _terms() -> dict:
    return {
        "fee_raw": 10000000,
        "fee_display": "1",
        "token_label": "EURMTL",
        "limits": {
            "creation_fee_tokens": 1,
            "max_name_len": 128,
            "max_description_len": 4096,
            "min_duration": 600,
            "max_duration": 7776000,
            "max_refund_batch": 32,
        },
    }


@pytest.mark.asyncio
async def test_crowdfunding_index_explains_when_factory_is_not_configured(client):
    with patch(
        "routers.contracts.load_active_campaigns",
        new=AsyncMock(side_effect=ValueError("Crowdfunding factory is not configured")),
    ):
        response = await client.get("/contracts/crowdfunding")

    assert response.status_code == 200
    assert "Crowdfunding factory is not configured" in await response.get_data(
        as_text=True
    )


@pytest.mark.asyncio
async def test_crowdfunding_create_page_renders_form_fee_and_limits(client):
    with _crowdfunding_network():
        with patch(
            "routers.contracts.load_creation_terms",
            new=AsyncMock(return_value=_terms()),
        ):
            response = await client.get("/contracts/crowdfunding/create")

    assert response.status_code == 200
    body = await response.get_data(as_text=True)
    assert "Test network" in body
    assert "Creation fee <b>1 EURMTL</b>" in body
    assert "Non-refundable" in body
    assert "Create campaign →" in body
    assert "From 10 minutes to 90 days ahead" in body
    assert 'data-cf-days="7"' in body
    assert 'maxlength="128"' in body
    assert 'maxlength="4096"' in body
    assert "Investments stop at the target." in body
    assert 'data-cf-same="cf-creator"' in body
    for field in (
        "creator",
        "name",
        "description",
        "beneficiary",
        "target",
        "deadline",
        "allow_oversubscription",
        "force_payout",
    ):
        assert f'name="{field}"' in body
    assert CROWDFUNDING_FACTORY_ID not in body
    assert "not configured" not in body


@pytest.mark.asyncio
async def test_crowdfunding_create_page_warns_when_terms_are_unavailable(client):
    with _crowdfunding_network():
        with patch(
            "routers.contracts.load_creation_terms",
            new=AsyncMock(side_effect=ValueError("rpc is down")),
        ):
            response = await client.get("/contracts/crowdfunding/create")

    assert response.status_code == 200
    body = await response.get_data(as_text=True)
    assert "Could not load the creation fee and limits" in body
    assert "Create campaign →" in body


@pytest.mark.asyncio
async def test_crowdfunding_create_page_warns_when_factory_is_not_configured(client):
    with patch(
        "routers.contracts.get_crowdfunding_network",
        side_effect=ValueError("Crowdfunding factory is not configured"),
    ):
        response = await client.get("/contracts/crowdfunding/create")

    assert response.status_code == 200
    body = await response.get_data(as_text=True)
    assert "Crowdfunding factory is not configured" in body
    assert 'name="beneficiary"' not in body


@pytest.mark.asyncio
async def test_crowdfunding_create_prepare_stores_flow_with_campaign_and_network(
    client,
):
    prepared_uri = {
        "uri": "web+stellar:tx?xdr=abc",
        "xdr": "abc",
        "campaign_address": CAMPAIGN_ID,
        "salt": "00",
        "form_data": {},
    }
    with _crowdfunding_network():
        with patch(
            "routers.contracts.prepare_create_campaign",
            new=AsyncMock(return_value=prepared_uri),
        ) as prepare_mock:
            response = await client.post(
                "/contracts/crowdfunding/create/prepare", form=CREATE_FORM
            )
        data = await response.get_json()
        status_response = await client.get(
            f"/contracts/flow/{data['request_id']}/status"
        )

    assert response.status_code == 200
    assert data["ok"] is True
    assert data["campaign_address"] == CAMPAIGN_ID
    assert data["uri"] == "web+stellar:tx?xdr=abc"
    kwargs = prepare_mock.await_args.kwargs
    assert kwargs["form_data"]["name"] == "New playground"
    assert kwargs["form_data"]["target"] == "300"
    assert kwargs["callback_url"].endswith(f"/contracts/callback/{data['request_id']}")
    assert kwargs["origin_domain"]
    flow = (await status_response.get_json())["flow"]
    assert flow["contract_id"] == CAMPAIGN_ID
    assert flow["action_name"] == "create_campaign"
    assert flow["rpc_url"] == CROWDFUNDING_NETWORK["rpc_url"]
    assert flow["network_passphrase"] == CROWDFUNDING_NETWORK["network_passphrase"]


@pytest.mark.asyncio
async def test_crowdfunding_create_prepare_rejects_invalid_form_before_network(client):
    with _crowdfunding_network():
        with patch(
            "services.contracts.handlers.crowdfunding_contract.get_crowdfunding_network",
            return_value=CROWDFUNDING_NETWORK,
        ):
            with patch(
                "services.contracts.handlers.crowdfunding_contract.read_contract_value",
                new=AsyncMock(
                    return_value={
                        "map": [
                            {
                                "key": {"symbol": "max_name_len"},
                                "val": {"u32": 128},
                            },
                            {
                                "key": {"symbol": "max_description_len"},
                                "val": {"u32": 4096},
                            },
                            {
                                "key": {"symbol": "min_duration"},
                                "val": {"u64": "600"},
                            },
                            {
                                "key": {"symbol": "max_duration"},
                                "val": {"u64": "7776000"},
                            },
                        ]
                    }
                ),
            ):
                response = await client.post(
                    "/contracts/crowdfunding/create/prepare",
                    form={**CREATE_FORM, "name": "   "},
                )

    assert response.status_code == 400
    assert (await response.get_json())["error"] == "Campaign name is required"


@pytest.mark.asyncio
async def test_crowdfunding_callback_submits_to_the_flow_network(client):
    prepared_uri = {
        "uri": "web+stellar:tx?xdr=abc",
        "xdr": "abc",
        "campaign_address": CAMPAIGN_ID,
        "salt": "00",
        "form_data": {},
    }
    with _crowdfunding_network():
        with patch(
            "routers.contracts.prepare_create_campaign",
            new=AsyncMock(return_value=prepared_uri),
        ):
            create_response = await client.post(
                "/contracts/crowdfunding/create/prepare", form=CREATE_FORM
            )
        prepared = await create_response.get_json()
        with patch(
            "routers.contracts.submit_signed_transaction",
            new=AsyncMock(return_value={"ok": True, "tx_hash": "abc123", "error": ""}),
        ) as submit_mock:
            response = await client.post(
                f"/contracts/callback/{prepared['request_id']}",
                form={"xdr": "AAAAAA=="},
            )

    assert response.status_code == 200
    kwargs = submit_mock.await_args.kwargs
    assert kwargs["rpc_url"] == CROWDFUNDING_NETWORK["rpc_url"]
    assert kwargs["network_passphrase"] == CROWDFUNDING_NETWORK["network_passphrase"]


@pytest.mark.asyncio
async def test_crowdfunding_detail_renders_verified_campaign_with_invest_action(client):
    with patch(
        "routers.contracts.load_campaign_detail",
        new=AsyncMock(return_value=_campaign_detail()),
    ) as load_mock:
        with _crowdfunding_network():
            response = await client.get(
                f"/contracts/crowdfunding/{CAMPAIGN_ID}?investor={VALID_USER}"
            )

    assert response.status_code == 200
    body = await response.get_data(as_text=True)
    assert "New playground" in body
    assert "Equipment for the yard" in body
    assert '<span class="cf-amount">105</span>' in body
    assert "of 300" in body
    assert "Your contribution" in body
    assert 'data-cf-state="invest"' in body
    assert 'data-cf-state="finalize"' not in body
    assert "195 EURMTL available" in body
    assert "Investments capped at 300 EURMTL" in body
    assert "Campaign details" in body
    assert "Contract details" in body
    assert f"https://stellar.expert/explorer/testnet/contract/{CAMPAIGN_ID}" in body
    load_mock.assert_awaited_once_with(CAMPAIGN_ID, str(VALID_USER))


@pytest.mark.asyncio
async def test_crowdfunding_detail_offers_finalize_by_state(client):
    overdue = _campaign_detail()
    overdue.update(can_invest=False, can_finalize=True)
    full = _campaign_detail()
    full.update(can_invest=False, can_finalize=True)
    full["summary"].update(
        is_full=True, target_reached=True, total=3000000000, total_display="300"
    )
    with patch(
        "routers.contracts.load_campaign_detail",
        new=AsyncMock(return_value=overdue),
    ):
        overdue_body = await (
            await client.get(f"/contracts/crowdfunding/{CAMPAIGN_ID}")
        ).get_data(as_text=True)
    with patch(
        "routers.contracts.load_campaign_detail",
        new=AsyncMock(return_value=full),
    ):
        full_body = await (
            await client.get(f"/contracts/crowdfunding/{CAMPAIGN_ID}")
        ).get_data(as_text=True)

    assert 'data-cf-state="finalize"' in overdue_body
    assert "Finalize campaign →" in overdue_body
    assert "will enable refunds" in overdue_body
    assert 'data-cf-state="invest"' not in overdue_body
    assert "✓ Target reached" in full_body
    assert "Finalize campaign →" in full_body


@pytest.mark.asyncio
async def test_crowdfunding_detail_offers_refund_and_batch_in_refunding(client):
    campaign = _campaign_detail()
    campaign.update(can_invest=False, can_finalize=False, can_refund=True)
    campaign["summary"].update(status="refunding", status_label="Refunding")
    with patch(
        "routers.contracts.load_campaign_detail",
        new=AsyncMock(return_value=campaign),
    ):
        response = await client.get(
            f"/contracts/crowdfunding/{CAMPAIGN_ID}?investor={VALID_USER}"
        )

    body = await response.get_data(as_text=True)
    assert 'data-cf-state="refund"' in body
    assert "Claim refund →" in body
    assert "Batch refunds" in body
    assert "Refund chunk →" in body
    assert '<option value="0">' in body


@pytest.mark.asyncio
async def test_crowdfunding_detail_shows_finished_states(client):
    paid = _campaign_detail()
    paid.update(can_invest=False, can_finalize=False, can_refund=False)
    paid["summary"].update(status="paid", status_label="Paid")
    with patch(
        "routers.contracts.load_campaign_detail",
        new=AsyncMock(return_value=paid),
    ):
        body = await (
            await client.get(f"/contracts/crowdfunding/{CAMPAIGN_ID}")
        ).get_data(as_text=True)
    assert 'data-cf-state="paid"' in body
    assert "105 EURMTL paid to the beneficiary" in body
    assert "data-cf-prepare" not in body


@pytest.mark.asyncio
async def test_crowdfunding_detail_returns_404_for_foreign_campaign(client):
    with patch(
        "routers.contracts.load_campaign_detail",
        new=AsyncMock(side_effect=LookupError("Campaign is not registered")),
    ):
        response = await client.get(f"/contracts/crowdfunding/{CAMPAIGN_ID}")

    assert response.status_code == 404


@pytest.mark.asyncio
async def test_crowdfunding_action_prepare_returns_flow_for_campaign(client):
    with _crowdfunding_network():
        with patch(
            "routers.contracts.load_campaign_detail",
            new=AsyncMock(return_value=_campaign_detail()),
        ):
            with patch(
                "routers.contracts.prepare_campaign_action",
                new=AsyncMock(
                    return_value={"uri": "web+stellar:tx?xdr=abc", "xdr": "abc"}
                ),
            ) as prepare_mock:
                response = await client.post(
                    f"/contracts/crowdfunding/{CAMPAIGN_ID}/actions/invest/prepare",
                    form={"user": str(VALID_USER), "amount": "2.5"},
                )

    assert response.status_code == 200
    data = await response.get_json()
    assert data["ok"] is True
    assert data["uri"] == "web+stellar:tx?xdr=abc"
    kwargs = prepare_mock.await_args.kwargs
    assert kwargs["campaign_address"] == CAMPAIGN_ID
    assert kwargs["action"] == "invest"
    assert kwargs["form_data"] == {
        "user": str(VALID_USER),
        "amount": "2.5",
        "chunk": "",
    }


@pytest.mark.asyncio
async def test_crowdfunding_refund_chunk_prepare_returns_chunk_investors(client):
    campaign = _campaign_detail()
    campaign.update(can_invest=False, can_finalize=False, can_refund=True)
    with _crowdfunding_network():
        with patch(
            "routers.contracts.load_campaign_detail",
            new=AsyncMock(return_value=campaign),
        ):
            with patch(
                "routers.contracts.prepare_campaign_action",
                new=AsyncMock(
                    return_value={
                        "uri": "web+stellar:tx?xdr=abc",
                        "xdr": "abc",
                        "chunk": 0,
                        "investors": [str(VALID_USER)],
                    }
                ),
            ) as prepare_mock:
                response = await client.post(
                    f"/contracts/crowdfunding/{CAMPAIGN_ID}/actions/refund_chunk/prepare",
                    form={"user": str(VALID_USER), "amount": "", "chunk": "0"},
                )

    assert response.status_code == 200
    data = await response.get_json()
    assert data["ok"] is True
    assert data["chunk"] == 0
    assert data["investors"] == [str(VALID_USER)]
    assert prepare_mock.await_args.kwargs["action"] == "refund_chunk"
    assert prepare_mock.await_args.kwargs["form_data"]["chunk"] == "0"


@pytest.mark.asyncio
async def test_crowdfunding_action_prepare_rejects_unsupported_action(client):
    with patch(
        "routers.contracts.load_campaign_detail",
        new=AsyncMock(return_value=_campaign_detail()),
    ):
        response = await client.post(
            f"/contracts/crowdfunding/{CAMPAIGN_ID}/actions/rescue/prepare",
            form={"user": str(VALID_USER)},
        )

    assert response.status_code == 400
    assert (await response.get_json())["error"] == "Unsupported campaign action"
