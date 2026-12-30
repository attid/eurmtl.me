from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from stellar_sdk import Keypair, StrKey, xdr as stellar_xdr

from services.contracts.handlers.crowdfunding_contract import (
    CREATE_CAMPAIGN_DISK_READ_BYTES,
    CREATE_CAMPAIGN_INSTRUCTIONS,
    CREATE_CAMPAIGN_RESOURCE_FEE,
    CREATE_CAMPAIGN_WRITE_BYTES,
    CROWDFUNDING_SECTION_ID,
    _decorate_summary,
    build_create_campaign_footprint,
    build_create_campaign_parameters,
    decode_scval_json,
    derive_campaign_address,
    format_token_amount,
    load_active_campaigns,
    load_campaign_detail,
    load_creation_terms,
    parse_token_amount,
    prepare_campaign_action,
    prepare_create_campaign,
    validate_action_form,
    validate_create_form,
)
from services.contracts.registry import get_contract, list_public_contracts

FACTORY_ID = "CBFDMVVYQRLZJ6OG2JMV5LX6WUURW7DXRW6DRF2M6XOSZPIQOTNQT7RJ"
CAMPAIGN_ID = "CAWJLCMR46RJI2TO3BJOY4NRUP3JDNQ3AI6AD2OESZ2GOPCSPJX32BNG"
FACTORY_WASM_HASH = "b692b6269edf3d3934fdcb77ae5ca50a936b9de047ead586577543fcda650d2d"
CAMPAIGN_WASM_HASH = "6efa8ffe2c068d5ab0af86fc30eeb41fe6ddfa7daf56ebdc04099a644dbed472"
TESTNET_PASSPHRASE = "Test SDF Network ; September 2015"
NETWORK = {
    "factory_id": FACTORY_ID,
    "rpc_url": "https://soroban-testnet.stellar.org",
    "network_passphrase": TESTNET_PASSPHRASE,
}
CREATOR = "GBL5IU5BSAEJAZYMGBYNCDL3T4QC3FNGIMCK3AU7JVLELM3CFVYW7RVC"
INVESTOR = "GDM6FMAD6VDM2YHA3RQ2T7LT7BFMMHVP5XUKFD6BPP6GUZ35MP4TU7HZ"
REFUNDED_INVESTOR = "GCZZNBZE5L6K7WZHVOI6UR5SPLVH35PBVVPPUIEGN4XAXX7ELBTRONAJ"
BENEFICIARY = "GAUEZN36LWFA4FMWSN65N4XXF7PGKGUOOQPUS74ZHHM42VZBDL77TJ2L"
# Ответ фабрики limits() на testnet (фабрика v5).
LIMITS = {
    "creation_fee_tokens": 1,
    "max_name_len": 128,
    "max_description_len": 4096,
    "min_duration": 600,
    "max_duration": 7776000,
    "max_refund_batch": 32,
}
NOW = 1_800_000_000
DEADLINE = NOW + 30 * 86_400
CREATED_AT = 1797980000


