from __future__ import annotations

import asyncio
import hashlib
import secrets
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from loguru import logger
from stellar_sdk import Address, StrKey, scval, xdr

from other.config_reader import config
from other.stellar_soroban import (
    _normalize_contract_string,
    prepare_contract_transaction_uri,
    read_contract_value,
)

CROWDFUNDING_SECTION_ID = "crowdfunding"
CROWDFUNDING_TOKEN_LABEL = "EURMTL"
TOKEN_DECIMALS = 7
# Ресурсы для запасного пути — ручного footprint'а без симуляции
# (scripts/manual-tx/send-with-footprint.sh в проекте контракта). Сайт
# создаёт кампании через симуляцию; эти константы — если передумаем.
CREATE_CAMPAIGN_INSTRUCTIONS = 20_000_000
CREATE_CAMPAIGN_DISK_READ_BYTES = 100_000
CREATE_CAMPAIGN_WRITE_BYTES = 20_000
CREATE_CAMPAIGN_RESOURCE_FEE = 1_000_000
CROWDFUNDING_USER_ACTIONS = {"invest", "finalize", "refund", "refund_chunk"}
STATUS_LABELS = {
    "active": "Active",
    "paid": "Paid",
    "refunding": "Refunding",
    "closed": "Closed",
}


def get_crowdfunding_network() -> dict:
    """Фабрика и сеть, на которой она развёрнута: testnet до деплоя, затем mainnet."""
    if not config.crowdfunding_factory_id:
        raise ValueError("Crowdfunding factory is not configured")
    is_public = config.crowdfunding_network_passphrase.startswith("Public ")
    return {
        "factory_id": config.crowdfunding_factory_id,
        "rpc_url": config.crowdfunding_rpc_url,
        "network_passphrase": config.crowdfunding_network_passphrase,
        "label": "Public network" if is_public else "Test network",
        "explorer": "public" if is_public else "testnet",
    }


def decode_scval_json(value: Any) -> Any:
    if not isinstance(value, dict):
        return value
    if "map" in value:
        return {
            str(decode_scval_json(item["key"])): decode_scval_json(item["val"])
            for item in value["map"]
        }
    if "vec" in value:
        return [decode_scval_json(item) for item in value["vec"]]
    for key in ("u32", "u64", "i32", "i64", "u128", "i128"):
        if key in value:
            return int(value[key])
    for key in ("address", "string", "symbol", "bytes"):
        if key in value:
            # Строки контракт отдаёт с экранированными UTF-8-байтами: "\xd0\x9a…" — это «К».
            return (
                _normalize_contract_string(value[key])
                if key == "string"
                else value[key]
            )
    if "bool" in value:
        return bool(value["bool"])
    return value


def format_token_amount(raw_amount: int) -> str:
    amount = Decimal(raw_amount) / (Decimal(10) ** TOKEN_DECIMALS)
    normalized = format(amount.normalize(), "f")
    return normalized.rstrip("0").rstrip(".") if "." in normalized else normalized


def parse_token_amount(value: str) -> int:
    try:
        amount = Decimal(value.replace(",", "."))
    except Exception as exc:
        raise ValueError("Amount must be a decimal number") from exc
    if not amount.is_finite() or amount <= 0:
        raise ValueError("Amount must be greater than zero")
    raw_amount = amount * (Decimal(10) ** TOKEN_DECIMALS)
    if raw_amount != raw_amount.to_integral_value():
        raise ValueError("Amount has more than 7 decimal places")
    if raw_amount > (2**127 - 1):
        raise ValueError("Amount exceeds the contract i128 limit")
    return int(raw_amount)


def format_utc_timestamp(timestamp: int) -> str:
    return datetime.fromtimestamp(timestamp, tz=UTC).strftime("%Y-%m-%d %H:%M UTC")


def normalize_status(status: Any) -> str:
    # Вариант enum без полей RPC отдаёт как vec из одного symbol: ["active"].
    if isinstance(status, list):
        status = status[0] if status else ""
    return str(status).strip().lower()


def is_valid_stellar_address(value: str) -> bool:
    return StrKey.is_valid_ed25519_public_key(value) or StrKey.is_valid_contract(value)


def _parse_checkbox(value: Any) -> bool:
    return str(value or "").strip().lower() in {"on", "true", "1", "yes"}


def _parse_utc_form_time(value: str, field_name: str) -> int:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{field_name} must be a valid date and time") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return int(parsed.timestamp())


