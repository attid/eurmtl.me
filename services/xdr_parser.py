import asyncio
import base64
import hashlib
import json
import copy
from datetime import datetime, timezone
from loguru import logger
from quart import current_app
from stellar_sdk import (
    FeeBumpTransactionEnvelope,
    HashMemo,
    Network,
    NoneMemo,
    TextMemo,
    TransactionEnvelope,
    PathPaymentStrictSend,
    PathPaymentStrictReceive,
    ManageSellOffer,
    Transaction,
    Keypair,
    Asset,
    CreateClaimableBalance,
    LiquidityPoolAsset,
    CreatePassiveSellOffer,
    ManageBuyOffer,
    Clawback,
    BumpSequence,
    BeginSponsoringFutureReserves,
    EndSponsoringFutureReserves,
    RevokeSponsorship,
    LiquidityPoolId,
    SetTrustLineFlags,
    LiquidityPoolWithdraw,
    LiquidityPoolDeposit,
    StrKey,
)
from stellar_sdk import xdr as stellar_xdr
from stellar_sdk.operation.create_claimable_balance import ClaimPredicateType

from infrastructure.repositories.transaction_repository import TransactionRepository
from other.grist_cache import grist_cache
from other.stellar_soroban import read_token_contract_display_name
from services.stellar_client import (
    get_available_balance_str,
    available_xlm,
    format_available_balance,
    check_asset_fresh,
    check_asset,
    get_account,
    get_pool_data,
    float2str,
    get_account_fresh,
)

tools_cash = {}


def get_key_sort(key, idx=1):
    """
    Returns an element from a tuple/list by index for use as a sort key.
    """
    return key[idx]


def _parse_transaction_envelope(xdr: str):
    try:
        if FeeBumpTransactionEnvelope.is_fee_bump_transaction_envelope(xdr):
            fee_transaction = FeeBumpTransactionEnvelope.from_xdr(
                xdr, network_passphrase=Network.PUBLIC_NETWORK_PASSPHRASE
            )
            return fee_transaction.transaction.inner_transaction_envelope

        return TransactionEnvelope.from_xdr(
            xdr, network_passphrase=Network.PUBLIC_NETWORK_PASSPHRASE
        )
    except (EOFError, TypeError, ValueError) as exc:
        raise ValueError("Invalid Stellar XDR") from exc


def decode_xdr_from_base64(xdr):
    import base64

    xdr = xdr.replace("%3D", "=")
    decoded_bytes = base64.urlsafe_b64decode(xdr)
    decoded_str = decoded_bytes.decode("utf-8")
    json.loads(decoded_str)


