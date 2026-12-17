import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Optional, List, Dict, Any, Tuple, Collection

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import ColumnElement, or_, select, update

from stellar_sdk import DecoratedSignature, Keypair, Network, TransactionEnvelope
from stellar_sdk.exceptions import BadSignatureError
from stellar_sdk.xdr import DecoratedSignature as DecoratedSignatureXdr
from stellar_sdk.sep import stellar_uri

from db.sql_models import Transactions, Signers, Signatures, Alerts
from infrastructure.repositories.transaction_repository import TransactionRepository
from other.grist_tools import get_secretaries, load_users_from_grist
from other.grist_cache import grist_cache
from other.config_reader import config
from other.telegram_tools import skynet_bot
from other.cache_tools import async_cache_with_ttl
from services.stellar_client import (
    update_transaction_sources,
    check_publish_state,
)

logger = logging.getLogger(__name__)

# Ссылка на Sign Tools в тексте чтения: полный хеш или 32-символьный uuid транзакции.
SIGN_TOOLS_LINK = re.compile(r"sign_tools/([0-9a-f]{64}|[0-9a-f]{32})", re.IGNORECASE)


@dataclass(frozen=True)
class ListedTransaction:
    hash: str
    description: str
    add_dt: datetime
    state: int
    source_account: str | None
    signature_count: int
    weights: list[tuple[str, int, int]]
    my_signature: Dict[str, Any] | None = None


def _account_signers(
    sources: str | None, signed: set[str]
) -> list[tuple[str, int, int, list[tuple[str, int, bool]]]]:
    """(source, threshold, has_votes, [(public_key, weight, signed)]) из снимка подписантов."""
    if not sources:
        return []
    try:
        return [
            (
                address,
                int(data["threshold"]),
                sum(
                    int(signer[1]) for signer in data["signers"] if signer[0] in signed
                ),
                [
                    (signer[0], int(signer[1]), signer[0] in signed)
                    for signer in data["signers"]
                ],
            )
            for address, data in json.loads(sources).items()
        ]
    except (ValueError, TypeError, KeyError, IndexError, AttributeError):
        # Older transactions may not have a usable signer snapshot.
        return []


def _needed_weight(threshold: int) -> int:
    """Вес, который нужен от аккаунта: порог, но не меньше 1 — при пороге 0 сеть
    без подписи аккаунта отвечает tx_bad_auth (решение владельца 2026-12-17)."""
    return max(int(threshold), 1)


def signature_status(
    my_keys: set[str],
    accounts: list[tuple[str, int, int, list[tuple[str, int, bool]]]],
) -> Dict[str, Any]:
    """Мой статус в транзакции по ключам my_keys.

    accounts — (source, threshold, has_votes, [(public_key, weight, signed)]).
    """
    keys: Dict[str, Dict[str, Any]] = {}
    for _, threshold, has_votes, signers in accounts:
        for public_key, weight, signed in signers:
            if public_key not in my_keys or weight <= 0:
                continue
            key = keys.setdefault(
                public_key, {"weight": weight, "signed": signed, "wanted": False}
            )
            key["wanted"] = key["wanted"] or (
                not signed and has_votes < _needed_weight(threshold)
            )

    waiting = sorted(
        public_key
        for public_key, key in keys.items()
        if not key["signed"] and key["wanted"]
    )
    if waiting:
        status = "pending"
    elif keys and all(key["signed"] for key in keys.values()):
        status = "signed"
    elif keys:
        status = "optional"
    else:
        status = "not_signer"
    return {
        "status": status,
        "weight": sum(key["weight"] for key in keys.values()),
        "keys_total": len(keys),
        "keys_signed": sum(key["signed"] for key in keys.values()),
        "waiting": [(public_key, keys[public_key]["weight"]) for public_key in waiting],
    }


def _is_user(value: Any, user_id: int) -> bool:
    """telegram_id из Grist или tg_id из t_signers принадлежит пользователю."""
    try:
        return int(value) == int(user_id)
    except (TypeError, ValueError):
        return False


def _hash_or_uuid_in(keys: Collection[str]) -> ColumnElement[bool]:
    """Условие «хеш или uuid транзакции среди keys» для поиска по ссылкам Sign Tools.

    Firebird приводит параметр к длине колонки: ключ длины 64 уходит только
    в hash IN, длины 32 — только в uuid IN (хеш в VARCHAR(32) — string right
    truncation), пустая ветка не собирается; ключи прочих длин идут в обе ветки.
    keys непустой.
    """
    hashes = [key for key in keys if len(key) != 32]
    uuids = [key for key in keys if len(key) != 64]
    conditions = []
    if hashes:
        conditions.append(Transactions.hash.in_(hashes))
    if uuids:
        conditions.append(Transactions.uuid.in_(uuids))
    return or_(*conditions)


