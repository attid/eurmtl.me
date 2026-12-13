"""Живые e2e-тесты лабы против публичного Horizon.

ВРЕМЕННО: отдельный набор с гейтом `RUN_LIVE_TESTS=1` + `just test-live`.
Целевое состояние (владелец): никакого отдельного `live`-набора и гейта —
всё идёт одним `just test`, моки вырезаны. При слиянии: убрать `pytestmark`
с `skipif`, маркер `live` в `pytest.ini` и рецепт `test-live` в `justfile`.

Только чтение: path discovery и `load_account` — GET-запросы. Транзакции
никогда не отправляются (`submit`), поэтому тесты безопасны на mainnet.
"""

import json
import os

import pytest
from stellar_sdk import Asset, Network, PathPaymentStrictReceive, TransactionEnvelope

from services.stellar_client import main_fund_address, get_pool_data, pool_data_usable

pytestmark = [
    # ВРЕМЕННО до слияния в общий `just test`: см. docstring модуля.
    pytest.mark.live,
    pytest.mark.skipif(
        not os.getenv("RUN_LIVE_TESTS"),
        reason="живой Horizon: запускать с RUN_LIVE_TESTS=1",
    ),
]

# Публичный аккаунт фонда (единственный источник правды — stellar_client).
FUND_ACCOUNT = main_fund_address
# EURMTL выпускается фондом; код длиннее 4 символов -> credit_alphanum12.
EURMTL = f"EURMTL-{FUND_ACCOUNT}"
RECEIVE_AMOUNT = "10"


@pytest.mark.asyncio
async def test_live_path_receive_returns_paths_with_send_max(client):
    """strict_receive_paths через реальный Horizon: путь + сумма отправки.

    Регресс на P1 из ревью: одиночный Asset вместо списка давал TypeError и
    пустой ответ, который моки не ловили.
    """
    response = await client.get(
        f"/lab/path_receive/XLM/{EURMTL}/{RECEIVE_AMOUNT}",
    )

    assert response.status_code == 200
    result = await response.get_json()
    assert result, "Horizon должен вернуть хотя бы один путь XLM -> EURMTL"

    label, payload = next(iter(result.items()))
    assert label.startswith("send ")
    assert "XLM" in label
    parsed = json.loads(payload)
    assert float(parsed["send_max"]) > 0
    assert isinstance(parsed["path"], list)


@pytest.mark.asyncio
async def test_live_path_receive_and_path_use_different_amount_semantics(client):
    """strict send считает сумму отправки, strict receive — сумму получения."""
    receive = await client.get(f"/lab/path_receive/XLM/{EURMTL}/{RECEIVE_AMOUNT}")
    send = await client.get(f"/lab/path/XLM/{EURMTL}/{RECEIVE_AMOUNT}")

    receive_result = await receive.get_json()
    send_result = await send.get_json()

    assert receive_result and send_result
    # receive: "send <сумма отправки> XLM ...", send: "<сумма получения> EURMTL"
    assert next(iter(receive_result)).startswith("send ")
    assert next(iter(send_result)).endswith("EURMTL")
    assert set(receive_result) != set(send_result)


@pytest.mark.asyncio
async def test_live_path_returns_destination_amounts(client):
    """/lab/path (strict send): живой Horizon отдает пути и сумму к получению."""
    response = await client.get(f"/lab/path/XLM/{EURMTL}/{RECEIVE_AMOUNT}")

    assert response.status_code == 200
    result = await response.get_json()
    assert result, "Horizon должен вернуть хотя бы один путь XLM -> EURMTL"

    for label, path_json in result.items():
        assert label.endswith("EURMTL")
        assert float(label.split(" ")[0]) > 0
        assert isinstance(json.loads(path_json), list)


@pytest.mark.asyncio
async def test_live_build_swap_strict_receive_with_custom_source_account(client):
    """sourceAccount операции — и источник, и получатель (D2: шлём себе)."""
    operation = {
        "type": "swap_strict_receive",
        "selling": "XLM",
        "buying": EURMTL,
        "amount": "1",
        "destination": "3",
        "path": "[]",
        "sourceAccount": FUND_ACCOUNT,
    }

    built = await client.post(
        "/lab/build_xdr",
        json={"publicKey": FUND_ACCOUNT, "operations": [operation]},
    )
    assert built.status_code == 200, await built.get_json()

    built_operation = TransactionEnvelope.from_xdr(
        (await built.get_json())["xdr"], Network.PUBLIC_NETWORK_PASSPHRASE
    ).transaction.operations[0]

    assert isinstance(built_operation, PathPaymentStrictReceive)
    assert built_operation.source.account_id == FUND_ACCOUNT
    assert built_operation.destination.account_id == FUND_ACCOUNT