def decode_xdr_to_base64(xdr, return_json=False):
    transaction_envelope = _parse_transaction_envelope(xdr)
    transaction: Transaction = transaction_envelope.transaction
    new_json = {
        "attributes": {},
        "feeBumpAttributes": {"maxFee": "10101"},
        "operations": [],
    }

    def serialize_asset(asset):
        if isinstance(asset, (LiquidityPoolAsset, LiquidityPoolId)):
            return {
                "type": "liquidity_pool_shares",
                "liquidityPoolId": asset.liquidity_pool_id,
            }
        return asset.to_dict()

    def serialize_path(asset_path):
        """path в формате Horizon, который принимает /lab/build_xdr.

        Asset.to_dict() отдает type/code/issuer, а валидатор payload и парсер
        path в stellar_build_xdr() читают asset_type/asset_code/asset_issuer
        (как ответ /lab/path).
        """
        return json.dumps(
            [
                {"asset_type": "native"}
                if asset.is_native()
                else {
                    "asset_type": asset.type,
                    "asset_code": asset.code,
                    "asset_issuer": asset.issuer,
                }
                for asset in asset_path
            ]
        )

    fee = str(int(transaction.fee / len(transaction.operations)))
    new_json["attributes"] = {
        "sourceAccount": transaction.source.account_id,
        "sequence": str(transaction.sequence),
        "fee": fee,
        "baseFee": "100",
        "minFee": "5000",
    }

    if transaction.memo:
        if isinstance(transaction.memo, TextMemo):
            new_json["attributes"]["memoType"] = "MEMO_TEXT"
            new_json["attributes"]["memoContent"] = transaction.memo.memo_text.decode()
        elif isinstance(transaction.memo, HashMemo):
            new_json["attributes"]["memoType"] = "MEMO_HASH"
            new_json["attributes"]["memoContent"] = transaction.memo.memo_hash.hex()

    for op_idx, operation in enumerate(transaction.operations):
        op_name = type(operation).__name__
        op_name = op_name[0].lower() + op_name[1:]
        op_json = {"id": op_idx, "attributes": {}, "name": op_name}

        from stellar_sdk import (
            Payment,
            ChangeTrust,
            CreateAccount,
            SetOptions,
            ManageData,
            ClaimClaimableBalance,
            CreateClaimableBalance,
        )

        if isinstance(operation, Payment):
            op_json["attributes"] = {
                "destination": operation.destination.account_id,
                "asset": serialize_asset(operation.asset),
                "amount": float2str(operation.amount),
            }
        elif isinstance(operation, ChangeTrust):
            op_json["attributes"] = {
                "asset": serialize_asset(operation.asset),
                "limit": operation.limit,
            }
        elif isinstance(operation, ManageData):
            op_json["attributes"] = {
                "name": operation.data_name,
                "dataName": operation.data_name,
                "value": operation.data_value.decode()
                if operation.data_value is not None
                else "",
                "dataValue": operation.data_value.decode()
                if operation.data_value is not None
                else "",
            }
        elif isinstance(operation, CreateAccount):
            op_json["attributes"] = {
                "destination": operation.destination,
                "startingBalance": operation.starting_balance,
            }
        elif isinstance(operation, SetTrustLineFlags):
            op_json["attributes"] = {
                "trustor": operation.trustor,
                "asset": serialize_asset(operation.asset),
                "setFlags": operation.set_flags.value if operation.set_flags else None,
                "clearFlags": operation.clear_flags.value
                if operation.clear_flags
                else None,
            }
        elif isinstance(operation, ClaimClaimableBalance):
            op_json["attributes"] = {
                "balanceId": operation.balance_id,
            }
        elif isinstance(operation, CreateClaimableBalance):
            claimants_payload = []
            for claimant in operation.claimants:
                predicate = claimant.predicate
                predicate_type = "unconditional"
                predicate_value = None

                if (
                    predicate.claim_predicate_type
                    == ClaimPredicateType.CLAIM_PREDICATE_BEFORE_ABSOLUTE_TIME
                ):
                    predicate_type = "abs_before"
                    predicate_value = predicate.abs_before
                elif (
                    predicate.claim_predicate_type
                    == ClaimPredicateType.CLAIM_PREDICATE_BEFORE_RELATIVE_TIME
                ):
                    predicate_type = "rel_before"
                    predicate_value = predicate.rel_before
                elif (
                    predicate.claim_predicate_type
                    == ClaimPredicateType.CLAIM_PREDICATE_NOT
                ):
                    inner = predicate.not_predicate
                    if (
                        inner
                        and inner.claim_predicate_type
                        == ClaimPredicateType.CLAIM_PREDICATE_BEFORE_ABSOLUTE_TIME
                    ):
                        predicate_type = "abs_after"
                        predicate_value = inner.abs_before
                    elif (
                        inner
                        and inner.claim_predicate_type
                        == ClaimPredicateType.CLAIM_PREDICATE_BEFORE_RELATIVE_TIME
                    ):
                        predicate_type = "rel_after"
                        predicate_value = inner.rel_before

                claimants_payload.append(
                    {
                        "destination": claimant.destination,
                        "predicate_type": predicate_type,
                        "predicate_value": predicate_value,
                    }
                )

            op_json["attributes"] = {
                "asset": serialize_asset(operation.asset),
                "amount": float2str(operation.amount),
                "claimants": claimants_payload,
            }
        elif isinstance(operation, ManageSellOffer) or isinstance(
            operation, ManageBuyOffer
        ):
            op_json["attributes"] = {
                "amount": operation.amount,
                "price": operation.price.n / operation.price.d,
                "offerId": operation.offer_id,
                "selling": serialize_asset(operation.selling),
                "buying": serialize_asset(operation.buying),
            }
        elif isinstance(operation, CreatePassiveSellOffer):
            op_json["attributes"] = {
                "amount": operation.amount,
                "price": operation.price.n / operation.price.d,
                "selling": serialize_asset(operation.selling),
                "buying": serialize_asset(operation.buying),
            }
        elif isinstance(operation, Clawback):
            op_json["attributes"] = {
                "amount": operation.amount,
                "asset": operation.asset.to_dict(),
                "from": operation.from_.account_id,
            }
        elif isinstance(operation, BeginSponsoringFutureReserves):
            op_json["attributes"] = {"sponsoredId": operation.sponsored_id}
        elif isinstance(operation, EndSponsoringFutureReserves):
            op_json["attributes"] = {}
        elif isinstance(operation, RevokeSponsorship):
            attrs = {"revokeType": operation.revoke_sponsorship_type.name.lower()}
            if operation.account_id:
                attrs["revokeAccountId"] = operation.account_id
            elif operation.trustline:
                attrs["revokeTrustlineAccount"] = operation.trustline.account_id
                attrs["revokeTrustlineAsset"] = serialize_asset(
                    operation.trustline.asset
                )
            elif operation.offer:
                attrs["revokeOfferSeller"] = operation.offer.seller_id
                attrs["revokeOfferId"] = str(operation.offer.offer_id)
            elif operation.data:
                attrs["revokeDataAccount"] = operation.data.account_id
                attrs["revokeDataName"] = operation.data.data_name
            elif operation.claimable_balance_id:
                attrs["revokeClaimableBalanceId"] = operation.claimable_balance_id
            elif operation.liquidity_pool_id:
                attrs["revokeLiquidityPoolId"] = operation.liquidity_pool_id
            elif operation.signer:
                attrs["revokeSignerAccount"] = operation.signer.account_id
                attrs["revokeSignerKey"] = (
                    operation.signer.signer_key.encoded_signer_key
                )
            op_json["attributes"] = attrs
        elif isinstance(operation, BumpSequence):
            op_json["attributes"] = {"bumpTo": str(operation.bump_to)}
        elif isinstance(operation, SetOptions):
            if operation.signer:
                op_json["name"] = "setOptionsSigner"
                op_json["attributes"] = {
                    "signerAccount": operation.signer.signer_key.encoded_signer_key,
                    "weight": str(operation.signer.weight),
                }
            else:
                levels = (
                    operation.low_threshold,
                    operation.med_threshold,
                    operation.high_threshold,
                )
                if levels[0] == levels[1] == levels[2]:
                    threshold = levels[0]
                else:
                    threshold = "/".join(
                        "" if level is None else str(level) for level in levels
                    )
                op_json["attributes"] = {
                    "master": operation.master_weight,
                    "threshold": threshold,
                    "home": operation.home_domain,
                }
        elif isinstance(operation, PathPaymentStrictSend):
            op_json["name"] = "swap"
            op_json["attributes"] = {
                "sendAsset": operation.send_asset.to_dict(),
                "selling": operation.send_asset.to_dict(),
                "destinationAccount": operation.destination.account_id,
                "path": serialize_path(operation.path),
                "destMin": operation.dest_min,
                "destination": operation.dest_min,
                "sendAmount": operation.send_amount,
                "amount": operation.send_amount,
                "destAsset": operation.dest_asset.to_dict(),
                "buying": operation.dest_asset.to_dict(),
            }
        elif isinstance(operation, PathPaymentStrictReceive):
            # amount - сумма к получению (dest_amount), destination - максимум
            # отправки (send_max): та же форма, что у "swap".
            op_json["name"] = "swap_strict_receive"
            op_json["attributes"] = {
                "sendAsset": operation.send_asset.to_dict(),
                "selling": operation.send_asset.to_dict(),
                "destinationAccount": operation.destination.account_id,
                "path": serialize_path(operation.path),
                "sendMax": operation.send_max,
                "destination": operation.send_max,
                "destAmount": operation.dest_amount,
                "amount": operation.dest_amount,
                "destAsset": operation.dest_asset.to_dict(),
                "buying": operation.dest_asset.to_dict(),
            }
        elif isinstance(operation, LiquidityPoolWithdraw):
            op_json["attributes"] = {
                "liquidityPoolId": operation.liquidity_pool_id,
                "amount": operation.amount,
                "minAmountA": operation.min_amount_a,
                "minAmountB": operation.min_amount_b,
            }
        elif isinstance(operation, LiquidityPoolDeposit):
            op_json["attributes"] = {
                "liquidityPoolId": operation.liquidity_pool_id,
                "maxAmountA": operation.max_amount_a,
                "maxAmountB": operation.max_amount_b,
                "minPrice": operation.min_price.n / operation.min_price.d,
                "maxPrice": operation.max_price.n / operation.max_price.d,
            }
        else:
            op_json["attributes"] = {"detail": "Unsupported operation type"}
            print("00000000___00000000", type(operation).__name__)

        op_source_acc = (
            operation.source.account_id if operation.source is not None else None
        )
        op_json["attributes"]["sourceAccount"] = op_source_acc
        new_json["operations"].append(op_json)
    if return_json:
        return new_json
    json_data = json.dumps(new_json)
    json_bytes = json_data.encode("utf-8")
    import base64

    encoded_bytes = base64.urlsafe_b64encode(json_bytes)
    encoded_str = encoded_bytes.decode("utf-8")

    return encoded_str


def address_id_to_link(key) -> str:
    start_url = "https://viewer.eurmtl.me/account/"
    return f'<a href="{start_url}{key}" target="_blank">{key[:4] + ".." + key[-4:]}</a>'


def pool_id_to_link(key) -> str:
    start_url = "https://viewer.eurmtl.me/pool/"
    return f'<a href="{start_url}{key}" target="_blank">{key[:4] + ".." + key[-4:]}</a>'


def contract_id_to_link(key) -> str:
    start_url = "https://viewer.eurmtl.me/contract/"
    return f'<a href="{start_url}{key}" target="_blank">{key[:4] + ".." + key[-4:]}</a>'


async def asset_to_link(operation_asset) -> str:
    start_url = "https://viewer.eurmtl.me/asset/"
    if operation_asset.code == "XLM":
        return f'<a href="{start_url}{operation_asset.code}" target="_blank">{operation_asset.code}⭐</a>'
    else:
        star = ""
        # add * if we have asset in DB
        key = f"{operation_asset.code}-{operation_asset.issuer}"
        if key in tools_cash:
            asset = tools_cash[key]
            if asset:
                if asset[0]["issuer"] == operation_asset.issuer:
                    star = "⭐"
        else:
            asset = grist_cache.find_by_filter(
                "EURMTL_assets", "code", [operation_asset.code]
            )

            if asset:
                tools_cash[key] = asset
                if asset[0]["issuer"] == operation_asset.issuer:
                    star = "⭐"

        return f'<a href="{start_url}{operation_asset.code}-{operation_asset.issuer}" target="_blank">{operation_asset.code}{star}</a>'