class TransactionService:
    def __init__(self, session: AsyncSession):
        self.session = session
        self.repo = TransactionRepository(session)

    async def get_transaction_by_hash(self, tr_hash: str) -> Optional[Transactions]:
        if len(tr_hash) == 64:
            return await self.repo.get_by_hash(tr_hash)
        else:
            return await self.repo.get_by_uuid(tr_hash)

    async def link_reading_transactions(self, reading_uuid: str, body: str) -> set[str]:
        """Привязывает транзакции к чтению D2 по ссылкам sign_tools в его тексте.

        Новые ссылки привязываются (в том числе перевязываются с прошлого чтения),
        пропавшие из текста отвязываются, остальные не трогаются.
        """
        keys = set(SIGN_TOOLS_LINK.findall(body or ""))
        rows = (
            await self.session.execute(
                select(Transactions.hash).where(_hash_or_uuid_in(keys))
            )
            if keys
            else []
        )
        hashes = {row.hash for row in rows}
        gone = update(Transactions).where(Transactions.d2_uuid == reading_uuid)
        if hashes:
            gone = gone.where(Transactions.hash.not_in(hashes))
        await self.session.execute(gone.values(d2_uuid=None))
        if hashes:
            await self.session.execute(
                update(Transactions)
                .where(Transactions.hash.in_(hashes))
                .where(
                    or_(
                        Transactions.d2_uuid.is_(None),
                        Transactions.d2_uuid != reading_uuid,
                    )
                )
                .values(d2_uuid=reading_uuid)
            )
        await self.session.commit()
        return hashes

    async def reading_transactions(
        self, reading_uuids: list[str], user_id: int = 0
    ) -> Dict[str, list[Dict[str, Any]]]:
        """Транзакции чтений D2 по привязке d2_uuid: вес по счетам, готовность, мой статус.

        Возвращает {reading_uuid: [{hash, description, state, weights, reached, ready,
        my_signature}]}. Готова — все счета набрали порог и транзакция не отправлена.
        """
        reading_uuids = [uuid for uuid in reading_uuids if uuid]
        if not reading_uuids:
            return {}
        rows = (
            await self.session.execute(
                select(
                    Transactions.hash,
                    Transactions.description,
                    Transactions.state,
                    Transactions.json,
                    Transactions.uuid,
                    Transactions.d2_uuid,
                )
                .where(Transactions.d2_uuid.in_(reading_uuids))
                .order_by(Transactions.add_dt, Transactions.hash)
            )
        ).all()
        result: Dict[str, list[Dict[str, Any]]] = {}
        for status in await self._transaction_statuses(rows, user_id):
            result.setdefault(status["d2_uuid"], []).append(status)
        return result

    async def transactions_by_keys(self, keys: list[str]) -> Dict[str, Dict[str, Any]]:
        """Статусы транзакций по хешу или uuid — оба написания ключа указывают
        на один статус (пометки в тексте чтения)."""
        keys = list(dict.fromkeys(key for key in keys if key))
        if not keys:
            return {}
        rows = (
            await self.session.execute(
                select(
                    Transactions.hash,
                    Transactions.description,
                    Transactions.state,
                    Transactions.json,
                    Transactions.uuid,
                ).where(_hash_or_uuid_in(keys))
            )
        ).all()
        statuses: Dict[str, Dict[str, Any]] = {}
        for status in await self._transaction_statuses(rows, 0):
            statuses[status["hash"]] = status
            if status["uuid"]:
                statuses[status["uuid"]] = status
        return statuses

    async def _transaction_statuses(self, rows, user_id: int) -> list[Dict[str, Any]]:
        """Вес по счетам, готовность и персональный статус для строк транзакций."""
        rows = list(rows)
        signed = await self.repo.visible_signers_for_page([row.hash for row in rows])
        my_keys = await self.my_signer_keys(user_id)
        result = []
        for row in rows:
            accounts = _account_signers(row.json, signed.get(row.hash, set()))
            done = row.state in (2, 3, 10)
            reached = sum(
                1
                for _, threshold, has_votes, _ in accounts
                if has_votes >= _needed_weight(threshold)
            )
            result.append(
                {
                    "hash": row.hash,
                    "uuid": getattr(row, "uuid", ""),
                    "d2_uuid": getattr(row, "d2_uuid", None),
                    "description": row.description,
                    "state": row.state,
                    "weights": [
                        (source, has_votes, threshold)
                        for source, threshold, has_votes, _ in accounts
                    ],
                    "reached": reached,
                    "ready": not done and bool(accounts) and reached == len(accounts),
                    "my_signature": (
                        signature_status(my_keys, accounts)
                        if my_keys and not done
                        else None
                    ),
                }
            )
        return result

    async def my_signer_keys(self, user_id: int) -> set[str]:
        """Публичные ключи пользователя: t_signers по tg_id и EURMTL_users по telegram_id."""
        if not user_id or int(user_id) <= 0:
            return set()
        keys = {
            signer.public_key
            for signer in await self.repo.get_signers_by_tg_id(user_id)
        }
        for record in grist_cache.get_table_data("EURMTL_users"):
            if record.get("account_id") and _is_user(
                record.get("telegram_id"), user_id
            ):
                keys.add(record["account_id"])
        return keys

    async def get_transaction_details(
        self, tr_hash: str, user_id: int
    ) -> Dict[str, Any]:
        """
        Prepares all data needed for the transaction details pages.
        """
        transaction = await self.get_transaction_by_hash(tr_hash)
        if transaction is None:
            return None

        # Check privileges (moved from router)
        # Assuming admin_weight logic is simple enough to keep here or move to a helper
        in_sign = await self.check_user_in_sign(tr_hash, user_id, transaction)
        admin_weight = 2 if in_sign else 0

        # Alert status
        alert = False
        if user_id > 0:
            result = await self.session.execute(
                select(Alerts).filter(
                    Alerts.transaction_hash == tr_hash, Alerts.tg_id == user_id
                )
            )
            alert = result.scalars().first()

        try:
            json_transaction = json.loads(transaction.json)
        except Exception:
            # Handle bad JSON
            return {"error": "BAD xdr. Can`t load", "transaction": transaction}

        transaction_env = TransactionEnvelope.from_xdr(
            transaction.body, network_passphrase=Network.PUBLIC_NETWORK_PASSPHRASE
        )
        # До сборки таблицы подписантов: для отправленной транзакции Horizon
        # заодно доставит подписи с цепочки в базу, и счётчик покажет их сразу.
        publish_state = await check_publish_state(transaction.hash)

        # Preload users and database signer/signature data in bulk.
        all_public_keys = [
            signer[0]
            for address in json_transaction
            for signer in json_transaction[address]["signers"]
        ]
        source_accounts = list(json_transaction.keys())
        user_map = await load_users_from_grist(all_public_keys)
        db_signers = await self.repo.get_signers_by_public_keys(all_public_keys)
        signer_map_by_public_key = {signer.public_key: signer for signer in db_signers}
        signature_map_by_public_key = (
            await self.repo.get_visible_signatures_by_public_key(
                transaction.hash, all_public_keys
            )
        )
        latest_signature_dates = (
            await self.repo.get_latest_signature_dates_by_public_key(all_public_keys)
        )
        latest_source_signature_dates = (
            await self.repo.get_latest_source_signature_dates_by_public_key(
                all_public_keys, source_accounts
            )
        )

        signers_table = []
        bad_signers = []
        signatures_list = []  # For display
        # Мои ключи среди подписантов — то же правило, что в my_signer_keys,
        # но по уже загруженным подписантам, без обратного поиска.
        my_keys = (
            {
                public_key
                for public_key in all_public_keys
                if _is_user(
                    getattr(user_map.get(public_key), "telegram_id", None), user_id
                )
                or _is_user(
                    getattr(signer_map_by_public_key.get(public_key), "tg_id", None),
                    user_id,
                )
            }
            if user_id > 0
            else set()
        )

        # Process signers and thresholds
        for address in json_transaction:
            signers = []
            has_votes = 0

            sorted_signers = sorted(
                json_transaction[address]["signers"], key=lambda x: x[1]
            )

            for signer in sorted_signers:
                public_key = signer[0]
                weight = signer[1]

                signature = signature_map_by_public_key.get(public_key)

                signature_dt = latest_signature_dates.get(public_key)
                signature_source_dt = latest_source_signature_dates.get(
                    (public_key, address)
                )

                user = user_map.get(public_key)
                username = user.username if user else None
                is_current_user = public_key in my_keys

                signature_days_any = (
                    (datetime.now() - signature_dt).days if signature_dt else None
                )
                signature_days_source = (
                    (datetime.now() - signature_source_dt).days
                    if signature_source_dt
                    else None
                )

                if signature:
                    if (
                        has_votes < int(json_transaction[address]["threshold"])
                        or int(json_transaction[address]["threshold"]) == 0
                    ):
                        signature_xdr = DecoratedSignature.from_xdr_object(
                            DecoratedSignatureXdr.from_xdr(signature.signature_xdr)
                        )
                        if signature_xdr not in transaction_env.signatures:
                            transaction_env.signatures.append(signature_xdr)
                    has_votes += weight
                else:
                    bad_signers.append(username)

                if weight > 0:
                    signers.append(
                        [
                            public_key,
                            username,
                            {
                                "source": signature_days_source,
                                "any": signature_days_any,
                            },
                            weight,
                            signature,
                            is_current_user,
                        ]
                    )

            signers.sort(key=lambda k: k[3], reverse=True)
            signers_table.append(
                {
                    "threshold": json_transaction[address]["threshold"],
                    "sources": address,
                    "has_votes": has_votes,
                    "signers": signers,
                }
            )

        # Process signatures for display list
        db_signatures = await self.repo.get_all_signatures_for_transaction(
            transaction.hash
        )

        # Optimized loading for signature users
        signer_ids = [s.signer_id for s in db_signatures if s.signer_id]
        if signer_ids:
            result = await self.session.execute(
                select(Signers).filter(Signers.id.in_(signer_ids))
            )
            all_signers = result.scalars().all()
        else:
            all_signers = []
        signer_map = {s.id: s for s in all_signers}

        sig_public_keys = [s.public_key for s in all_signers]
        sig_user_map = await load_users_from_grist(sig_public_keys)

        for signature in db_signatures:
            signer_instance = signer_map.get(signature.signer_id)
            username = None
            if signer_instance:
                user = sig_user_map.get(signer_instance.public_key)
                if user:
                    username = user.username

            signatures_list.append(
                [
                    signature.id,
                    signature.add_dt,
                    username,
                    signature.signature_xdr,
                    signature.hidden,
                ]
            )

        # Статус моей подписи для залогиненного пользователя
        my_signature = (
            signature_status(
                my_keys,
                [
                    (
                        record["sources"],
                        record["threshold"],
                        record["has_votes"],
                        [
                            (signer[0], signer[3], bool(signer[4]))
                            for signer in record["signers"]
                        ],
                    )
                    for record in signers_table
                ],
            )
            if user_id > 0
            else None
        )

        return {
            "transaction": transaction,
            "tx_description": transaction.description,
            "tx_body": transaction.body,
            "tx_hash": transaction.hash,
            "uuid": transaction.uuid,
            "user_id": user_id,
            "bad_signers": set(bad_signers),
            "signatures": signatures_list,
            "signers_table": signers_table,
            "my_signature": my_signature,
            "alert": alert,
            "tx_full": transaction_env.to_xdr(),  # With added signatures
            "admin_weight": admin_weight,
            "publish_state": publish_state,
            "transaction_env": transaction_env,  # Returning object in case we need to modify it further
        }

    async def check_user_in_sign(
        self,
        tr_hash: str,
        user_id: int,
        transaction: Transactions | None = None,
    ) -> bool:
        if not user_id:
            return False

        if int(user_id) in (84131737, 3718221):
            return True

        transaction = transaction or await self.get_transaction_by_hash(tr_hash)
        if (
            transaction
            and transaction.owner_id
            and int(transaction.owner_id) == int(user_id)
        ):
            return True

        secretaries = await get_secretaries()
        if transaction and transaction.source_account in secretaries:
            secretary_users = secretaries[transaction.source_account]
            if any(int(user_id) == int(user) for user in secretary_users):
                return True

        address = await self.repo.get_signer_by_tg_id(user_id)
        if address is None:
            return False

        signature = await self.repo.get_signature(tr_hash, address.id)
        return bool(signature)

    async def update_signature_visibility(self, signature_id: int, hide: bool):
        result = await self.session.execute(
            select(Signatures).filter(Signatures.id == signature_id)
        )
        signature_to_update = result.scalars().first()
        if signature_to_update:
            signature_to_update.hidden = 1 if hide else 0
            await self.session.commit()
            return True
        return False

    async def sign_transaction_from_xdr(self, tx_body_xdr: str) -> Dict[str, Any]:
        """
        Parses XDR, extracts signatures, verifies them, and saves to DB.
        Corresponds to `parse_xdr_for_signatures`
        """
        result = {"SUCCESS": False, "MESSAGES": []}

        try:
            tr_full = TransactionEnvelope.from_xdr(
                tx_body_xdr, network_passphrase=Network.PUBLIC_NETWORK_PASSPHRASE
            )
            result["hash"] = tr_full.hash_hex()
        except Exception:
            result["MESSAGES"].append("BAD xdr. Can`t load")
            return result

        transaction = await self.repo.get_by_hash(tr_full.hash_hex())
        if transaction is None:
            result["MESSAGES"].append("Transaction not found")
            return result

        try:
            json_transaction = json.loads(transaction.json)
        except Exception:
            result["MESSAGES"].append("Can`t load json")
            return result

        if len(tr_full.signatures) > 0:
            all_signer_hints = [s.signature_hint.hex() for s in tr_full.signatures]

            # Preload signers by hint
            db_signers_res = await self.session.execute(
                select(Signers).filter(Signers.signature_hint.in_(all_signer_hints))
            )
            all_db_signers = db_signers_res.scalars().all()

            signer_map = {s.signature_hint: s for s in all_db_signers}
            user_map = await load_users_from_grist(
                [s.public_key for s in all_db_signers]
            )

            for signature in tr_full.signatures:
                db_signer = signer_map.get(signature.signature_hint.hex())
                user = user_map.get(db_signer.public_key) if db_signer else None
                username = user.username if user else None

                # Check if already exists
                existing_sig_res = await self.session.execute(
                    select(Signatures).filter(
                        Signatures.transaction_hash == transaction.hash,
                        Signatures.signature_xdr == signature.to_xdr_object().to_xdr(),
                    )
                )
                if existing_sig_res.scalars().first():
                    result["MESSAGES"].append(
                        f"Can`t add {username if db_signer else None}. Already was added."
                    )
                else:
                    # Validate signer is in transaction requirements
                    all_sign = []
                    for record in json_transaction:
                        all_sign.extend(json_transaction[record]["signers"])

                    # Find signer public key matching hint
                    json_signer = list(
                        filter(
                            lambda x: x[2] == signature.signature_hint.hex(), all_sign
                        )
                    )

                    if len(json_signer) == 0:
                        result["MESSAGES"].append(
                            f"Bad signature. {signature.signature_hint.hex()} not found"
                        )
                    else:
                        user_keypair = Keypair.from_public_key(json_signer[0][0])
                        try:
                            user_keypair.verify(
                                data=tr_full.hash(), signature=signature.signature
                            )

                            new_sig = Signatures(
                                signature_xdr=signature.to_xdr_object().to_xdr(),
                                signer_id=db_signer.id if db_signer else None,
                                transaction_hash=transaction.hash,
                            )
                            self.session.add(new_sig)

                            text = f"Added signature from {username}"
                            result["MESSAGES"].append(text)
                            result["SUCCESS"] = True

                            await self.alert_signers_notify(
                                tr_hash=transaction.hash,
                                small_text=text,
                                tx_description=transaction.description,
                            )
                        except BadSignatureError:
                            result["MESSAGES"].append(
                                f"Bad signature. {signature.signature_hint.hex()} not verify"
                            )

            await self.session.commit()
        if transaction.d2_uuid:
            from services.d2_marks import schedule_refresh

            schedule_refresh(transaction.d2_uuid)

        return result

    async def alert_signers_notify(
        self, tr_hash: str, small_text: str, tx_description: str
    ):
        text = (
            f'Transaction <a href="https://eurmtl.me/sign_tools/{tr_hash}">{tx_description}</a> : '
            f"{small_text}."
        )
        result = await self.session.execute(
            select(Alerts).filter(Alerts.transaction_hash == tr_hash)
        )
        alert_query = result.scalars().all()
        for alert in alert_query:
            try:
                await skynet_bot.send_message(
                    chat_id=alert.tg_id,
                    text=text,
                    disable_web_page_preview=True,
                    parse_mode="HTML",
                )
            except Exception as e:
                logger.error(f"Failed to send alert to {alert.tg_id}: {e}")

    async def search_transactions(
        self, filters: Dict[str, Any], limit: int, offset: int
    ) -> list[ListedTransaction]:
        my_keys = await self.my_signer_keys(filters.get("user_id") or 0)
        awaiting = bool(filters.get("awaiting")) and bool(my_keys)
        rows = await self.repo.search_transactions(
            search_text=filters.get("text", ""),
            status=filters.get("status", -1),
            source_account=filters.get("source_account", ""),
            owner_id=filters.get("owner_id"),
            signer_address=filters.get("signer_address", ""),
            offset=None if awaiting else offset,
            limit=None if awaiting else limit,
            awaiting_keys=sorted(my_keys) if awaiting else None,
        )
        signed = await self.repo.visible_signers_for_page([row.hash for row in rows])
        result = []
        for row in rows:
            accounts = _account_signers(row.sources, signed.get(row.hash, set()))
            # Для отправленных и отменённых «ждёт мою подпись» уже не имеет смысла.
            my_signature = (
                signature_status(my_keys, accounts)
                if my_keys and row.state not in (2, 3)
                else None
            )
            if awaiting and (
                my_signature is None or my_signature["status"] != "pending"
            ):
                continue
            result.append(
                ListedTransaction(
                    hash=row.hash,
                    description=row.description,
                    add_dt=row.add_dt,
                    state=row.state,
                    source_account=row.source_account,
                    signature_count=len(signed.get(row.hash, set())),
                    weights=[
                        (address, has_votes, threshold)
                        for address, threshold, has_votes, _ in accounts
                    ],
                    my_signature=my_signature,
                )
            )
        # Кандидаты по ключу отобраны в SQL, точный статус — здесь, поэтому страницы режем тут.
        return result[offset : offset + limit] if awaiting else result

    @async_cache_with_ttl(
        ttl_seconds=7 * 24 * 60 * 60, maxsize=30
    )  # Кеш на неделю с лимитом 30 транзакций
    async def create_transaction_uri(self, tr_hash: str) -> Optional[str]:
        transaction = await self.get_transaction_by_hash(tr_hash)
        if not transaction:
            return None

        transaction_envelope = TransactionEnvelope.from_xdr(
            transaction.body, Network.PUBLIC_NETWORK_PASSPHRASE
        )
        msg = transaction.description[:300] if transaction.description else None

        transaction_uri = stellar_uri.TransactionStellarUri(
            transaction_envelope=transaction_envelope,
            callback="https://eurmtl.me/remote/sep07",
            origin_domain="eurmtl.me",
            message=msg,
        )
        transaction_uri.sign(config.domain_key.get_secret_value())
        return transaction_uri.to_uri()

    async def refresh_transaction(self, tr_hash: str, user_id: int) -> Tuple[bool, str]:
        transaction = await self.get_transaction_by_hash(tr_hash)
        if not transaction:
            return False, "Transaction not exist"

        in_sign = await self.check_user_in_sign(tr_hash, user_id, transaction)
        admin_weight = 2 if in_sign else 0
        is_owner = (
            transaction.owner_id and int(transaction.owner_id) == int(user_id)
            if user_id
            else False
        )

        if admin_weight > 0 or is_owner:
            success = await update_transaction_sources(transaction)
            if success:
                return True, "Информация о подписантах и порогах успешно обновлена!"
            else:
                return False, "Не удалось обновить информацию о подписантах."
        else:
            return False, "У вас нет прав для выполнения этого действия."

    async def add_or_remove_alert(self, tr_hash: str, tg_id: int) -> Dict[str, Any]:
        try:
            result = await self.session.execute(
                select(Alerts).filter(
                    Alerts.transaction_hash == tr_hash, Alerts.tg_id == tg_id
                )
            )
            alert = result.scalars().first()
            if alert is None:
                alert = Alerts(tg_id=tg_id, transaction_hash=tr_hash)
                self.session.add(alert)
                await self.session.commit()
                return {
                    "success": True,
                    "icon": "ti-bell-ringing",
                    "message": "Alert added successfully",
                }
            else:
                await self.session.delete(alert)
                await self.session.commit()
                return {
                    "success": True,
                    "icon": "ti-bell-off",
                    "message": "Alert removed successfully",
                }
        except Exception as e:
            return {"success": False, "message": f"An error occurred: {str(e)}"}

    async def get_pending_transactions_for_signer(
        self, public_key: str
    ) -> List[Dict[str, Any]]:
        signer = await self.repo.get_signer_by_public_key(public_key)
        if not signer:
            return []

        transactions = await self.repo.get_pending_for_signer(signer)

        result_list = []
        for transaction in transactions:
            result_list.append(
                {
                    "hash": transaction.hash,
                    "body": transaction.body,
                    "add_dt": transaction.add_dt.isoformat(),
                    "description": transaction.description,
                }
            )
        return result_list