@pytest.mark.asyncio
async def test_live_build_xdr_unknown_pool_returns_400(client):
    """Пула нет в Horizon → 400 с именем пула, а не 500 (EURMTL_ME-24).

    get_pool_data при сбое отдаёт заглушку с total_shares=0, билдер делил на
    неё. Минимумы нулевые — данные пула действительно запрашиваются.
    """
    unknown_pool = "0" * 64

    response = await client.post(
        "/lab/build_xdr",
        json={
            "publicKey": FUND_ACCOUNT,
            "operations": [
                {
                    "type": "liquidity_pool_withdraw",
                    "liquidity_pool_id": unknown_pool,
                    "amount": "1",
                    "min_amount_a": "0",
                    "min_amount_b": "0",
                }
            ],
        },
    )

    assert response.status_code == 400
    error = (await response.get_json())["error"]
    assert unknown_pool in error and "not found or unavailable" in error


# Реальные пулы mainnet: XLM/USDM (XLM — первый актив) и USDM/XRP (оба
# кредитные). id пула — хеш пары активов, поэтому совпадение
# LiquidityPoolAsset.liquidity_pool_id с id пула доказывает правильную сборку
# обоих активов. До фикса get_pool_data падал на "native" (Asset("native",
# None)) и для всех пулов с XLM отдавал заглушку с total_shares=0.
XLM_USDM_POOL = "49a48dd6aa8b247a553a07acd2957efa85fc0233a40af5bb75cf5d27624d42d9"
USDM_XRP_POOL = "a71b735d4243dacf8749061a035c6f3d8db7eaa83f513f4c54acc24d0ae0496b"
USDM_ISSUER = "GDHDC4GBNPMENZAOBB4NCQ25TGZPDRK6ZGWUGSI22TVFATOLRPSUUSDM"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "pool_id, first_asset",
    [
        (XLM_USDM_POOL, Asset.native()),
        (USDM_XRP_POOL, Asset("USDM", USDM_ISSUER)),
    ],
)
async def test_live_get_pool_data_builds_pool_asset_matching_pool_id(
    pool_id, first_asset
):
    pool_data = await get_pool_data(pool_id)

    assert pool_data_usable(pool_data), pool_data
    assert pool_data["LiquidityPoolAsset"].asset_a == first_asset
    assert pool_data["LiquidityPoolAsset"].liquidity_pool_id == pool_id
    assert pool_data["total_shares"] > 0
    assert len(pool_data["reserves"]) == 2


@pytest.mark.asyncio
async def test_live_build_xdr_withdraw_from_xlm_pool_uses_real_reserves(client):
    """Withdraw из пула с XLM с нулевыми минимумами: минимумы считаются из
    реальных резервов пула (до фикса — деление на ноль, EURMTL_ME-24)."""
    response = await client.post(
        "/lab/build_xdr",
        json={
            "publicKey": FUND_ACCOUNT,
            "operations": [
                {
                    "type": "liquidity_pool_withdraw",
                    "liquidity_pool_id": XLM_USDM_POOL,
                    "amount": "100",
                    "min_amount_a": "0",
                    "min_amount_b": "0",
                }
            ],
        },
    )

    assert response.status_code == 200, await response.get_json()
    operation = TransactionEnvelope.from_xdr(
        (await response.get_json())["xdr"], Network.PUBLIC_NETWORK_PASSPHRASE
    ).transaction.operations[0]

    # 100 шаров из ~48 045 при резервах ~151 349 XLM / ~19 506 USDM, с запасом 5%.
    assert float(operation.min_amount_a) > 250
    assert float(operation.min_amount_b) > 30