def _parse_non_negative_int(value: str, field_name: str) -> int:
    try:
        parsed = int(str(value).strip())
    except ValueError as exc:
        raise ValueError(f"{field_name} must be a non-negative integer") from exc
    if parsed < 0:
        raise ValueError(f"{field_name} must be a non-negative integer")
    return parsed


def derive_campaign_address(
    factory_id: str, salt: bytes, network_passphrase: str
) -> str:
    """Адрес, который получит кампания: фабрика разворачивает её с этим salt."""
    if not StrKey.is_valid_contract(factory_id):
        raise ValueError("A valid factory contract address is required")
    if len(salt) != 32:
        raise ValueError("Deployment salt must contain exactly 32 bytes")
    network_id = hashlib.sha256(network_passphrase.encode()).digest()
    preimage = xdr.HashIDPreimage(
        type=xdr.EnvelopeType.ENVELOPE_TYPE_CONTRACT_ID,
        contract_id=xdr.HashIDPreimageContractID(
            network_id=xdr.Hash(network_id),
            contract_id_preimage=xdr.ContractIDPreimage(
                type=xdr.ContractIDPreimageType.CONTRACT_ID_PREIMAGE_FROM_ADDRESS,
                from_address=xdr.ContractIDPreimageFromAddress(
                    address=Address(factory_id).to_xdr_sc_address(),
                    salt=xdr.Uint256(salt),
                ),
            ),
        ),
    )
    return StrKey.encode_contract(hashlib.sha256(preimage.to_xdr_bytes()).digest())


def validate_create_form(
    form_data: dict, limits: dict, now_timestamp: int | None = None
) -> dict:
    """Проверки контракта — заранее, чтобы человек увидел понятную ошибку, а не
    отказ симуляции. `limits` — ответ фабрики `limits()`."""
    creator = str(form_data.get("creator", "")).strip()
    if not StrKey.is_valid_ed25519_public_key(creator):
        raise ValueError("A valid creator Stellar address is required")
    name = str(form_data.get("name", "")).strip()
    name_len = len(name.encode("utf-8"))
    if not name_len:
        raise ValueError("Campaign name is required")
    if name_len > int(limits["max_name_len"]):
        raise ValueError(
            f"Campaign name must not exceed {limits['max_name_len']} bytes"
        )
    description = str(form_data.get("description", "")).strip()
    description_len = len(description.encode("utf-8"))
    if description_len > int(limits["max_description_len"]):
        raise ValueError(
            f"Description must not exceed {limits['max_description_len']} bytes"
        )
    beneficiary = str(form_data.get("beneficiary", "")).strip()
    if not is_valid_stellar_address(beneficiary):
        raise ValueError("A valid beneficiary Stellar address is required")
    target = parse_token_amount(str(form_data.get("target", "")).strip())
    deadline = _parse_utc_form_time(str(form_data.get("deadline", "")), "Deadline")
    now = (
        now_timestamp
        if now_timestamp is not None
        else int(datetime.now(tz=UTC).timestamp())
    )
    if deadline < now + int(limits["min_duration"]):
        raise ValueError(
            f"Deadline must be at least {limits['min_duration']} seconds ahead"
        )
    if deadline > now + int(limits["max_duration"]):
        raise ValueError(
            f"Deadline must be within {limits['max_duration']} seconds from now"
        )
    return {
        "creator": creator,
        "name": name,
        "description": description,
        "beneficiary": beneficiary,
        "target": target,
        "deadline": deadline,
        "allow_oversubscription": _parse_checkbox(
            form_data.get("allow_oversubscription")
        ),
        "force_payout": _parse_checkbox(form_data.get("force_payout")),
    }


def build_create_campaign_parameters(normalized: dict, salt: bytes) -> list:
    return [
        scval.to_address(normalized["creator"]),
        scval.to_bytes(salt),
        scval.to_address(normalized["beneficiary"]),
        scval.to_int128(normalized["target"]),
        scval.to_uint64(normalized["deadline"]),
        scval.to_bool(normalized["allow_oversubscription"]),
        scval.to_bool(normalized["force_payout"]),
        scval.to_string(normalized["name"]),
        scval.to_string(normalized["description"]),
    ]


def _contract_code_key(wasm_hash_hex: str) -> xdr.LedgerKey:
    return xdr.LedgerKey(
        type=xdr.LedgerEntryType.CONTRACT_CODE,
        contract_code=xdr.LedgerKeyContractCode(
            hash=xdr.Hash(bytes.fromhex(wasm_hash_hex))
        ),
    )


