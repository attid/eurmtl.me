from __future__ import annotations

import asyncio
import base64
import copy

import aiohttp
from loguru import logger
from stellar_sdk import (
    Account,
    Address,
    Network,
    SorobanServer,
    TransactionBuilder,
    TransactionEnvelope,
    scval,
    xdr as stellar_xdr,
)
from stellar_sdk.sep import stellar_uri
from stellar_sdk.soroban_data_builder import SorobanDataBuilder

from other.cache_tools import async_cache_with_ttl

PREPARED_TRANSACTION_TIMEOUT_SECONDS = 300
SUBMIT_TRANSACTION_POLL_ATTEMPTS = 10
SUBMIT_TRANSACTION_POLL_INTERVAL_SECONDS = 1


def _normalize_status_name(status) -> str:
    if status is None:
        return ""
    if hasattr(status, "name"):
        return str(status.name)
    status_str = str(status)
    if "." in status_str:
        return status_str.rsplit(".", 1)[-1]
    return status_str


def _decode_send_transaction_error(send_response) -> str:
    error_result_xdr = getattr(send_response, "error_result_xdr", None)
    if not error_result_xdr:
        return "Sending transaction failed"
    try:
        result = stellar_xdr.TransactionResult.from_xdr(error_result_xdr)
        code_value = result.result.code
        code_name = stellar_xdr.TransactionResultCode(code_value).name
        return f"Sending transaction failed: {code_name}"
    except Exception:
        return "Sending transaction failed"


async def _post_json_rpc(url: str, payload: dict) -> dict:
    timeout = aiohttp.ClientTimeout(total=10)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.post(url, json=payload) as response:
            data = await response.json()
            return {"status": response.status, "data": data}


def _rpc_result(response: dict) -> dict:
    """JSON-RPC отвечает кодом 200 и с ошибкой в теле — поднимаем её текстом."""
    if response["status"] != 200:
        raise ValueError(str(response["data"]))
    data = response["data"]
    if isinstance(data, dict) and "error" in data:
        raise ValueError(str(data["error"].get("message", data["error"])))
    return data.get("result", {})


async def read_contract_value(
    contract_id: str,
    function_name: str,
    params: list | None = None,
    rpc_url: str = "https://soroban-rpc.mainnet.stellar.gateway.fm",
) -> dict:
    params = params or []
    transaction = (
        TransactionBuilder(
            source_account=Account(
                "GAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAWHF",
                sequence=0,
            ),
            base_fee=200,
            network_passphrase=Network.PUBLIC_NETWORK_PASSPHRASE,
        )
        .append_invoke_contract_function_op(
            contract_id=contract_id,
            function_name=function_name,
            parameters=params,
        )
        .set_timeout(0)
        .build()
    )
    response = await _post_json_rpc(
        rpc_url,
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "simulateTransaction",
            "params": {
                "xdrFormat": "json",
                "transaction": transaction.to_xdr(),
                "authMode": "",
            },
        },
    )
    if response["status"] != 200:
        raise ValueError(str(response["data"]))

    results = response["data"].get("result", {}).get("results", [])
    if not results:
        raise ValueError("simulateTransaction returned no results")

    first_result = results[0]
    if "returnValueJson" in first_result:
        return first_result["returnValueJson"]
    if "xdr" in first_result:
        return {"xdr": first_result["xdr"]}
    raise ValueError("simulateTransaction returned unsupported result format")


def _normalize_contract_string(value: str) -> str:
    if "\\x" not in value:
        return value
    try:
        return (
            value.encode("latin-1")
            .decode("unicode_escape")
            .encode("latin-1")
            .decode("utf-8")
        )
    except Exception:
        return value


async def read_contract_string(
    rpc_url: str, contract_id: str, function_name: str
) -> str:
    try:
        return_value = await read_contract_value(
            contract_id=contract_id,
            function_name=function_name,
            rpc_url=rpc_url,
        )
        if "string" in return_value:
            return _normalize_contract_string(return_value["string"])

        xdr_value = return_value.get("xdr")
        if xdr_value:
            decoded = base64.b64decode(xdr_value)
            if len(decoded) >= 8:
                string_length = int.from_bytes(decoded[4:8], byteorder="big")
                string_bytes = decoded[8 : 8 + string_length]
                return string_bytes.decode("utf-8")

        raise ValueError("simulateTransaction returned unsupported result format")
    except Exception as exc:
        raise ValueError(str(exc)) from exc