@pytest.mark.asyncio
async def test_live_build_swap_strict_receive_xdr_round_trip(client):
    """Сборка XDR на живом аккаунте -> декод -> повторная сборка."""
    operation = {
        "type": "swap_strict_receive",
        "selling": "XLM",
        "buying": EURMTL,
        "amount": RECEIVE_AMOUNT,
        "destination": "20",
        "path": "[]",
    }

    built = await client.post(
        "/lab/build_xdr",
        json={"publicKey": FUND_ACCOUNT, "operations": [operation]},
    )
    assert built.status_code == 200, await built.get_json()
    xdr = (await built.get_json())["xdr"]

    decoded_operation = TransactionEnvelope.from_xdr(
        xdr, Network.PUBLIC_NETWORK_PASSPHRASE
    ).transaction.operations[0]
    assert isinstance(decoded_operation, PathPaymentStrictReceive)
    assert decoded_operation.destination.account_id == FUND_ACCOUNT
    assert decoded_operation.dest_amount == RECEIVE_AMOUNT
    assert decoded_operation.send_max == "20"
    assert decoded_operation.dest_asset.code == "EURMTL"

    decoded = await client.post("/lab/xdr_to_json", json={"xdr": xdr})
    assert decoded.status_code == 200
    decoded_json = await decoded.get_json()
    lab_operation = decoded_json["operations"][0]
    assert lab_operation["name"] == "swap_strict_receive"
    attrs = lab_operation["attributes"]

    rebuilt = await client.post(
        "/lab/build_xdr",
        json={
            "publicKey": FUND_ACCOUNT,
            "operations": [
                {
                    "type": "swap_strict_receive",
                    "selling": "XLM"
                    if attrs["selling"]["type"] == "native"
                    else f"{attrs['selling']['code']}-{attrs['selling']['issuer']}",
                    "buying": f"{attrs['buying']['code']}-{attrs['buying']['issuer']}",
                    "amount": attrs["amount"],
                    "destination": attrs["destination"],
                    "path": attrs["path"],
                }
            ],
        },
    )
    assert rebuilt.status_code == 200, await rebuilt.get_json()

    rebuilt_operation = TransactionEnvelope.from_xdr(
        (await rebuilt.get_json())["xdr"], Network.PUBLIC_NETWORK_PASSPHRASE
    ).transaction.operations[0]
    assert isinstance(rebuilt_operation, PathPaymentStrictReceive)
    assert rebuilt_operation.dest_amount == decoded_operation.dest_amount
    assert rebuilt_operation.send_max == decoded_operation.send_max
    assert rebuilt_operation.dest_asset == decoded_operation.dest_asset


@pytest.mark.asyncio
async def test_live_decoded_text_shows_receive_and_send_sides(client):
    """Текстовый декод: получаем buying, шлём максимум selling."""
    built = await client.post(
        "/lab/build_xdr",
        json={
            "publicKey": FUND_ACCOUNT,
            "operations": [
                {
                    "type": "swap_strict_receive",
                    "selling": "XLM",
                    "buying": EURMTL,
                    "amount": RECEIVE_AMOUNT,
                    "destination": "20",
                    "path": "[]",
                }
            ],
        },
    )
    xdr = (await built.get_json())["xdr"]

    decoded = await client.post("/remote/decode", json={"xdr": xdr})
    assert decoded.status_code == 200
    text = (await decoded.get_json())["text"]

    assert "PathPaymentStrictReceive" in text
    assert "получаем" in text
    assert "EURMTL" in text
    assert "шлём" in text
    assert "max 20" in text


@pytest.mark.asyncio
async def test_live_path_receive_bad_asset_returns_empty_dict(client):
    """Мусорный asset не должен давать 500 (как и у /lab/path)."""
    response = await client.get(f"/lab/path_receive/INVALID/{EURMTL}/{RECEIVE_AMOUNT}")

    assert response.status_code == 200
    assert await response.get_json() == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["path", "path_receive"])
async def test_live_lab_trading_routes(client, endpoint):
    response = await client.get(f"/lab/{endpoint}/XLM/{EURMTL}/10?format=routes")
    assert response.status_code == 200
    routes = await response.get_json()
    assert routes
    amounts = [float(route["amount"]) for route in routes]
    assert min(amounts) > 0
    assert amounts == sorted(amounts, reverse=endpoint == "path")
    assert all(isinstance(route["path"], list) for route in routes)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["buy", "sell"])
async def test_live_lab_cancel_offer_preserves_price(client, kind):
    response = await client.post(
        "/lab/build_xdr",
        json={
            "publicKey": FUND_ACCOUNT,
            "operations": [
                {
                    "type": kind,
                    "selling": "XLM",
                    "buying": EURMTL,
                    "amount": "0",
                    "price": "0.00000001",
                    "offer_id": "42",
                }
            ],
        },
    )
    assert response.status_code == 200, await response.get_json()
    operation = TransactionEnvelope.from_xdr(
        (await response.get_json())["xdr"], Network.PUBLIC_NETWORK_PASSPHRASE
    ).transaction.operations[0]
    assert operation.offer_id == 42
    assert operation.amount == "0"
    assert (operation.price.n, operation.price.d) == (1, 100000000)