class SimulatedLedger:
    """
    Simulates the state of the ledger for a single transaction analysis.
    """

    def __init__(self):
        self.accounts = {}  # account_id -> account_data from Horizon
        self.new_assets = set()  # set of "asset_code:asset_issuer"

    async def prefetch_accounts(self, account_ids: set, load=None):
        """Fetches initial account states from Horizon in parallel."""
        tasks = [(load or get_account)(acc_id) for acc_id in account_ids]
        results = await asyncio.gather(*tasks)
        for acc_id, acc_data in zip(account_ids, results):
            if acc_data and "id" in acc_data:
                self.accounts[acc_id] = copy.deepcopy(acc_data)
            else:
                # Initialize with a default structure if account not found
                self.accounts[acc_id] = {
                    "id": acc_id,
                    "balances": [],
                    "subentry_count": 0,
                    "num_sponsoring": 0,
                    "num_sponsored": 0,
                }

    def get_account(self, account_id: str):
        """Gets account data from the simulation."""
        return self.accounts.get(
            account_id,
            {
                "id": account_id,
                "balances": [],
                "subentry_count": 0,
                "num_sponsoring": 0,
                "num_sponsored": 0,
            },
        )

    def _get_asset_key(self, asset: Asset) -> str:
        """Generates a unique key for an asset."""
        if asset.is_native():
            return "XLM"
        return f"{asset.code}:{asset.issuer}"

    def update_balance(self, account_id: str, asset: Asset, amount_delta: float):
        """Updates the balance of an asset for a given account."""
        account = self.get_account(account_id)
        if "balances" not in account:
            account["balances"] = []

        balance_updated = False
        for balance in account["balances"]:
            if asset.is_native() and balance.get("asset_type") == "native":
                current_balance = float(balance["balance"])
                balance["balance"] = str(current_balance + amount_delta)
                balance_updated = True
                break
            elif (
                not asset.is_native()
                and balance.get("asset_code") == asset.code
                and balance.get("asset_issuer") == asset.issuer
            ):
                current_balance = float(balance["balance"])
                balance["balance"] = str(current_balance + amount_delta)
                balance_updated = True
                break

        if not balance_updated and amount_delta > 0:
            if asset.is_native():
                account["balances"].append(
                    {"asset_type": "native", "balance": str(amount_delta)}
                )
            else:
                account["balances"].append(
                    {
                        "asset_type": asset.type,
                        "asset_code": asset.code,
                        "asset_issuer": asset.issuer,
                        "balance": str(amount_delta),
                    }
                )

    def add_trustline(self, account_id: str, asset: Asset):
        """Adds a trustline to an account."""
        account = self.get_account(account_id)
        if "balances" not in account:
            account["balances"] = []

        if isinstance(asset, LiquidityPoolAsset):
            for balance in account["balances"]:
                if balance.get("liquidity_pool_id") == asset.liquidity_pool_id:
                    return
            account["balances"].append(
                {
                    "balance": "0.0000000",
                    "limit": "922337203685.4775807",
                    "asset_type": "liquidity_pool_shares",
                    "liquidity_pool_id": asset.liquidity_pool_id,
                }
            )
        else:
            for balance in account["balances"]:
                if (
                    not asset.is_native()
                    and balance.get("asset_code") == asset.code
                    and balance.get("asset_issuer") == asset.issuer
                ):
                    return
            account["balances"].append(
                {
                    "balance": "0.0000000",
                    "limit": "922337203685.4775807",
                    "asset_type": asset.type,
                    "asset_code": asset.code,
                    "asset_issuer": asset.issuer,
                }
            )

    def remove_trustline(self, account_id: str, asset: Asset):
        """Removes a trustline from an account."""
        account = self.get_account(account_id)
        if "balances" not in account:
            return

        if isinstance(asset, LiquidityPoolAsset):
            account["balances"] = [
                b
                for b in account["balances"]
                if not (
                    b.get("asset_type") == "liquidity_pool_shares"
                    and b.get("liquidity_pool_id") == asset.liquidity_pool_id
                )
            ]
        else:
            account["balances"] = [
                b
                for b in account["balances"]
                if not (
                    b.get("asset_code") == asset.code
                    and b.get("asset_issuer") == asset.issuer
                )
            ]

    def create_account(self, account_id: str, starting_balance: str):
        """Creates a new account in the simulation."""
        self.accounts[account_id] = {
            "id": account_id,
            "balances": [{"asset_type": "native", "balance": starting_balance}],
            "subentry_count": 0,
            "num_sponsoring": 0,
            "num_sponsored": 0,
        }

    def mark_asset_as_new(self, asset: Asset):
        """Marks an asset as being created within this transaction."""
        if not asset.is_native():
            self.new_assets.add(self._get_asset_key(asset))

    def is_asset_new(self, asset: Asset) -> bool:
        """Checks if an asset was marked as new."""
        if asset.is_native():
            return False
        return self._get_asset_key(asset) in self.new_assets


async def decode_invoke_host_function(operation):
    result = []
    try:
        hf = operation.host_function

        if hf.invoke_contract:
            ic = hf.invoke_contract
            contract_id_str = _decode_contract_address_to_string(ic.contract_address)
            fn = _decode_sc_symbol(ic.function_name)
            args_rendered = ", ".join(
                _render_call_argument(arg) for arg in ic.args or []
            )
            result.append(
                f"      Contract call: {contract_id_to_link(contract_id_str)}.{fn}({args_rendered})"
            )
            result.extend(await _render_auth_sub_invocation_summaries(operation))

        elif hf.create_contract_v2:
            cc = hf.create_contract_v2
            result.append("      Create Contract (V2):")
            result.extend(_render_create_contract(cc))
            result.append(
                "        Constructor arguments: "
                + ", ".join(_render_call_argument(arg) for arg in cc.constructor_args)
            )

        elif hf.create_contract:
            result.append("      Create Contract:")
            result.extend(_render_create_contract(hf.create_contract))

        elif hf.wasm is not None:
            # Загружаемый WASM лежит в сети по хешу SHA-256 от байт кода.
            result.append(
                f"      Install Contract Code (Hash: {hashlib.sha256(hf.wasm).hexdigest()})"
            )

    except Exception as e:
        result.append(f"      <error parsing HostFunction: {str(e)}>")

    return result


def _decode_sc_symbol(symbol) -> str:
    if hasattr(symbol, "sc_symbol"):
        return symbol.sc_symbol.decode("utf-8")
    return str(symbol)


def _contract_id_bytes(address) -> bytes:
    # stellar-sdk 17: SCAddress.contract_id — это ContractID(Hash(bytes)).
    return address.contract_id.contract_id.hash


def _decode_contract_address_to_string(address) -> str:
    try:
        return StrKey.encode_contract(_contract_id_bytes(address))
    except Exception:
        return _contract_id_bytes(address).hex()


def _decode_sc_string_value(sc_string) -> str:
    raw = getattr(sc_string, "sc_string", sc_string)
    if isinstance(raw, bytes):
        return raw.decode("utf-8", errors="replace")
    return str(raw)


def _sc_address_to_string(address) -> str | None:
    """StrKey аккаунта или контракта; None для прочих типов SCAddress."""
    if address.type.value == 0 and address.account_id:
        return StrKey.encode_ed25519_public_key(
            address.account_id.account_id.ed25519.uint256
        )
    if address.type.value == 1 and address.contract_id:
        return StrKey.encode_contract(_contract_id_bytes(address))
    return None


def _sc_address_to_link(address) -> str:
    key = _sc_address_to_string(address)
    if key is None:
        return "None (SCAddress error)"
    if key.startswith("G"):
        return address_id_to_link(key)
    return contract_id_to_link(key)