def _contract_data_key(contract_id: str, key: xdr.SCVal) -> xdr.LedgerKey:
    return xdr.LedgerKey(
        type=xdr.LedgerEntryType.CONTRACT_DATA,
        contract_data=xdr.LedgerKeyContractData(
            contract=Address(contract_id).to_xdr_sc_address(),
            key=key,
            durability=xdr.ContractDataDurability.PERSISTENT,
        ),
    )


def _instance_key(contract_id: str) -> xdr.LedgerKey:
    return _contract_data_key(
        contract_id,
        xdr.SCVal(type=xdr.SCValType.SCV_LEDGER_KEY_CONTRACT_INSTANCE),
    )


def build_create_campaign_footprint(
    *,
    factory_id: str,
    factory_wasm_hash: str,
    campaign_wasm_hash: str,
    campaign_address: str,
    campaign_count: int,
    active_count: int,
) -> dict:
    """Что read/write сделает create_campaign: код фабрики и кампании, инстанс
    фабрики, четыре её новые записи и инстанс новой кампании.

    Запасной путь на случай, если RPC снова перестанет симулировать вызов,
    где контракт разворачивает контракт (решение владельца 22.12.2026 — сайт
    работает через симуляцию). При изменении хранилища фабрики дополнить."""
    return {
        "read_only": [
            _contract_code_key(factory_wasm_hash),
            _contract_code_key(campaign_wasm_hash),
        ],
        "read_write": [
            _instance_key(factory_id),
            _contract_data_key(
                factory_id,
                scval.to_vec(
                    [scval.to_symbol("CampaignAt"), scval.to_uint32(campaign_count)]
                ),
            ),
            _contract_data_key(
                factory_id,
                scval.to_vec(
                    [
                        scval.to_symbol("CampaignInfo"),
                        scval.to_address(campaign_address),
                    ]
                ),
            ),
            _contract_data_key(
                factory_id,
                scval.to_vec(
                    [scval.to_symbol("ActiveAt"), scval.to_uint32(active_count)]
                ),
            ),
            _contract_data_key(
                factory_id,
                scval.to_vec(
                    [
                        scval.to_symbol("ActiveIndex"),
                        scval.to_address(campaign_address),
                    ]
                ),
            ),
            _instance_key(campaign_address),
        ],
    }


async def _read(
    contract_id: str,
    function_name: str,
    params: list | None = None,
    network: dict | None = None,
) -> Any:
    network = network or get_crowdfunding_network()
    value = await read_contract_value(
        contract_id=contract_id,
        function_name=function_name,
        params=params,
        rpc_url=network["rpc_url"],
    )
    return decode_scval_json(value)