@async_cache_with_ttl(ttl_seconds=30 * 24 * 60 * 60, maxsize=256)
async def read_token_contract_display_name(rpc_url: str, contract_id: str) -> str:
    contract_name = await read_contract_string(
        rpc_url=rpc_url,
        contract_id=contract_id,
        function_name="name",
    )
    if ":" in contract_name:
        return contract_name.split(":", 1)[0]
    return contract_name


async def prepare_contract_transaction_uri(
    rpc_url: str,
    contract_id: str,
    function_name: str,
    source_account_id: str,
    parameters: list,
    callback_url: str,
    message: str,
    origin_domain: str,
    signer_secret: str,
    token_contract_id: str | None = None,
    approve_expiration_ledger_offset: int = 1000,
    network_passphrase: str = Network.PUBLIC_NETWORK_PASSPHRASE,
) -> dict:
    server = SorobanServer(rpc_url)
    source_account = server.load_account(source_account_id)
    builder = TransactionBuilder(
        source_account=source_account,
        base_fee=10_000,
        network_passphrase=network_passphrase,
    )
    if token_contract_id:
        latest_ledger_response = server.get_latest_ledger()
        latest_ledger = int(latest_ledger_response.sequence)
        approve_expiration_ledger = latest_ledger + approve_expiration_ledger_offset
        approve_parameters = [
            scval.to_address(source_account_id),
            scval.to_address(contract_id),
            parameters[1],
            scval.to_uint32(approve_expiration_ledger),
        ]
        builder.append_invoke_contract_function_op(
            contract_id=token_contract_id,
            function_name="approve",
            parameters=approve_parameters,
        )
    builder.append_invoke_contract_function_op(
        contract_id=contract_id,
        function_name=function_name,
        parameters=parameters,
    )
    transaction = builder.set_timeout(PREPARED_TRANSACTION_TIMEOUT_SECONDS).build()
    logger.info(
        "Preparing Soroban contract transaction: contract_id={} token_contract_id={} function={} source={} callback={} tx_xdr={} ",
        contract_id,
        token_contract_id,
        function_name,
        source_account_id,
        callback_url,
        transaction.to_xdr(),
    )
    try:
        try:
            simulate_response = await _post_json_rpc(
                rpc_url,
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "simulateTransaction",
                    "params": {
                        "xdrFormat": "json",
                        "transaction": transaction.to_xdr(),
                        "authMode": "",
                    },
                },
            )
            logger.info(
                "Soroban simulateTransaction response before prepare: contract_id={} token_contract_id={} function={} source={} response={}",
                contract_id,
                token_contract_id,
                function_name,
                source_account_id,
                simulate_response,
            )
        except Exception as simulate_exc:
            logger.exception(
                "Soroban simulateTransaction preflight failed: contract_id={} token_contract_id={} function={} source={} error={}",
                contract_id,
                token_contract_id,
                function_name,
                source_account_id,
                str(simulate_exc),
            )
        prepared_transaction = server.prepare_transaction(transaction)
    except Exception as exc:
        logger.exception(
            "Soroban prepare_transaction failed: contract_id={} token_contract_id={} function={} source={} params_count={} callback={} error={}",
            contract_id,
            token_contract_id,
            function_name,
            source_account_id,
            len(parameters),
            callback_url,
            str(exc),
        )
        raise
    transaction_uri = stellar_uri.TransactionStellarUri(
        transaction_envelope=prepared_transaction,
        callback=callback_url,
        origin_domain=origin_domain,
        message=message,
        network_passphrase=network_passphrase,
    )
    transaction_uri.sign(signer_secret)
    return {
        "uri": transaction_uri.to_uri(),
        "xdr": prepared_transaction.to_xdr(),
    }