def _render_contract_id_preimage(preimage) -> str:
    if (
        preimage.type
        == stellar_xdr.ContractIDPreimageType.CONTRACT_ID_PREIMAGE_FROM_ADDRESS
    ):
        from_address = preimage.from_address
        return (
            f"from address {_sc_address_to_link(from_address.address)} "
            f"(salt: {from_address.salt.uint256.hex()})"
        )
    asset = Asset.from_xdr_object(preimage.from_asset)
    if asset.is_native():
        return "from asset XLM"
    return f"from asset {asset.code}:{asset.issuer}"


def _render_contract_executable(executable) -> str:
    if executable.type == stellar_xdr.ContractExecutableType.CONTRACT_EXECUTABLE_WASM:
        return f"WASM {executable.wasm_hash.hash.hex()}"
    if (
        executable.type
        == stellar_xdr.ContractExecutableType.CONTRACT_EXECUTABLE_STELLAR_ASSET
    ):
        return "Stellar Asset"
    return executable.type.name


def _render_create_contract(args) -> list[str]:
    return [
        "        Contract ID Preimage: "
        f"{_render_contract_id_preimage(args.contract_id_preimage)}",
        f"        Executable: {_render_contract_executable(args.executable)}",
    ]


def _render_call_argument(val) -> str:
    if val.type.value == 18:
        addr = val.address
        if addr and addr.type.value in (0, 1):
            return _sc_address_to_link(addr)

    if hasattr(val, "str") and val.str is not None:
        return json.dumps(_decode_sc_string_value(val.str), ensure_ascii=False)

    return str(decode_scval(val))


async def _render_auth_sub_invocation_summaries(operation) -> list[str]:
    lines = []
    unknown_count = 0
    for auth_entry in getattr(operation, "auth", []) or []:
        root_invocation = getattr(auth_entry, "root_invocation", None)
        if root_invocation is not None:
            nested_lines, nested_unknown_count = await _render_sub_invocation_summaries(
                root_invocation
            )
            lines.extend(nested_lines)
            unknown_count += nested_unknown_count
    if unknown_count:
        lines.append(
            f"      Warning: also contains {unknown_count} additional sub-invocation(s) not yet decoded"
        )
    return lines


async def _render_sub_invocation_summaries(invocation) -> tuple[list[str], int]:
    lines = []
    unknown_count = 0
    for sub_invocation in getattr(invocation, "sub_invocations", []) or []:
        line = await _render_sub_invocation_summary(sub_invocation)
        if line:
            lines.append(line)
        else:
            unknown_count += 1
        nested_lines, nested_unknown_count = await _render_sub_invocation_summaries(
            sub_invocation
        )
        lines.extend(nested_lines)
        unknown_count += nested_unknown_count
    return lines, unknown_count


async def _render_sub_invocation_summary(invocation) -> str:
    function = getattr(invocation, "function", None)
    contract_fn = getattr(function, "contract_fn", None)
    if contract_fn is None:
        return ""

    function_name = _decode_sc_symbol(contract_fn.function_name)
    token_contract_id = _decode_contract_address_to_string(contract_fn.contract_address)
    token_name = await _resolve_sub_invocation_token_name(token_contract_id)

    if function_name == "transfer" and len(contract_fn.args) >= 3:
        source = _render_call_argument(contract_fn.args[0])
        destination = _render_call_argument(contract_fn.args[1])
        amount_raw = decode_scval(contract_fn.args[2])
        amount_display = _format_sub_invocation_amount(amount_raw)
        return (
            f"      Transfer {amount_display} {token_name} ({amount_raw} raw) "
            f"from {source} to {destination}"
        )

    if function_name == "burn" and len(contract_fn.args) >= 2:
        source = _render_call_argument(contract_fn.args[0])
        amount_raw = decode_scval(contract_fn.args[1])
        amount_display = _format_sub_invocation_amount(amount_raw)
        return (
            f"      Burn {amount_display} {token_name} ({amount_raw} raw) from {source}"
        )

    args_rendered = ", ".join(
        _render_call_argument(arg) for arg in contract_fn.args or []
    )
    return (
        f"      Nested call: {contract_id_to_link(token_contract_id)}."
        f"{function_name}({args_rendered})"
    )


async def _resolve_sub_invocation_token_name(token_contract_id: str) -> str:
    try:
        token_name = await read_token_contract_display_name(
            rpc_url="https://soroban-rpc.mainnet.stellar.gateway.fm",
            contract_id=token_contract_id,
        )
    except Exception:
        token_name = token_contract_id[:4] + ".." + token_contract_id[-4:]
    if token_name == "native":
        token_name = "XLM"
    return token_name


def _format_sub_invocation_amount(amount_raw: str) -> str:
    try:
        scaled = int(amount_raw) / 10_000_000
        return f"{scaled:.7f}".rstrip("0").rstrip(".")
    except Exception:
        return amount_raw


def decode_scval(val):
    try:
        # Void (пустой SCVal): в SDK SCV_VOID = 1, SCV_BOOL = 0.
        if val.type.value == 1:
            return "Void"

        # Адрес
        if val.type.value == 18:
            addr = val.address
            if addr is None:
                return "None (SCAddress missing)"
            if addr.type.value == 0 and addr.account_id:
                account_id_bytes = addr.account_id.account_id.ed25519.uint256
                return StrKey.encode_ed25519_public_key(account_id_bytes)
            elif addr.type.value == 1 and addr.contract_id:
                return StrKey.encode_contract(_contract_id_bytes(addr))
            else:
                return "None (SCAddress error)"

        # Символ
        if hasattr(val, "sym") and val.sym:
            return val.sym.sc_symbol.decode("utf-8")

        # Bool
        if hasattr(val, "b") and val.b is not None:
            return "true" if bool(val.b) else "false"

        # Строка
        if hasattr(val, "str") and val.str is not None:
            return _decode_sc_string_value(val.str)

        # Bytes
        if hasattr(val, "bytes") and val.bytes is not None:
            return val.bytes.sc_bytes.hex()

        # Вектор
        if hasattr(val, "vec") and val.vec and val.vec.sc_vec:
            return "[" + ", ".join(decode_scval(v) for v in val.vec.sc_vec) + "]"

        # u32
        if hasattr(val, "u32") and val.u32 is not None:
            return str(val.u32.uint32)

        # u128
        if hasattr(val, "u128") and val.u128:
            return str(val.u128.lo.uint64 + (val.u128.hi.uint64 << 64))

        # i128
        if hasattr(val, "i128") and val.i128:
            hi = val.i128.hi.int64
            lo = val.i128.lo.uint64
            return str((hi << 64) + lo)

        # i32 / u64 / i64
        if hasattr(val, "i32") and val.i32 is not None:
            return str(val.i32.int32)
        if hasattr(val, "u64") and val.u64 is not None:
            return str(val.u64.uint64)
        if hasattr(val, "i64") and val.i64 is not None:
            return str(val.i64.int64)

        # TimePoint и Duration — секунды
        if hasattr(val, "timepoint") and val.timepoint is not None:
            return str(val.timepoint.time_point.uint64)
        if hasattr(val, "duration") and val.duration is not None:
            return str(val.duration.duration.uint64)

        # u256 и i256: четыре 64-битные части, старшая знаковая у i256
        if hasattr(val, "u256") and val.u256:
            p = val.u256
            return str(
                p.lo_lo.uint64
                + (p.lo_hi.uint64 << 64)
                + (p.hi_lo.uint64 << 128)
                + (p.hi_hi.uint64 << 192)
            )
        if hasattr(val, "i256") and val.i256:
            p = val.i256
            return str(
                p.lo_lo.uint64
                + (p.lo_hi.uint64 << 64)
                + (p.hi_lo.uint64 << 128)
                + (p.hi_hi.int64 << 192)
            )

        # Map
        if hasattr(val, "map") and val.map is not None:
            return (
                "{"
                + ", ".join(
                    f"{decode_scval(entry.key)}: {decode_scval(entry.val)}"
                    for entry in val.map.sc_map
                )
                + "}"
            )

        return f"None (неизвестный SCVal) (<SCVal [type={val.type.value}, sym={getattr(val.sym, 'sc_symbol', None)}>])"

    except Exception as e:
        return f"<error decoding SCVal: {str(e)}>"