def _future_deadline(days: int = 30) -> str:
    return (datetime.now(tz=UTC) + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M")


def _create_form(**overrides) -> dict:
    form_data = {
        "creator": CREATOR,
        "name": "New playground",
        "description": "Equipment for the yard",
        "beneficiary": BENEFICIARY,
        "target": "300",
        "deadline": datetime.fromtimestamp(DEADLINE, tz=UTC).strftime("%Y-%m-%dT%H:%M"),
        "allow_oversubscription": "",
        "force_payout": "",
    }
    form_data.update(overrides)
    return form_data


def _summary(**overrides) -> dict:
    summary = {
        "status": "Active",
        "name": "New playground",
        "description": "",
        "factory": FACTORY_ID,
        "creator": CREATOR,
        "beneficiary": BENEFICIARY,
        "token": "CBE3XDXXDMK3UVAPFQX2WZUHM2IPWQ3WUEHAG7HG5YH46LQTXJM4MMO4",
        "target": 3000000000,
        "total": 1050000000,
        "deadline": DEADLINE,
        "investor_count": 3,
        "allow_oversubscription": False,
        "force_payout": False,
    }
    summary.update(overrides)
    return summary


def _to_scval_json(key: str, value):
    if isinstance(value, bool):
        return {"bool": value}
    if key in {"target", "total"}:
        return {"i128": str(value)}
    if key in {"deadline", "min_duration", "max_duration"}:
        return {"u64": str(value)}
    if key in {
        "investor_count",
        "max_name_len",
        "max_description_len",
        "creation_fee_tokens",
        "max_refund_batch",
    }:
        return {"u32": value}
    if key == "status":
        return {"vec": [{"symbol": value}]}
    if isinstance(value, str) and value.startswith("C"):
        return {"address": value}
    return {"string": value}


def scval_to_address(value) -> str:
    return StrKey.encode_ed25519_public_key(
        value.address.account_id.account_id.ed25519.uint256
    )


async def _fake_read(contract_id, function_name, params=None, rpc_url=""):
    responses = {
        (FACTORY_ID, "active_count"): {"u32": 4},
        (FACTORY_ID, "max_page"): {"u32": 100},
        (FACTORY_ID, "campaign_count"): {"u32": 6},
        (FACTORY_ID, "campaign_wasm"): {"bytes": CAMPAIGN_WASM_HASH},
        (FACTORY_ID, "is_campaign"): {"bool": True},
        (FACTORY_ID, "factory"): {"address": FACTORY_ID},
        (FACTORY_ID, "creation_fee"): {"i128": "10000000"},
        (CAMPAIGN_ID, "factory"): {"address": FACTORY_ID},
        (CAMPAIGN_ID, "max_refund_batch"): {"u32": 32},
        (CAMPAIGN_ID, "description"): {"string": "Equipment for the yard"},
        (CAMPAIGN_ID, "investor_chunk_count"): {"u32": 1},
        (FACTORY_ID, "limits"): {
            "map": [
                {"key": {"symbol": key}, "val": _to_scval_json(key, value)}
                for key, value in LIMITS.items()
            ]
        },
    }
    if function_name == "active_campaigns":
        return {"vec": [{"address": CAMPAIGN_ID}]}
    if function_name in {"get_campaign_summary", "summary"}:
        return {
            "map": [
                {"key": {"symbol": key}, "val": _to_scval_json(key, value)}
                for key, value in _summary().items()
            ]
        }
    if function_name == "campaign_info":
        return {
            "map": [
                {"key": {"symbol": "creator"}, "val": {"address": CREATOR}},
                {"key": {"symbol": "created_at"}, "val": {"u64": str(CREATED_AT)}},
                {"key": {"symbol": "index"}, "val": {"u32": 6}},
            ]
        }
    if function_name == "investors":
        return {"vec": [{"address": INVESTOR}, {"address": REFUNDED_INVESTOR}]}
    if function_name == "deposit_of":
        investor = scval_to_address(params[0])
        return {"i128": "25000000" if investor in {CREATOR, INVESTOR} else "0"}
    return responses[(contract_id, function_name)]


def _patched_reads():
    return patch(
        "services.contracts.handlers.crowdfunding_contract.read_contract_value",
        new=AsyncMock(side_effect=_fake_read),
    )


def _network():
    return patch(
        "services.contracts.handlers.crowdfunding_contract.get_crowdfunding_network",
        return_value=NETWORK,
    )


def test_crowdfunding_section_is_publicly_registered():
    contract = get_contract(CROWDFUNDING_SECTION_ID)

    assert contract is not None
    assert contract["title"] == "Crowdfunding"
    assert contract["public"] is True
    assert CROWDFUNDING_SECTION_ID in {
        item["contract_id"] for item in list_public_contracts()
    }


def test_decode_scval_json_decodes_map_vec_and_string_numbers():
    value = {
        "map": [
            {"key": {"symbol": "deadline"}, "val": {"u64": "1797978660"}},
            {"key": {"symbol": "status"}, "val": {"vec": [{"symbol": "active"}]}},
            {
                "key": {"symbol": "addresses"},
                "val": {"vec": [{"address": CAMPAIGN_ID}]},
            },
            {"key": {"symbol": "force_payout"}, "val": {"bool": True}},
        ]
    }

    assert decode_scval_json(value) == {
        "deadline": 1797978660,
        "status": ["active"],
        "addresses": [CAMPAIGN_ID],
        "force_payout": True,
    }


def test_token_amount_helpers_use_stellar_seven_decimal_places():
    assert format_token_amount(1050000000) == "105"
    assert format_token_amount(25000000) == "2.5"
    assert parse_token_amount("10,5") == 105000000

    with pytest.raises(ValueError, match="more than 7 decimal places"):
        parse_token_amount("0.00000001")
    with pytest.raises(ValueError, match="greater than zero"):
        parse_token_amount("0")


def test_validate_create_form_normalizes_checkbox_and_decimal_input():
    normalized = validate_create_form(
        _create_form(allow_oversubscription="on", target="300,5"),
        LIMITS,
        now_timestamp=NOW,
    )

    assert normalized == {
        "creator": CREATOR,
        "name": "New playground",
        "description": "Equipment for the yard",
        "beneficiary": BENEFICIARY,
        "target": 3005000000,
        "deadline": DEADLINE,
        "allow_oversubscription": True,
        "force_payout": False,
    }


@pytest.mark.parametrize(
    "overrides, message",
    [
        ({"name": "  "}, "Campaign name is required"),
        ({"name": "Ё" * 129}, "must not exceed 128 bytes"),
        ({"description": "Ы" * 2049}, "must not exceed 4096 bytes"),
        ({"beneficiary": "GABC"}, "beneficiary"),
        ({"creator": "GABC"}, "creator"),
        ({"target": "abc"}, "decimal number"),
        (
            {"deadline": "2030-01-01T00:00"},
            "must be within 7776000 seconds",
        ),
        ({"deadline": _future_deadline(91)}, "must be within 7776000 seconds"),
        ({"deadline": _future_deadline(0)}, "at least 600 seconds ahead"),
    ],
)
def test_validate_create_form_rejects_invalid_input(overrides, message):
    form_data = _create_form(**overrides)
    now = NOW if "2030" in form_data["deadline"] else None

    with pytest.raises(ValueError, match=message):
        validate_create_form(form_data, LIMITS, now_timestamp=now)


def test_derive_campaign_address_matches_contract_id_from_deployer():
    address = derive_campaign_address(FACTORY_ID, bytes(32), TESTNET_PASSPHRASE)

    # Тот же адрес, что выдаёт derive-contract-id.py проекта контракта (другой SDK).
    assert address == "CBNCULX4PWIC3U4VTIJWR75NP42AYKZQL7POMWF4VAESIVVAHZJHVLJT"


def test_derive_campaign_address_depends_on_salt_and_network():
    first = derive_campaign_address(FACTORY_ID, bytes(32), TESTNET_PASSPHRASE)
    other_salt = derive_campaign_address(
        FACTORY_ID, bytes([1] * 32), TESTNET_PASSPHRASE
    )
    other_network = derive_campaign_address(
        FACTORY_ID, bytes(32), "Public Global Stellar Network ; September 2015"
    )

    assert first != other_salt
    assert first != other_network


def test_build_create_campaign_parameters_orders_contract_arguments():
    salt = bytes([7] * 32)
    normalized = validate_create_form(
        _create_form(force_payout="on"), LIMITS, now_timestamp=NOW
    )

    parameters = build_create_campaign_parameters(normalized, salt)

    # Порядок фабрики v5: creator, salt, beneficiary, target, deadline,
    # allow_oversubscription, force_payout, name, description.
    assert [parameter.type for parameter in parameters] == [
        stellar_xdr.SCValType.SCV_ADDRESS,
        stellar_xdr.SCValType.SCV_BYTES,
        stellar_xdr.SCValType.SCV_ADDRESS,
        stellar_xdr.SCValType.SCV_I128,
        stellar_xdr.SCValType.SCV_U64,
        stellar_xdr.SCValType.SCV_BOOL,
        stellar_xdr.SCValType.SCV_BOOL,
        stellar_xdr.SCValType.SCV_STRING,
        stellar_xdr.SCValType.SCV_STRING,
    ]
    assert parameters[0].address.account_id.account_id.ed25519.uint256 == (
        Keypair.from_public_key(CREATOR).raw_public_key()
    )
    assert parameters[1].bytes.sc_bytes == salt
    assert parameters[2].address.account_id.account_id.ed25519.uint256 == (
        Keypair.from_public_key(BENEFICIARY).raw_public_key()
    )
    assert parameters[4].u64.uint64 == DEADLINE
    assert parameters[5].b is False
    assert parameters[6].b is True
    assert parameters[7].str.sc_string == b"New playground"
    assert parameters[8].str.sc_string == b"Equipment for the yard"


def test_build_create_campaign_footprint_lists_code_and_storage_keys():
    footprint = build_create_campaign_footprint(
        factory_id=FACTORY_ID,
        factory_wasm_hash=FACTORY_WASM_HASH,
        campaign_wasm_hash=CAMPAIGN_WASM_HASH,
        campaign_address=CAMPAIGN_ID,
        campaign_count=6,
        active_count=4,
    )

    assert [key.contract_code.hash.hash for key in footprint["read_only"]] == [
        bytes.fromhex(FACTORY_WASM_HASH),
        bytes.fromhex(CAMPAIGN_WASM_HASH),
    ]
    read_write = [
        stellar_xdr.LedgerKey.from_xdr(key.to_xdr()) for key in footprint["read_write"]
    ]
    assert {key.type for key in read_write} == {
        stellar_xdr.LedgerEntryType.CONTRACT_DATA
    }
    instance_contracts = [
        StrKey.encode_contract(key.contract_data.contract.contract_id.contract_id.hash)
        for key in read_write
        if key.contract_data.key.type
        == stellar_xdr.SCValType.SCV_LEDGER_KEY_CONTRACT_INSTANCE
    ]
    assert instance_contracts == [FACTORY_ID, CAMPAIGN_ID]

    campaign_at = read_write[1].contract_data.key.vec.sc_vec
    assert campaign_at[0].sym.sc_symbol == b"CampaignAt"
    assert campaign_at[1].u32.uint32 == 6
    campaign_info = read_write[2].contract_data.key.vec.sc_vec
    assert campaign_info[0].sym.sc_symbol == b"CampaignInfo"
    assert StrKey.encode_contract(
        campaign_info[1].address.contract_id.contract_id.hash
    ) == (CAMPAIGN_ID)
    active_at = read_write[3].contract_data.key.vec.sc_vec
    assert active_at[0].sym.sc_symbol == b"ActiveAt"
    assert active_at[1].u32.uint32 == 4
    assert all(
        key.contract_data.durability == stellar_xdr.ContractDataDurability.PERSISTENT
        for key in read_write
    )


@pytest.mark.asyncio
async def test_load_active_campaigns_reads_pages_and_attaches_addresses():
    with _network():
        with _patched_reads() as read_mock:
            campaigns = await load_active_campaigns(now_timestamp=NOW)

    assert campaigns == [
        {
            **_summary(),
            "status": "active",
            "status_label": "Funding open",
            "address": CAMPAIGN_ID,
            "target_display": "300",
            "total_display": "105",
            "deadline_display": "2027-02-14 08:00 UTC",
            "progress_percent": 35.0,
            "remaining": 1950000000,
            "remaining_display": "195",
            "is_full": False,
            "target_reached": False,
            "ladder": False,
            "milestone": 0,
            "milestone_display": "",
            "milestone_percent": 0.0,
            "minimum_percent": 0.0,
        }
    ]
    assert read_mock.await_args.kwargs["rpc_url"] == NETWORK["rpc_url"]


def test_decorate_summary_ladder_for_uncapped_campaign_above_minimum():
    # 330 из 300 без капа: полоса идёт до 600, минимум на середине.
    summary = _summary(allow_oversubscription=True, total=3_300_000_000)

    decorated = _decorate_summary(summary, NOW)

    assert decorated["status_label"] == "Funding open"
    assert decorated["ladder"] is True
    assert decorated["milestone"] == 6_000_000_000
    assert decorated["milestone_display"] == "600"
    assert decorated["milestone_percent"] == 55.0
    assert decorated["minimum_percent"] == 50.0
    assert decorated["progress_percent"] == 100.0

    # 630 из 300: следующий рубеж 900.
    next_step = _decorate_summary(
        _summary(allow_oversubscription=True, total=6_300_000_000), NOW
    )

    assert next_step["milestone_display"] == "900"
    assert next_step["milestone_percent"] == 70.0
    assert next_step["minimum_percent"] == 33.33


def test_decorate_summary_ladder_off_after_deadline_and_with_cap():
    uncapped = _summary(allow_oversubscription=True, total=3_300_000_000)

    overdue = _decorate_summary(uncapped, DEADLINE + 1)
    assert overdue["ladder"] is False
    assert overdue["milestone_percent"] == 0.0
    assert overdue["status_label"] == "Active"

    capped = _decorate_summary(_summary(total=3_300_000_000), NOW)
    assert capped["ladder"] is False
    assert capped["is_full"] is True
    assert capped["status_label"] == "Active"


def test_decorate_summary_target_reached_ignores_cap():
    # Без капа is_full всегда False — текст финализации выбирает target_reached.
    uncapped = _decorate_summary(
        _summary(allow_oversubscription=True, total=3_000_000_000), DEADLINE + 1
    )
    assert uncapped["target_reached"] is True
    assert uncapped["is_full"] is False

    below = _decorate_summary(_summary(allow_oversubscription=True), NOW)
    assert below["target_reached"] is False


@pytest.mark.asyncio
async def test_load_campaign_detail_verifies_factory_and_exposes_flags():
    with _network():
        with _patched_reads():
            active = await load_campaign_detail(CAMPAIGN_ID, CREATOR, now_timestamp=0)
            overdue = await load_campaign_detail(
                CAMPAIGN_ID, now_timestamp=DEADLINE + 1
            )

    assert active["factory_address"] == FACTORY_ID
    assert active["summary"]["description"] == "Equipment for the yard"
    assert active["deposit"] == 25000000
    assert active["deposit_display"] == "2.5"
    assert active["can_invest"] is True
    assert active["can_finalize"] is False
    assert active["can_refund"] is False
    assert overdue["can_invest"] is False
    assert overdue["can_finalize"] is True
    assert active["max_refund_batch"] == 32
    assert active["refund_chunk_count"] == 1


@pytest.mark.asyncio
async def test_load_campaign_detail_offers_early_finalize_when_full():
    async def full_read(contract_id, function_name, params=None, rpc_url=""):
        value = await _fake_read(contract_id, function_name, params, rpc_url)
        if function_name in {"get_campaign_summary", "summary"}:
            value = {
                "map": [
                    {"key": {"symbol": key}, "val": _to_scval_json(key, item)}
                    for key, item in _summary(total=3000000000).items()
                ]
            }
        return value

    with _network():
        with patch(
            "services.contracts.handlers.crowdfunding_contract.read_contract_value",
            new=AsyncMock(side_effect=full_read),
        ):
            detail = await load_campaign_detail(CAMPAIGN_ID, now_timestamp=0)

    assert detail["can_finalize"] is True
    assert detail["can_invest"] is False


@pytest.mark.asyncio
async def test_load_campaign_detail_flags_refunds_when_campaign_is_refunding():
    async def refunding_read(contract_id, function_name, params=None, rpc_url=""):
        value = await _fake_read(contract_id, function_name, params, rpc_url)
        if function_name in {"get_campaign_summary", "summary"}:
            value = {
                "map": [
                    {"key": {"symbol": key}, "val": _to_scval_json(key, item)}
                    for key, item in _summary(status="Refunding").items()
                ]
            }
        return value

    with _network():
        with patch(
            "services.contracts.handlers.crowdfunding_contract.read_contract_value",
            new=AsyncMock(side_effect=refunding_read),
        ):
            detail = await load_campaign_detail(CAMPAIGN_ID, now_timestamp=DEADLINE + 1)

    assert detail["summary"]["status_label"] == "Refunding"
    assert detail["can_refund"] is True
    assert detail["can_finalize"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("foreign_field", ["is_campaign", "factory"])
async def test_load_campaign_detail_rejects_campaign_not_from_factory(foreign_field):
    async def foreign_read(contract_id, function_name, params=None, rpc_url=""):
        value = await _fake_read(contract_id, function_name, params, rpc_url)
        if function_name == foreign_field:
            return (
                {"bool": False}
                if foreign_field == "is_campaign"
                else {"address": CAMPAIGN_ID}
            )
        return value

    with _network():
        with patch(
            "services.contracts.handlers.crowdfunding_contract.read_contract_value",
            new=AsyncMock(side_effect=foreign_read),
        ):
            with pytest.raises(LookupError):
                await load_campaign_detail(CAMPAIGN_ID)


def test_validate_action_form_maps_invest_and_refund_batch():
    invested = validate_action_form(
        "invest", {"user": CREATOR, "amount": "1,5", "limit": ""}
    )
    chunk = validate_action_form("refund_chunk", {"user": CREATOR, "chunk": "3"})

    assert invested == {"user": CREATOR, "amount_raw": 15000000}
    assert chunk == {"user": CREATOR, "chunk": 3}
    assert validate_action_form("finalize", {"user": CREATOR}) == {"user": CREATOR}

    with pytest.raises(ValueError, match="Unsupported campaign action"):
        validate_action_form("rescue", {"user": CREATOR})
    with pytest.raises(ValueError, match="Refund chunk"):
        validate_action_form("refund_chunk", {"user": CREATOR, "chunk": "-1"})
    with pytest.raises(ValueError, match="account address"):
        validate_action_form("invest", {"user": "GABC", "amount": "1"})


@pytest.mark.asyncio
async def test_load_creation_terms_reads_fee_and_limits_from_factory():
    with _network():
        with _patched_reads():
            terms = await load_creation_terms()

    assert terms == {
        "fee_raw": 10000000,
        "fee_display": "1",
        "token_label": "EURMTL",
        "limits": LIMITS,
    }


@pytest.mark.asyncio
async def test_prepare_create_campaign_reads_limits_and_simulates_create_call():
    with _network():
        with _patched_reads():
            with patch(
                "services.contracts.handlers.crowdfunding_contract.prepare_contract_transaction_uri",
                new=AsyncMock(
                    return_value={"uri": "web+stellar:tx?xdr=abc", "xdr": "abc"}
                ),
            ) as prepare_mock:
                result = await prepare_create_campaign(
                    form_data=_create_form(deadline=_future_deadline(30)),
                    callback_url="https://eurmtl.me/contracts/callback/req-1",
                    origin_domain="eurmtl.me",
                    signer_secret=Keypair.random().secret,
                )

    kwargs = prepare_mock.await_args.kwargs
    assert kwargs["rpc_url"] == NETWORK["rpc_url"]
    assert kwargs["contract_id"] == FACTORY_ID
    assert kwargs["function_name"] == "create_campaign"
    assert kwargs["source_account_id"] == CREATOR
    assert kwargs["network_passphrase"] == TESTNET_PASSPHRASE
    assert len(kwargs["parameters"]) == 9
    assert kwargs["parameters"][7].str.sc_string == b"New playground"
    assert kwargs["parameters"][8].str.sc_string == b"Equipment for the yard"
    assert kwargs["parameters"][1].bytes.sc_bytes == bytes.fromhex(result["salt"])
    assert result["campaign_address"] == derive_campaign_address(
        FACTORY_ID, bytes.fromhex(result["salt"]), TESTNET_PASSPHRASE
    )


@pytest.mark.asyncio
async def test_prepare_create_campaign_rejects_form_against_factory_limits():
    with _network():
        with _patched_reads():
            with pytest.raises(ValueError, match="must be within 7776000 seconds"):
                await prepare_create_campaign(
                    form_data=_create_form(deadline="2030-01-01T00:00"),
                    callback_url="https://eurmtl.me/contracts/callback/req-1",
                    origin_domain="eurmtl.me",
                    signer_secret=Keypair.random().secret,
                )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "action, form_data, function_name",
    [
        ("invest", {"user": CREATOR, "amount": "2"}, "invest"),
        ("finalize", {"user": CREATOR}, "finalize"),
        ("refund", {"user": CREATOR}, "refund"),
    ],
)
async def test_prepare_campaign_action_maps_actions_to_contract_calls(
    action, form_data, function_name
):
    with _network():
        with patch(
            "services.contracts.handlers.crowdfunding_contract.prepare_contract_transaction_uri",
            new=AsyncMock(return_value={"uri": "web+stellar:tx?xdr=abc", "xdr": "abc"}),
        ) as prepare_mock:
            await prepare_campaign_action(
                campaign_address=CAMPAIGN_ID,
                action=action,
                form_data=form_data,
                callback_url="https://eurmtl.me/contracts/callback/req-2",
                origin_domain="eurmtl.me",
                signer_secret=Keypair.random().secret,
            )

    kwargs = prepare_mock.await_args.kwargs
    assert kwargs["contract_id"] == CAMPAIGN_ID
    assert kwargs["function_name"] == function_name
    assert kwargs["source_account_id"] == CREATOR
    assert kwargs["rpc_url"] == NETWORK["rpc_url"]
    assert kwargs["network_passphrase"] == TESTNET_PASSPHRASE


@pytest.mark.asyncio
async def test_prepare_refund_chunk_sends_chunk_and_returns_its_investors():
    with _network():
        with _patched_reads():
            with patch(
                "services.contracts.handlers.crowdfunding_contract.prepare_contract_transaction_uri",
                new=AsyncMock(
                    return_value={"uri": "web+stellar:tx?xdr=abc", "xdr": "abc"}
                ),
            ) as prepare_mock:
                result = await prepare_campaign_action(
                    campaign_address=CAMPAIGN_ID,
                    action="refund_chunk",
                    form_data={"user": CREATOR, "chunk": "0"},
                    callback_url="https://eurmtl.me/contracts/callback/req-3",
                    origin_domain="eurmtl.me",
                    signer_secret=Keypair.random().secret,
                )

    kwargs = prepare_mock.await_args.kwargs
    assert kwargs["function_name"] == "refund_chunk"
    assert kwargs["message"] == "Refund crowdfunding deposits of chunk 0 (2 investors)"
    [chunk] = kwargs["parameters"]
    assert chunk.u32.uint32 == 0
    assert result["chunk"] == 0
    assert result["investors"] == [INVESTOR, REFUNDED_INVESTOR]


@pytest.mark.asyncio
async def test_prepare_refund_chunk_rejects_empty_chunk():
    with _network():
        with patch(
            "services.contracts.handlers.crowdfunding_contract.read_contract_value",
            new=AsyncMock(return_value={"vec": []}),
        ):
            with pytest.raises(ValueError, match="no investors"):
                await prepare_campaign_action(
                    campaign_address=CAMPAIGN_ID,
                    action="refund_chunk",
                    form_data={"user": CREATOR, "chunk": "7"},
                    callback_url="https://eurmtl.me/contracts/callback/req-3",
                    origin_domain="eurmtl.me",
                    signer_secret=Keypair.random().secret,
                )


def test_manual_footprint_reserve_keeps_testnet_verified_resources():
    # Запасной путь (вне сайта): значения, которыми create_campaign прошла на
    # testnet без симуляции 22.12.2026.
    assert {
        "instructions": CREATE_CAMPAIGN_INSTRUCTIONS,
        "disk_read_bytes": CREATE_CAMPAIGN_DISK_READ_BYTES,
        "write_bytes": CREATE_CAMPAIGN_WRITE_BYTES,
        "resource_fee": CREATE_CAMPAIGN_RESOURCE_FEE,
    } == {
        "instructions": 20_000_000,
        "disk_read_bytes": 100_000,
        "write_bytes": 20_000,
        "resource_fee": 1_000_000,
    }


@pytest.mark.asyncio
async def test_load_active_campaigns_skips_campaign_it_cannot_read():
    broken = "CBVOM6HIYE64RCYIYA67VDCJXVIM6IQ7J4ZJTSY322O3HC6OX76ZQQCF"

    async def partial_read(contract_id, function_name, params=None, rpc_url=""):
        if contract_id == broken:
            raise ValueError("simulateTransaction returned no results")
        if function_name == "active_campaigns":
            return {"vec": [{"address": broken}, {"address": CAMPAIGN_ID}]}
        return await _fake_read(contract_id, function_name, params, rpc_url)

    with _network():
        with patch(
            "services.contracts.handlers.crowdfunding_contract.read_contract_value",
            new=AsyncMock(side_effect=partial_read),
        ):
            campaigns = await load_active_campaigns()

    assert [campaign["address"] for campaign in campaigns] == [CAMPAIGN_ID]


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("\\xd0\\x9a\\xd1\\x83\\xd1\\x81\\xd0\\xba\\xd0\\xb8", "Куски"),
        ("Plain name", "Plain name"),
    ],
)
def test_decode_scval_json_unescapes_contract_strings(raw, expected):
    assert decode_scval_json({"string": raw}) == expected