async def read_contract_instance_wasm_hash(rpc_url: str, contract_id: str) -> str:
    """Hash wasm, из которого собран контракт: читается из его записи инстанса.

    Нужен для ручного footprint'а (см. prepare_contract_transaction_uri_with_footprint):
    код исполняемого контракта должен быть в read_only, а сам контракт свой
    hash не отдаёт."""
    ledger_key = stellar_xdr.LedgerKey(
        type=stellar_xdr.LedgerEntryType.CONTRACT_DATA,
        contract_data=stellar_xdr.LedgerKeyContractData(
            contract=Address(contract_id).to_xdr_sc_address(),
            key=stellar_xdr.SCVal(
                type=stellar_xdr.SCValType.SCV_LEDGER_KEY_CONTRACT_INSTANCE
            ),
            durability=stellar_xdr.ContractDataDurability.PERSISTENT,
        ),
    )
    response = await _post_json_rpc(
        rpc_url,
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "getLedgerEntries",
            "params": {"keys": [ledger_key.to_xdr()]},
        },
    )
    entries = _rpc_result(response).get("entries", [])
    if not entries:
        raise ValueError("Contract instance entry not found")

    entry = stellar_xdr.LedgerEntryData.from_xdr_bytes(
        base64.b64decode(entries[0]["xdr"])
    )
    try:
        return entry.contract_data.val.instance.executable.wasm_hash.hash.hex()
    except AttributeError as exc:
        raise ValueError("Contract is not a wasm contract") from exc


async def read_network_health(rpc_url: str) -> dict:
    """Окно леджеров узла RPC: oldestLedger, latestLedger, latestLedgerCloseTime."""
    response = await _post_json_rpc(
        rpc_url, {"jsonrpc": "2.0", "id": 1, "method": "getHealth"}
    )
    return _rpc_result(response)


async def read_contract_events(
    rpc_url: str,
    contract_id: str,
    topic_symbol: str,
    start_ledger: int,
    end_ledger: int | None = None,
    cursor: str | None = None,
) -> dict:
    """Страница событий контракта с темой `topic_symbol` (getEvents).

    Тема — symbol в snake_case, как её называет контракт (`invested`).
    `start_ledger` включительно, `end_ledger` нет; при `cursor` границы не нужны."""
    pagination = {"limit": 1000}
    params = {
        "filters": [
            {
                "type": "contract",
                "contractIds": [contract_id],
                "topics": [[scval.to_symbol(topic_symbol).to_xdr()]],
            }
        ],
        "pagination": pagination,
    }
    if cursor:
        pagination["cursor"] = cursor
    else:
        params["startLedger"] = start_ledger
    if end_ledger is not None and not cursor:
        params["endLedger"] = end_ledger
    response = await _post_json_rpc(
        rpc_url, {"jsonrpc": "2.0", "id": 1, "method": "getEvents", "params": params}
    )
    return _rpc_result(response)


async def prepare_contract_transaction_uri_with_footprint(
    rpc_url: str,
    contract_id: str,
    function_name: str,
    source_account_id: str,
    parameters: list,
    footprint_read_only: list,
    footprint_read_write: list,
    resources: dict,
    callback_url: str,
    message: str,
    origin_domain: str,
    signer_secret: str,
    network_passphrase: str = Network.PUBLIC_NETWORK_PASSPHRASE,
) -> dict:
    """Транзакция без simulateTransaction: footprint и ресурсы заданы вручную.

    Нужен там, где контракт разворачивает контракт: 22.12.2026 публичный RPC
    testnet падал на симуляции такого вызова, а сеть саму транзакцию принимает.
    Маршруты сайта через симуляцию; функция осталась как запасной путь на случай,
    если RPC снова перестанет симулировать. `resources` — instructions,
    disk_read_bytes, write_bytes, resource_fee."""
    server = SorobanServer(rpc_url)
    source_account = server.load_account(source_account_id)
    envelope = (
        TransactionBuilder(
            source_account=source_account,
            base_fee=10_000,
            network_passphrase=network_passphrase,
        )
        .append_invoke_contract_function_op(
            contract_id=contract_id,
            function_name=function_name,
            parameters=parameters,
        )
        .set_timeout(PREPARED_TRANSACTION_TIMEOUT_SECONDS)
        .build()
    )
    transaction = envelope.transaction
    invoke_args = transaction.operations[0].host_function.invoke_contract
    transaction.operations[0].auth = [
        stellar_xdr.SorobanAuthorizationEntry(
            credentials=stellar_xdr.SorobanCredentials(
                type=stellar_xdr.SorobanCredentialsType.SOROBAN_CREDENTIALS_SOURCE_ACCOUNT
            ),
            root_invocation=stellar_xdr.SorobanAuthorizedInvocation(
                function=stellar_xdr.SorobanAuthorizedFunction(
                    type=stellar_xdr.SorobanAuthorizedFunctionType.SOROBAN_AUTHORIZED_FUNCTION_TYPE_CONTRACT_FN,
                    contract_fn=copy.deepcopy(invoke_args),
                ),
                sub_invocations=[],
            ),
        )
    ]
    transaction.soroban_data = (
        SorobanDataBuilder()
        .set_resource_fee(resources["resource_fee"])
        .set_read_only(footprint_read_only)
        .set_read_write(footprint_read_write)
        .set_resources(
            resources["instructions"],
            resources["disk_read_bytes"],
            resources["write_bytes"],
        )
        .build()
    )
    transaction.fee += resources["resource_fee"]
    logger.info(
        "Preparing Soroban transaction with manual footprint: contract_id={} function={} source={} callback={} tx_xdr={} ",
        contract_id,
        function_name,
        source_account_id,
        callback_url,
        envelope.to_xdr(),
    )
    transaction_uri = stellar_uri.TransactionStellarUri(
        transaction_envelope=envelope,
        callback=callback_url,
        origin_domain=origin_domain,
        message=message,
        network_passphrase=network_passphrase,
    )
    transaction_uri.sign(signer_secret)
    return {
        "uri": transaction_uri.to_uri(),
        "xdr": envelope.to_xdr(),
    }