async def decode_xdr_to_text(xdr, only_op_number=None, *, analysis: dict | None = None):
    # Keep legacy rendering intact. Record issues where they occur, before HTML formatting.
    idx = None
    accounts = {}
    assets = {}

    async def fresh(account_id):
        if account_id not in accounts:
            accounts[account_id] = await get_account_fresh(account_id, strict=True)
        return accounts[account_id]

    async def balance(account_id):
        if analysis is None:
            return await get_available_balance_str(account_id)
        info = await fresh(account_id)
        analysis["accounts"][account_id] = {
            "available_xlm": available_xlm(info) if info.get("id") else None
        }
        return format_available_balance(info)

    def issue(color, code, message, **details):
        if analysis is not None:
            analysis["issues"].append(
                {
                    "level": "error" if color == "red" else "warning",
                    "operation": idx,
                    "code": code,
                    "message": message,
                    **details,
                }
            )
        return f'<div style="color: {color};">{message}</div>'

    async def asset_check(asset, opening=False):
        if analysis is None:
            return await check_asset(asset)
        if asset not in assets:
            assets[asset] = await check_asset_fresh(asset)
        if assets[asset] and not opening:
            issue("red", "asset_missing", f"Asset {asset.code} not found")
        return assets[asset]

    result = []
    data_exist = False

    def humanize_relative_seconds(total_seconds: int) -> str:
        days, remainder = divmod(int(total_seconds), 86400)
        hours, remainder = divmod(remainder, 3600)
        minutes, seconds = divmod(remainder, 60)

        parts = []
        if days:
            parts.append(f"{days}д")
        if hours:
            parts.append(f"{hours}ч")
        if minutes:
            parts.append(f"{minutes}м")
        if seconds or not parts:
            parts.append(f"{seconds}с")

        return " ".join(parts)

    def format_claim_predicate(predicate, level: int = 0):
        if predicate is None:
            return []

        prefix = "  " * level + "- "
        predicate_type = predicate.claim_predicate_type

        if predicate_type == ClaimPredicateType.CLAIM_PREDICATE_UNCONDITIONAL:
            return [f"{prefix}Без ограничений"]

        if predicate_type == ClaimPredicateType.CLAIM_PREDICATE_BEFORE_ABSOLUTE_TIME:
            if predicate.abs_before is not None:
                claim_until = datetime.fromtimestamp(
                    predicate.abs_before, tz=timezone.utc
                )
                formatted_time = claim_until.strftime("%d.%m.%Y %H:%M:%S")
                return [f"{prefix}Можно получить до {formatted_time} UTC"]
            return [f"{prefix}Ограничение по абсолютному времени не указано"]

        if predicate_type == ClaimPredicateType.CLAIM_PREDICATE_BEFORE_RELATIVE_TIME:
            if predicate.rel_before is not None:
                human_readable = humanize_relative_seconds(predicate.rel_before)
                return [
                    f"{prefix}Можно получить в течение {predicate.rel_before} секунд (~{human_readable}) после создания"
                ]
            return [f"{prefix}Ограничение по относительному времени не указано"]

        if predicate_type == ClaimPredicateType.CLAIM_PREDICATE_AND:
            lines = [f"{prefix}Все перечисленные условия должны выполниться:"]
            if predicate.and_predicates is not None:
                lines.extend(
                    format_claim_predicate(predicate.and_predicates.left, level + 1)
                )
                lines.extend(
                    format_claim_predicate(predicate.and_predicates.right, level + 1)
                )
            return lines

        if predicate_type == ClaimPredicateType.CLAIM_PREDICATE_OR:
            lines = [f"{prefix}Достаточно выполнения любого из условий:"]
            if predicate.or_predicates is not None:
                lines.extend(
                    format_claim_predicate(predicate.or_predicates.left, level + 1)
                )
                lines.extend(
                    format_claim_predicate(predicate.or_predicates.right, level + 1)
                )
            return lines

        if predicate_type == ClaimPredicateType.CLAIM_PREDICATE_NOT:
            lines = [f"{prefix}Следующее условие НЕ должно выполниться:"]
            if predicate.not_predicate is not None:
                lines.extend(format_claim_predicate(predicate.not_predicate, level + 1))
            return lines

        return [f"{prefix}Неизвестный тип условия"]

    transaction = _parse_transaction_envelope(xdr)
    sequence = transaction.transaction.sequence

    balance_str = await balance(transaction.transaction.source.account_id)
    result.append(f"Sequence Number {sequence} {balance_str}")

    # Проверяем наличие других транзакций с таким же sequence
    async with current_app.db_pool() as db_session:
        repo = TransactionRepository(db_session)
        exclude_hash = (
            transaction.hash_hex() if hasattr(transaction, "hash_hex") else None
        )
        same_sequence_txs = await repo.get_by_sequence(sequence, exclude_hash)

        if same_sequence_txs:
            if analysis is not None:
                issue(
                    "orange",
                    "same_sequence",
                    "Другие транзакции с этим sequence",
                    hashes=[tx.hash for tx in same_sequence_txs],
                )
            links = [
                f'<a href="https://eurmtl.me/sign_tools/{tx.hash}">{tx.description[:10]}...</a>'
                for tx in same_sequence_txs
            ]
            result.append(
                f'<div style="color: orange;">Другие транзакции с этим sequence: {", ".join(links)} </div>'
            )

    account_info = await (fresh if analysis is not None else get_account_fresh)(
        transaction.transaction.source.account_id
    )
    if "sequence" not in account_info:
        result.append(
            issue(
                "red", "missing_sequence", "Аккаунт не найден или не содержит sequence"
            )
        )
        return result
    server_sequence = int(account_info["sequence"])
    expected_sequence = server_sequence + 1

    if sequence != expected_sequence:
        diff = sequence - expected_sequence
        if diff < 0:
            result.append(
                issue(
                    "red",
                    "sequence_used",
                    f"Пропущено Sequence {-diff} номеров (current: {sequence}, expected: {expected_sequence})",
                )
            )
        else:
            result.append(
                issue(
                    "orange",
                    "sequence_gap",
                    f"Номер Sequence больше на {diff} (current: {sequence}, expected: {expected_sequence})",
                )
            )

    if transaction.transaction.fee < 5000:
        result.append(
            issue("orange", "low_fee", f"Bad Fee {transaction.transaction.fee}! ")
        )
    else:
        result.append(f"Fee {transaction.transaction.fee}")

    if (
        transaction.transaction.preconditions
        and transaction.transaction.preconditions.time_bounds
        and transaction.transaction.preconditions.time_bounds.max_time > 0
    ):
        max_time_ts = transaction.transaction.preconditions.time_bounds.max_time
        max_time_dt = datetime.fromtimestamp(max_time_ts, tz=timezone.utc)
        now_dt = datetime.now(timezone.utc)

        human_readable_time = max_time_dt.strftime("%d.%m.%Y %H:%M:%S")

        color = ""
        if max_time_dt < now_dt:
            color = 'style="color: red;"'  # Время прошло
        elif max_time_dt.date() == now_dt.date():
            color = 'style="color: orange;"'  # Время сегодня

        if analysis is not None and color:
            issue(
                "red" if max_time_dt < now_dt else "orange",
                "max_time",
                f"MaxTime {human_readable_time} UTC",
            )
        result.append(f"<span {color}>MaxTime ! {human_readable_time} UTC</span>")

    result.append(
        f"Операции с аккаунта {address_id_to_link(transaction.transaction.source.account_id)}"
    )

    memo = transaction.transaction.memo
    if isinstance(memo, NoneMemo):
        result.append("  No memo\n")
    elif isinstance(memo, TextMemo):
        result.append(f'  Memo text: "{memo.memo_text.decode()}"\n')
    elif isinstance(memo, HashMemo):
        result.append(f'  Memo hash (hex): "{memo.memo_hash.hex()}"\n')
    else:
        result.append(f"  Memo is of unsupported type {type(memo).__name__}...\n")

    result.append(f"  Всего {len(transaction.transaction.operations)} операций\n")

    # --- Simulation Setup ---
    all_account_ids = {transaction.transaction.source.account_id}
    for idx, op in enumerate(transaction.transaction.operations):
        if only_op_number is not None and idx != only_op_number:
            continue
        if op.source:
            all_account_ids.add(op.source.account_id)

        # Accounts in 'destination', 'trustor', etc. fields
        if hasattr(op, "destination") and op.destination:
            if isinstance(op.destination, str):
                all_account_ids.add(op.destination)
            elif hasattr(op.destination, "account_id"):
                all_account_ids.add(op.destination.account_id)
        if hasattr(op, "trustor") and op.trustor:
            all_account_ids.add(op.trustor)
        if hasattr(op, "sponsored_id") and op.sponsored_id:
            all_account_ids.add(op.sponsored_id)
        if hasattr(op, "from_") and op.from_:
            all_account_ids.add(op.from_.account_id)
        if isinstance(op, CreateClaimableBalance):
            for claimant in op.claimants:
                all_account_ids.add(claimant.destination)

        # Asset issuers
        assets_to_check = []
        for attr in ["asset", "send_asset", "dest_asset", "selling", "buying"]:
            if hasattr(op, attr):
                asset = getattr(op, attr)
                if asset:
                    assets_to_check.append(asset)

        for asset in assets_to_check:
            if isinstance(asset, LiquidityPoolAsset):
                for pool_asset in [asset.asset_a, asset.asset_b]:
                    if not pool_asset.is_native():
                        all_account_ids.add(pool_asset.issuer)
                continue
            if not asset.is_native():
                all_account_ids.add(asset.issuer)

    simulated_ledger = SimulatedLedger()
    await simulated_ledger.prefetch_accounts(
        all_account_ids, fresh if analysis is not None else None
    )
    # --- End Simulation Setup ---

    for idx, operation in enumerate(transaction.transaction.operations):
        if only_op_number:
            if idx == 0:
                result.clear()  # clear transaction info
            if idx != only_op_number:
                continue
            if idx > only_op_number:
                break

        result.append(f"Операция {idx} - {type(operation).__name__}")

        op_source_id = (
            operation.source.account_id
            if operation.source
            else transaction.transaction.source.account_id
        )
        if operation.source:
            balance_str = await balance(op_source_id)
            result.append(
                f"*** для аккаунта {address_id_to_link(op_source_id)} {balance_str}"
            )

        if type(operation).__name__ == "Payment":
            data_exist = True
            dest_id = operation.destination.account_id
            result.append(
                f"    Перевод {operation.amount} {await asset_to_link(operation.asset)} на аккаунт {address_id_to_link(dest_id)}"
            )

            # --- Validation ---
            if not operation.asset.is_native():
                # Check asset existence
                if not simulated_ledger.is_asset_new(operation.asset):
                    check_res = await asset_check(operation.asset)
                    if check_res:
                        result.append(check_res)

                # Check trustline
                if dest_id != operation.asset.issuer:
                    dest_account_sim = simulated_ledger.get_account(dest_id)
                    asset_found = any(
                        b.get("asset_code") == operation.asset.code
                        and b.get("asset_issuer") == operation.asset.issuer
                        for b in dest_account_sim.get("balances", [])
                    )
                    if not asset_found:
                        result.append(
                            issue(
                                "red",
                                "missing_trustline",
                                f"Error: Trustline for {operation.asset.code} not found on destination account.",
                            )
                        )

            # Check balance
            if op_source_id != operation.asset.issuer:
                source_account_sim = simulated_ledger.get_account(op_source_id)
                source_sum = 0
                for b in source_account_sim.get("balances", []):
                    if operation.asset.is_native() and b.get("asset_type") == "native":
                        source_sum = float(b.get("balance", 0))
                        break
                    elif (
                        not operation.asset.is_native()
                        and b.get("asset_code") == operation.asset.code
                        and b.get("asset_issuer") == operation.asset.issuer
                    ):
                        source_sum = float(b.get("balance", 0))
                        break
                if source_sum < float(operation.amount):
                    result.append(
                        issue(
                            "red",
                            "insufficient_balance",
                            f"Error: Not enough balance ({source_sum}) to send {operation.amount}.",
                            asset=operation.asset.code,
                            required=operation.amount,
                            available=str(source_sum),
                        )
                    )

            # --- State Update ---
            simulated_ledger.update_balance(
                op_source_id, operation.asset, -float(operation.amount)
            )
            simulated_ledger.update_balance(
                dest_id, operation.asset, float(operation.amount)
            )
            continue

        if type(operation).__name__ == "ChangeTrust":
            data_exist = True
            source_id = op_source_id

            # --- Validation & Description ---
            if isinstance(operation.asset, LiquidityPoolAsset):
                if operation.limit == "0":
                    result.append(
                        f"    Закрываем линию доверия к пулу {pool_id_to_link(operation.asset.liquidity_pool_id)} {await asset_to_link(operation.asset.asset_a)}/{await asset_to_link(operation.asset.asset_b)}"
                    )
                else:
                    result.append(
                        f"    Открываем линию доверия к пулу {pool_id_to_link(operation.asset.liquidity_pool_id)} {await asset_to_link(operation.asset.asset_a)}/{await asset_to_link(operation.asset.asset_b)}"
                    )
            else:
                # Check asset existence
                if not simulated_ledger.is_asset_new(operation.asset):
                    check_res = await asset_check(operation.asset, opening=True)
                    if "not exist" in check_res:
                        result.append(
                            issue(
                                "orange",
                                "asset_creation",
                                f"Инфо: Ассет {operation.asset.code} возможно создается в этой транзакции.",
                            )
                        )
                        simulated_ledger.mark_asset_as_new(operation.asset)
                    elif check_res:
                        result.append(check_res)

                if operation.asset.issuer == source_id:
                    result.append(
                        issue(
                            "red",
                            "self_trust",
                            "MELFORMED: You can`t open trustline for yourself!",
                        )
                    )

                if operation.limit == "0":
                    result.append(
                        f"    Закрываем линию доверия к токену {await asset_to_link(operation.asset)} от аккаунта {address_id_to_link(operation.asset.issuer)}"
                    )
                else:
                    result.append(
                        f"    Открываем линию доверия к токену {await asset_to_link(operation.asset)} от аккаунта {address_id_to_link(operation.asset.issuer)}"
                    )

            # --- State Update ---
            if operation.limit != "0":
                simulated_ledger.add_trustline(source_id, operation.asset)
            else:
                simulated_ledger.remove_trustline(source_id, operation.asset)
            continue

        if type(operation).__name__ == "CreateAccount":
            data_exist = True
            dest_id = operation.destination
            start_balance = operation.starting_balance
            result.append(
                f"    Создание аккаунта {address_id_to_link(dest_id)} с суммой {start_balance} XLM"
            )

            # --- State Update ---
            simulated_ledger.create_account(dest_id, start_balance)
            simulated_ledger.update_balance(
                op_source_id, Asset.native(), -float(start_balance)
            )
            continue

        # --- Fallback to original logic for other operations ---
        if operation.source:
            pass

        if type(operation).__name__ == "SetOptions":
            data_exist = True
            if operation.signer:
                result.append(
                    f"    Изменяем подписанта {address_id_to_link(operation.signer.signer_key.encoded_signer_key)} новые голоса : {operation.signer.weight}"
                )
            if (
                operation.med_threshold
                or operation.low_threshold
                or operation.high_threshold
            ):
                data_exist = True
                result.append(
                    f"Установка нового требования. Нужно будет {operation.low_threshold}/{operation.med_threshold}/{operation.high_threshold} голосов"
                )
            if operation.home_domain:
                data_exist = True
                result.append(f"Установка нового домена {operation.home_domain}")
            if operation.master_weight is not None:
                data_exist = True
                result.append(f"Установка master_weight {operation.master_weight}")

            continue

        if type(operation).__name__ == "CreateClaimableBalance":
            data_exist = True
            result.append(
                f"    Создаём claimable баланс {operation.amount} {await asset_to_link(operation.asset)}"
            )

            for claimant_idx, claimant in enumerate(operation.claimants, start=1):
                result.append(
                    f"    Получатель {claimant_idx}: {address_id_to_link(claimant.destination)}"
                )

                predicate_lines = format_claim_predicate(claimant.predicate, level=3)
                if predicate_lines:
                    result.append("      Условия получения:")
                    result.extend(predicate_lines)
                else:
                    result.append("      Условия получения: без ограничений")

            continue
        if type(operation).__name__ == "ManageSellOffer":
            data_exist = True
            # check valid asset
            if not simulated_ledger.is_asset_new(operation.selling):
                result.append(await asset_check(operation.selling))
            if not simulated_ledger.is_asset_new(operation.buying):
                result.append(await asset_check(operation.buying))

            result.append(
                f"    Офер на продажу {operation.amount} {await asset_to_link(operation.selling)} по цене {operation.price.n / operation.price.d} {await asset_to_link(operation.buying)}"
            )
            if operation.offer_id != 0:
                result.append(
                    f'    Номер офера <a href="https://viewer.eurmtl.me/offer/{operation.offer_id}">{operation.offer_id}</a>'
                )
            # check balance тут надо проверить сумму
            source_account = simulated_ledger.get_account(op_source_id)
            selling_asset_code = (
                operation.selling.code if hasattr(operation.selling, "code") else "XLM"
            )
            selling_sum = sum(
                float(balance.get("balance"))
                for balance in source_account["balances"]
                if balance.get("asset_code") == selling_asset_code
                or (
                    selling_asset_code == "XLM"
                    and "asset_type" in balance
                    and balance["asset_type"] == "native"
                )
            )

            selling_asset_issuer = getattr(operation.selling, "issuer", None)
            if (
                selling_sum < float(operation.amount)
                and selling_asset_issuer != op_source_id
            ):
                result.append(
                    issue(
                        "red",
                        "insufficient_sell",
                        f"Error: Not enough balance to sell {selling_asset_code}! ",
                    )
                )

            continue
        if type(operation).__name__ == "CreatePassiveSellOffer":
            data_exist = True
            result.append(
                f"    Пассивный офер на продажу {operation.amount} {await asset_to_link(operation.selling)} по цене {operation.price.n / operation.price.d} {await asset_to_link(operation.buying)}"
            )
            source_account = simulated_ledger.get_account(op_source_id)
            selling_asset_code = (
                operation.selling.code if hasattr(operation.selling, "code") else "XLM"
            )
            selling_sum = sum(
                float(balance.get("balance"))
                for balance in source_account["balances"]
                if balance.get("asset_code") == selling_asset_code
                or (
                    selling_asset_code == "XLM"
                    and "asset_type" in balance
                    and balance["asset_type"] == "native"
                )
            )

            selling_asset_issuer = getattr(operation.selling, "issuer", None)
            if (
                selling_sum < float(operation.amount)
                and selling_asset_issuer != op_source_id
            ):
                result.append(
                    issue(
                        "red",
                        "insufficient_sell",
                        f"Error: Not enough balance to sell {selling_asset_code}! ",
                    )
                )
            continue
        if type(operation).__name__ == "ManageBuyOffer":
            data_exist = True
            # check valid asset
            if not simulated_ledger.is_asset_new(operation.selling):
                result.append(await asset_check(operation.selling))
            if not simulated_ledger.is_asset_new(operation.buying):
                result.append(await asset_check(operation.buying))

            result.append(
                f"    Офер на покупку {operation.amount} {await asset_to_link(operation.buying)} по цене {operation.price.n / operation.price.d} {await asset_to_link(operation.selling)}"
            )
            if operation.offer_id != 0:
                result.append(
                    f'    Номер офера <a href="https://viewer.eurmtl.me/offer/{operation.offer_id}">{operation.offer_id}</a>'
                )

            source_account = simulated_ledger.get_account(op_source_id)
            selling_asset_code = (
                operation.selling.code if hasattr(operation.selling, "code") else "XLM"
            )
            required_amount_to_spend = float(operation.amount) * (
                operation.price.n / operation.price.d
            )

            selling_sum = sum(
                float(balance.get("balance"))
                for balance in source_account["balances"]
                if balance.get("asset_code") == selling_asset_code
                or (
                    selling_asset_code == "XLM"
                    and "asset_type" in balance
                    and balance["asset_type"] == "native"
                )
            )

            selling_asset_issuer = getattr(operation.selling, "issuer", None)
            if (
                selling_sum < required_amount_to_spend
                and selling_asset_issuer != op_source_id
            ):
                result.append(
                    issue(
                        "red",
                        "insufficient_buy",
                        f"Error: Not enough {selling_asset_code} to buy! Required: {required_amount_to_spend}, Available: {selling_sum}",
                    )
                )

            continue
        if type(operation).__name__ == "PathPaymentStrictSend":
            data_exist = True
            # check valid asset
            if not simulated_ledger.is_asset_new(operation.send_asset):
                result.append(await asset_check(operation.send_asset))
            if not simulated_ledger.is_asset_new(operation.dest_asset):
                result.append(await asset_check(operation.dest_asset))

            result.append(
                f"    Покупка {address_id_to_link(operation.destination.account_id)}, шлем {await asset_to_link(operation.send_asset)} {operation.send_amount} в обмен на {await asset_to_link(operation.dest_asset)} min {operation.dest_min} "
            )
            continue
        if type(operation).__name__ == "PathPaymentStrictReceive":
            data_exist = True
            # check valid asset
            if not simulated_ledger.is_asset_new(operation.send_asset):
                result.append(await asset_check(operation.send_asset))
            if not simulated_ledger.is_asset_new(operation.dest_asset):
                result.append(await asset_check(operation.dest_asset))
            result.append(
                f"    Продажа {address_id_to_link(operation.destination.account_id)}, получаем {await asset_to_link(operation.dest_asset)} {operation.dest_amount}, шлём {await asset_to_link(operation.send_asset)} max {operation.send_max} "
            )
            continue
        if type(operation).__name__ == "ManageData":
            data_exist = True
            result.append(
                f"    ManageData {operation.data_name} = {operation.data_value} "
            )
            continue
        if type(operation).__name__ == "SetTrustLineFlags":
            data_exist = True
            result.append(
                f"    Trustor {address_id_to_link(operation.trustor)} for asset {await asset_to_link(operation.asset)}"
            )
            if operation.clear_flags is not None:
                result.append(f"    Clear flags: {operation.clear_flags}")
            if operation.set_flags is not None:
                result.append(f"    Set flags: {operation.set_flags}")

            issuer_account = simulated_ledger.get_account(operation.asset.issuer)
            if issuer_account.get("flags", {}).get("auth_required"):
                pass
            else:
                if analysis is not None:
                    issue(
                        "orange", "issuer_auth", "Issuer does not require authorization"
                    )
                result.append(
                    f'    <div style="color: orange;">Warning: issuer {address_id_to_link(operation.asset.issuer)} '
                    f"not need auth </div>"
                )

            continue

        if type(operation).__name__ == "AccountMerge":
            data_exist = True
            result.append(
                f"    Слияние аккаунта c {address_id_to_link(operation.destination.account_id)} "
            )
            continue
        if type(operation).__name__ == "ClaimClaimableBalance":
            data_exist = True
            result.append(
                f"    ClaimClaimableBalance {address_id_to_link(operation.balance_id)}"
            )
            continue
        if type(operation).__name__ == "BumpSequence":
            data_exist = True
            result.append(f"    BumpSequence to {operation.bump_to}")
            continue
        if type(operation).__name__ == "BeginSponsoringFutureReserves":
            data_exist = True
            result.append(
                f"    BeginSponsoringFutureReserves {address_id_to_link(operation.sponsored_id)}"
            )
            continue
        if type(operation).__name__ == "EndSponsoringFutureReserves":
            data_exist = True
            result.append("    EndSponsoringFutureReserves")
            continue
        if type(operation).__name__ == "Clawback":
            data_exist = True
            result.append(
                f"    Возврат {operation.amount} {await asset_to_link(operation.asset)} с аккаунта {address_id_to_link(operation.from_.account_id)}"
            )
            continue
        if type(operation).__name__ == "LiquidityPoolDeposit":
            data_exist = True
            min_price = operation.min_price.n / operation.min_price.d
            max_price = operation.max_price.n / operation.max_price.d
            result.append(
                f"    LiquidityPoolDeposit {pool_id_to_link(operation.liquidity_pool_id)} пополнение {operation.max_amount_a}/{operation.max_amount_b} ограничения цены {min_price}/{max_price}"
            )
            pool_data = await get_pool_data(operation.liquidity_pool_id)
            lp_asset = pool_data.get("LiquidityPoolAsset")
            if isinstance(lp_asset, LiquidityPoolAsset):
                source_account_sim = simulated_ledger.get_account(op_source_id)
                assets_to_check = [
                    (lp_asset.asset_a, float(operation.max_amount_a)),
                    (lp_asset.asset_b, float(operation.max_amount_b)),
                ]
                for asset, required_amount in assets_to_check:
                    if op_source_id == asset.issuer:
                        continue
                    if not asset.is_native():
                        has_trustline = any(
                            b.get("asset_code") == asset.code
                            and b.get("asset_issuer") == asset.issuer
                            for b in source_account_sim.get("balances", [])
                        )
                        if not has_trustline:
                            result.append(
                                issue(
                                    "red",
                                    "missing_trustline",
                                    f"Error: Trustline for {asset.code} not found on source account.",
                                )
                            )
                    source_sum = 0.0
                    for b in source_account_sim.get("balances", []):
                        if asset.is_native() and b.get("asset_type") == "native":
                            source_sum = float(b.get("balance", 0))
                            break
                        if (
                            not asset.is_native()
                            and b.get("asset_code") == asset.code
                            and b.get("asset_issuer") == asset.issuer
                        ):
                            source_sum = float(b.get("balance", 0))
                            break
                    if source_sum < required_amount:
                        if analysis is not None:
                            issue(
                                "red",
                                "insufficient_deposit",
                                f"Insufficient {asset.code} for deposit",
                            )
                        result.append(
                            f'<div style="color: red;">Error: Not enough balance ({source_sum}) to deposit '
                            f"{required_amount} {await asset_to_link(asset)}.</div>"
                        )
                for asset, required_amount in assets_to_check:
                    if op_source_id == asset.issuer:
                        continue
                    simulated_ledger.update_balance(
                        op_source_id, asset, -required_amount
                    )
            continue
        if type(operation).__name__ == "LiquidityPoolWithdraw":
            data_exist = True
            result.append(
                f"    LiquidityPoolWithdraw {pool_id_to_link(operation.liquidity_pool_id)} вывод {operation.amount} минимум {operation.min_amount_a}/{operation.min_amount_b} "
            )
            pool_data = await get_pool_data(operation.liquidity_pool_id)
            lp_asset = pool_data.get("LiquidityPoolAsset")
            if isinstance(lp_asset, LiquidityPoolAsset):
                simulated_ledger.update_balance(
                    op_source_id, lp_asset.asset_a, float(operation.min_amount_a)
                )
                simulated_ledger.update_balance(
                    op_source_id, lp_asset.asset_b, float(operation.min_amount_b)
                )
            continue
        if type(operation).__name__ == "InvokeHostFunction":
            data_exist = True
            result.append("    InvokeHostFunction Details:")
            # Get detailed function info
            hf_details = await decode_invoke_host_function(operation)
            result.extend(hf_details)
            continue

        if type(operation).__name__ in [
            "PathPaymentStrictSend",
            "ManageBuyOffer",
            "ManageSellOffer",
            "AccountMerge",
            "PathPaymentStrictReceive",
            "ClaimClaimableBalance",
            "CreateAccount",
            "CreateClaimableBalance",
            "ChangeTrust",
            "SetOptions",
            "Payment",
            "ManageData",
            "BeginSponsoringFutureReserves",
            "EndSponsoringFutureReserves",
            "Clawback",
            "CreatePassiveSellOffer",
        ]:
            continue

        data_exist = True
        result.append("Прости хозяин, не понимаю")
        print("bad xdr", idx, operation)
    if data_exist:
        result = [item for item in result if item != ""]
        return result
    else:
        return []