def _decorate_summary(summary: dict, now_timestamp: int | None = None) -> dict:
    result = dict(summary)
    status = normalize_status(result.get("status", ""))
    target = result.get("target", 0)
    total = result.get("total", 0)
    now = now_timestamp or int(datetime.now(tz=UTC).timestamp())
    result["status"] = status
    result.setdefault("name", "")
    result.setdefault("description", "")
    result["target_display"] = format_token_amount(target)
    result["total_display"] = format_token_amount(total)
    result["deadline_display"] = format_utc_timestamp(result["deadline"])
    result["progress_percent"] = (
        round(min(float(total) / float(target), 1.0) * 100, 2) if target else 0.0
    )
    result["remaining"] = max(target - total, 0)
    result["remaining_display"] = format_token_amount(result["remaining"])
    result["is_full"] = (not result["allow_oversubscription"]) and total >= target
    result["target_reached"] = total >= target
    is_open = now < result["deadline"]
    # Без капа цель — минимум для выплаты, а не потолок: после её достижения
    # полоса идёт до следующего рубежа с шагом в цель (10 → 20 → 30), чтобы
    # сбор не выглядел оконченным. После дедлайна приём закрыт — лестница выключена.
    ladder = (
        status == "active"
        and result["allow_oversubscription"]
        and target > 0
        and total >= target
        and is_open
    )
    milestone = target * (total // target + 1) if ladder else 0
    result["ladder"] = ladder
    result["milestone"] = milestone
    result["milestone_display"] = format_token_amount(milestone) if ladder else ""
    result["milestone_percent"] = (
        round(float(total) / float(milestone) * 100, 2) if ladder else 0.0
    )
    result["minimum_percent"] = (
        round(float(target) / float(milestone) * 100, 2) if ladder else 0.0
    )
    result["status_label"] = (
        "Funding open"
        if status == "active" and not result["is_full"] and is_open
        else STATUS_LABELS.get(status, status)
    )
    return result


async def _read_optional(contract_id: str, function_name: str, default, network: dict):
    """Чтение ручки, которой у старой версии контракта может не быть: тогда default."""
    try:
        return await _read(contract_id, function_name, network=network)
    except Exception as exc:
        logger.warning(
            "Could not read crowdfunding contract value: contract={} function={} error={}",
            contract_id,
            function_name,
            str(exc),
        )
        return default


async def _load_campaign_summary(
    address: str, network: dict, now_timestamp: int | None = None
) -> dict | None:
    """Сводку читаем у самой кампании: старые кампании возвращают её без имени,
    а фабрика на этом падает. Недоступную кампанию пропускаем, чтобы список не
    разваливался из-за одной."""
    try:
        summary = await _read(address, "summary", network=network)
    except Exception as exc:
        logger.warning(
            "Could not read crowdfunding campaign summary: campaign={} error={}",
            address,
            str(exc),
        )
        return None
    return _decorate_summary({**summary, "address": address}, now_timestamp)


async def load_active_campaigns(now_timestamp: int | None = None) -> list[dict]:
    """Карточки активных кампаний из активного списка фабрики."""
    network = get_crowdfunding_network()
    factory_id = network["factory_id"]
    active_count, page_limit = await asyncio.gather(
        _read(factory_id, "active_count", network=network),
        _read(factory_id, "max_page", network=network),
    )
    summaries: list[dict | None] = []
    for offset in range(0, active_count, page_limit):
        addresses = await _read(
            factory_id,
            "active_campaigns",
            [scval.to_uint32(offset), scval.to_uint32(page_limit)],
            network=network,
        )
        summaries.extend(
            await asyncio.gather(
                *(
                    _load_campaign_summary(address, network, now_timestamp)
                    for address in addresses
                )
            )
        )
    return [summary for summary in summaries if summary is not None]


async def load_campaign_detail(
    campaign_address: str,
    investor_address: str = "",
    now_timestamp: int | None = None,
) -> dict:
    if not StrKey.is_valid_contract(campaign_address):
        raise ValueError("Invalid campaign contract address")
    if investor_address and not StrKey.is_valid_ed25519_public_key(investor_address):
        raise ValueError("Invalid investor account address")

    network = get_crowdfunding_network()
    factory_id = network["factory_id"]
    is_known = await _read(
        factory_id, "is_campaign", [scval.to_address(campaign_address)], network
    )
    if not is_known:
        raise LookupError("Campaign is not registered by this factory")

    (
        campaign_factory,
        summary,
        campaign_info,
        max_refund_batch,
        description,
        refund_chunk_count,
    ) = await asyncio.gather(
        _read(campaign_address, "factory", network=network),
        _read(campaign_address, "summary", network=network),
        _read(
            factory_id,
            "campaign_info",
            [scval.to_address(campaign_address)],
            network=network,
        ),
        _read_optional(campaign_address, "max_refund_batch", 0, network),
        _read_optional(campaign_address, "description", "", network),
        _read_optional(campaign_address, "investor_chunk_count", 0, network),
    )
    if campaign_factory != factory_id:
        raise LookupError("Campaign is bound to another factory")

    deposit = 0
    if investor_address:
        deposit = await _read(
            campaign_address,
            "deposit_of",
            [scval.to_address(investor_address)],
            network=network,
        )

    now = now_timestamp or int(datetime.now(tz=UTC).timestamp())
    decorated = _decorate_summary(summary, now)
    decorated["description"] = description
    decorated["created_at_display"] = format_utc_timestamp(campaign_info["created_at"])
    status = decorated["status"]
    is_full = not decorated["allow_oversubscription"] and (
        decorated["total"] >= decorated["target"]
    )

    return {
        "address": campaign_address,
        "factory_address": factory_id,
        "summary": decorated,
        "index": campaign_info["index"],
        "deposit": deposit,
        "deposit_display": format_token_amount(deposit),
        "max_refund_batch": max_refund_batch,
        "refund_chunk_count": refund_chunk_count,
        "can_invest": status == "active"
        and now < decorated["deadline"]
        and not is_full,
        "can_finalize": status == "active"
        and (now >= decorated["deadline"] or is_full),
        "can_refund": status == "refunding",
    }


def validate_action_form(action: str, form_data: dict) -> dict:
    if action not in CROWDFUNDING_USER_ACTIONS:
        raise ValueError("Unsupported campaign action")
    user = str(form_data.get("user", "")).strip()
    if not StrKey.is_valid_ed25519_public_key(user):
        raise ValueError("A valid Stellar account address is required")

    normalized = {"user": user}
    if action == "invest":
        normalized["amount_raw"] = parse_token_amount(
            str(form_data.get("amount", "")).strip()
        )
    if action == "refund_chunk":
        normalized["chunk"] = _parse_non_negative_int(
            str(form_data.get("chunk", "0")), "Refund chunk"
        )
    return normalized


async def load_creation_terms() -> dict:
    """Плата за создание и ограничения фабрики — для формы."""
    network = get_crowdfunding_network()
    factory_id = network["factory_id"]
    fee, limits = await asyncio.gather(
        _read(factory_id, "creation_fee", network=network),
        _read(factory_id, "limits", network=network),
    )
    return {
        "fee_raw": fee,
        "fee_display": format_token_amount(fee),
        "token_label": CROWDFUNDING_TOKEN_LABEL,
        "limits": limits,
    }


async def prepare_create_campaign(
    form_data: dict,
    callback_url: str,
    origin_domain: str,
    signer_secret: str,
) -> dict:
    network = get_crowdfunding_network()
    factory_id = network["factory_id"]
    limits = await _read(factory_id, "limits", network=network)
    normalized = validate_create_form(form_data, limits)
    salt = secrets.token_bytes(32)
    campaign_address = derive_campaign_address(
        factory_id, salt, network["network_passphrase"]
    )
    prepared = await prepare_contract_transaction_uri(
        rpc_url=network["rpc_url"],
        contract_id=factory_id,
        function_name="create_campaign",
        source_account_id=normalized["creator"],
        parameters=build_create_campaign_parameters(normalized, salt),
        callback_url=callback_url,
        message=f'Create crowdfunding campaign "{normalized["name"]}"',
        origin_domain=origin_domain,
        signer_secret=signer_secret,
        network_passphrase=network["network_passphrase"],
    )
    return {
        **prepared,
        "campaign_address": campaign_address,
        "salt": salt.hex(),
        "form_data": normalized,
    }


async def prepare_campaign_action(
    campaign_address: str,
    action: str,
    form_data: dict,
    callback_url: str,
    origin_domain: str,
    signer_secret: str,
) -> dict:
    if not StrKey.is_valid_contract(campaign_address):
        raise ValueError("Invalid campaign contract address")
    normalized = validate_action_form(action, form_data)
    user = normalized["user"]
    network = get_crowdfunding_network()

    extra: dict = {}
    if action == "invest":
        function_name = "invest"
        parameters = [
            scval.to_address(user),
            scval.to_int128(normalized["amount_raw"]),
        ]
        message = "Invest in a crowdfunding campaign"
    elif action == "finalize":
        function_name = "finalize"
        parameters = []
        message = "Finalize a crowdfunding campaign"
    elif action == "refund":
        function_name = "refund"
        parameters = [scval.to_address(user)]
        message = "Refund your crowdfunding deposit"
    else:
        chunk = normalized["chunk"]
        investors = await _read(
            campaign_address, "investors", [scval.to_uint32(chunk)], network=network
        )
        if not investors:
            raise ValueError("This chunk has no investors")
        function_name = "refund_chunk"
        parameters = [scval.to_uint32(chunk)]
        message = f"Refund crowdfunding deposits of chunk {chunk} ({len(investors)} investors)"
        extra = {"investors": investors, "chunk": chunk}

    prepared = await prepare_contract_transaction_uri(
        rpc_url=network["rpc_url"],
        contract_id=campaign_address,
        function_name=function_name,
        source_account_id=user,
        parameters=parameters,
        callback_url=callback_url,
        message=message,
        origin_domain=origin_domain,
        signer_secret=signer_secret,
        network_passphrase=network["network_passphrase"],
    )
    return {**prepared, **extra}


def build_crowdfunding_contract_definition() -> dict:
    return {
        "contract_id": CROWDFUNDING_SECTION_ID,
        "title": "Crowdfunding",
        "description": "Create and manage crowdfunding campaigns.",
        "public": True,
        "blocks": [],
    }