async def submit_signed_transaction(
    rpc_url: str,
    signed_xdr: str,
    poll_attempts: int = SUBMIT_TRANSACTION_POLL_ATTEMPTS,
    poll_interval_seconds: float = SUBMIT_TRANSACTION_POLL_INTERVAL_SECONDS,
    network_passphrase: str = Network.PUBLIC_NETWORK_PASSPHRASE,
) -> dict:
    """Параметры опроса — чтобы тест не ждал продовые 10 × 1 с реального sleep."""
    try:
        server = SorobanServer(rpc_url)
        transaction = TransactionEnvelope.from_xdr(
            signed_xdr,
            network_passphrase,
        )
        send_response = server.send_transaction(transaction)
        tx_hash = getattr(send_response, "hash", "") or ""
        send_status = _normalize_status_name(getattr(send_response, "status", None))
        send_error = _decode_send_transaction_error(send_response)
        logger.info(
            "submit_signed_transaction send_response: status={} tx_hash={} error={} error_result_xdr={}",
            send_status,
            tx_hash,
            send_error,
            getattr(send_response, "error_result_xdr", None),
        )
        should_poll = send_status == "PENDING" or (
            bool(tx_hash) and send_error == "Sending transaction failed"
        )
        if not should_poll:
            logger.info(
                "submit_signed_transaction final: ok={} tx_hash={} reason=no_poll error={}",
                False,
                tx_hash,
                send_error,
            )
            return {
                "ok": False,
                "tx_hash": tx_hash,
                "error": send_error,
            }

        for attempt in range(poll_attempts):
            get_response = server.get_transaction(tx_hash)
            status = _normalize_status_name(getattr(get_response, "status", None))
            logger.info(
                "submit_signed_transaction poll_response: attempt={} tx_hash={} status={}",
                attempt + 1,
                tx_hash,
                status,
            )
            if status == "SUCCESS":
                logger.info(
                    "submit_signed_transaction final: ok={} tx_hash={} reason=polled_success error=",
                    True,
                    tx_hash,
                )
                return {"ok": True, "tx_hash": tx_hash, "error": ""}
            if status in {"FAILED", "ERROR"}:
                logger.info(
                    "submit_signed_transaction final: ok={} tx_hash={} reason=polled_failure error={}",
                    False,
                    tx_hash,
                    "Transaction failed",
                )
                return {"ok": False, "tx_hash": tx_hash, "error": "Transaction failed"}
            if attempt < poll_attempts - 1:
                await asyncio.sleep(poll_interval_seconds)

        logger.info(
            "submit_signed_transaction final: ok={} tx_hash={} reason=poll_timeout_assume_sent error=",
            True,
            tx_hash,
        )
        return {
            "ok": True,
            "tx_hash": tx_hash,
            "error": "",
        }
    except Exception as exc:
        logger.exception(
            "submit_signed_transaction exception: tx_hash={} error={}",
            locals().get("tx_hash", ""),
            str(exc),
        )
        return {"ok": False, "tx_hash": "", "error": str(exc)}