def decode_data_value(data_value: str):
    try:
        base64_message = data_value
        base64_bytes = base64_message.encode("utf-8")
        message_bytes = base64.b64decode(base64_bytes)
        message = message_bytes.decode("utf-8")
        return message
    except Exception as ex:
        logger.info(f"decode_data_value error: {ex}")
        return "decode error"


def construct_payload(data):
    # prefix 4 to denote application-based signing using 36 bytes
    prefix_selector_bytes = bytes([0] * 35) + bytes([4])

    # standardized namespace prefix for this signing use case
    prefix = "stellar.sep.7 - URI Scheme"

    # variable number of bytes for the prefix + data
    uri_with_prefix_bytes = (prefix + data).encode()

    result = prefix_selector_bytes + uri_with_prefix_bytes
    return result


def uri_sign(data, stellar_private_key):
    # construct the payload
    payload_bytes = construct_payload(data)

    # sign the data
    kp = Keypair.from_secret(stellar_private_key)
    signature_bytes = kp.sign(payload_bytes)

    # encode the signature as base64
    base64_signature = base64.b64encode(signature_bytes).decode()
    # print("base64 signature:", base64_signature)

    # url-encode it
    from urllib.parse import quote

    url_encoded_base64_signature = quote(base64_signature)
    return url_encoded_base64_signature


def update_memo_in_xdr(xdr: str, new_memo: str) -> str:
    try:
        transaction = TransactionEnvelope.from_xdr(
            xdr, Network.PUBLIC_NETWORK_PASSPHRASE
        )
        transaction.transaction.memo = TextMemo(new_memo)
        return transaction.to_xdr()
    except Exception as e:
        raise Exception(f"Error updating memo: {str(e)}")


def is_valid_base64(s):
    try:
        base64.b64decode(s)
        return True
    except Exception:
        return False