@pytest.mark.asyncio
async def test_live_lab_payment_and_claimants_round_trip(client):
    operations = [
        {
            "type": "trust_payment",
            "destination": FUND_ACCOUNT,
            "asset": EURMTL,
            "amount": "2",
        },
        {
            "type": "create_claimable_balance",
            "asset": "XLM",
            "amount": "1",
            "claimant_1_destination": FUND_ACCOUNT,
            "claimant_1_predicate_type": "abs_before",
            "claimant_1_predicate_value": "2030-01-01T00:00:00Z",
            "claimant_2_destination": "GAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAWHF",
            "claimant_2_predicate_type": "rel_after",
            "claimant_2_predicate_value": "3600",
        },
        {"type": "claim_claimable_balance", "balanceId": "0" * 9 + "a" * 63},
    ]
    built = await client.post(
        "/lab/build_xdr", json={"publicKey": FUND_ACCOUNT, "operations": operations}
    )
    assert built.status_code == 200, await built.get_json()
    decoded = await client.post("/lab/xdr_to_json", json=await built.get_json())
    result = (await decoded.get_json())["operations"]
    assert [op["name"] for op in result] == [
        "setTrustLineFlags",
        "payment",
        "setTrustLineFlags",
        "createClaimableBalance",
        "claimClaimableBalance",
    ]
    assert result[0]["attributes"]["setFlags"] == 1
    assert result[2]["attributes"]["clearFlags"] == 1
    first, second = result[3]["attributes"]["claimants"]
    assert first["predicate_value"] == 1893456000
    assert second["predicate_type"] == "rel_after"
    assert second["predicate_value"] == 3600
    assert result[4]["attributes"]["balanceId"] == operations[2]["balanceId"]


@pytest.mark.asyncio
async def test_live_lab_settings_preserve_zero_partial_thresholds_and_sequence(client):
    operations = [
        {"type": "set_options", "master": 0, "threshold": 0},
        {"type": "set_options", "threshold": "0/2/3"},
        {"type": "set_options", "threshold": "/0/"},
        {"type": "bump_sequence", "bump_to": "9007199254740993"},
    ]
    built = await client.post(
        "/lab/build_xdr", json={"publicKey": FUND_ACCOUNT, "operations": operations}
    )
    assert built.status_code == 200, await built.get_json()
    decoded = await client.post("/lab/xdr_to_json", json=await built.get_json())
    attrs = [op["attributes"] for op in (await decoded.get_json())["operations"]]
    assert attrs[0]["master"] == 0
    assert [op["threshold"] for op in attrs[:3]] == [0, "0/2/3", "/0/"]
    assert attrs[3]["bumpTo"] == "9007199254740993"


@pytest.mark.asyncio
async def test_live_lab_pool_assets_in_reserve_order(client):
    response = await client.get(f"/lab/pool_assets/{XLM_USDM_POOL}")
    assert response.status_code == 200
    assert (await response.get_json())["assets"] == ["native", f"USDM:{USDM_ISSUER}"]


@pytest.mark.asyncio
async def test_live_lab_import_sponsorship_targets(client):
    balance = "00000000" + "a" * 64
    targets = {
        "account": {"revoke_account_id": USDM_ISSUER},
        "trustline": {
            "revoke_trustline_account": USDM_ISSUER,
            "revoke_trustline_asset": EURMTL,
        },
        "data": {"revoke_data_account": USDM_ISSUER, "revoke_data_name": "test"},
        "offer": {
            "revoke_offer_seller": USDM_ISSUER,
            "revoke_offer_id": "9007199254740993",
        },
        "claimable_balance": {"revoke_claimable_balance_id": balance},
        "liquidity_pool": {"revoke_liquidity_pool_id": XLM_USDM_POOL},
        "signer": {
            "revoke_signer_account": USDM_ISSUER,
            "revoke_signer_key": FUND_ACCOUNT,
        },
    }
    operations = [
        {"type": "begin_sponsoring_future_reserves", "sponsored_id": USDM_ISSUER},
        {"type": "end_sponsoring_future_reserves", "sourceAccount": USDM_ISSUER},
    ]
    for kind, fields in targets.items():
        operations.append({"type": "revoke_sponsorship", "revoke_type": kind, **fields})
    built = await client.post(
        "/lab/build_xdr", json={"publicKey": FUND_ACCOUNT, "operations": operations}
    )
    assert built.status_code == 200, await built.get_json()
    decoded = await client.post("/lab/xdr_to_json", json=await built.get_json())
    attrs = [op["attributes"] for op in (await decoded.get_json())["operations"]]
    assert attrs[0]["sponsoredId"] == USDM_ISSUER
    assert attrs[1]["sourceAccount"] == USDM_ISSUER
    assert [row["revokeType"] for row in attrs[2:]] == list(targets)
    assert attrs[2]["revokeAccountId"] == USDM_ISSUER
    assert attrs[3]["revokeTrustlineAsset"]["issuer"] == FUND_ACCOUNT
    assert attrs[4]["revokeDataName"] == "test"
    assert attrs[5]["revokeOfferId"] == "9007199254740993"
    assert attrs[6]["revokeClaimableBalanceId"] == balance
    assert attrs[7]["revokeLiquidityPoolId"] == XLM_USDM_POOL
    assert attrs[8]["revokeSignerKey"] == FUND_ACCOUNT
