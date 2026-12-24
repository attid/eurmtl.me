"""
Отправка подписанной транзакции в Horizon и разбор результата.

Таймаут клиента не означает «не отправлено»: Horizon может принять
транзакцию, но не успеть ответить за отведённое время (тяжёлая транзакция,
перегрузка) — EURMTL_ME-25: транзакция прошла, а сайт показал ошибку.
Поэтому после таймаута статус выясняется по hash, а если транзакции в
леджере ещё нет, тот же XDR отправляется повторно (новую транзакцию это
не создаст). Итог определяется по данным ответа (`successful`,
`extras.result_codes`), а не только по коду ответа.
"""

from dataclasses import dataclass, field
from typing import Optional

from loguru import logger
from stellar_sdk import TransactionEnvelope

from other.config_reader import config
from other.web_tools import WebResponse, http_session_manager

# Horizon обычно отвечает за секунду; 30 с — редкий потолок для тяжёлой
# транзакции или перегруженного Horizon (10 с по умолчанию не хватило).
SUBMIT_TIMEOUT_SECONDS = 30.0
STATUS_TIMEOUT_SECONDS = 10.0

# Код, которым other/web_tools.py отмечает собственный таймаут клиента.
CLIENT_TIMEOUT_STATUS = 408

# Состояния отправки.
SENT = "sent"  # Horizon принял (или транзакция уже в леджере); см. successful
FAILED = "failed"  # не отправлена / отклонена / ошибка сети; см. reason
UNKNOWN = "unknown"  # отправлена, подтверждения за отведённое время нет


@dataclass(frozen=True)
class SubmitTimeouts:
    """Таймауты запросов в секундах: POST отправки и GET статуса по hash."""

    post: float = SUBMIT_TIMEOUT_SECONDS
    status: float = STATUS_TIMEOUT_SECONDS


@dataclass
class TransactionSubmitResult:
    state: str  # SENT / FAILED / UNKNOWN
    tx_hash: str  # hex, считается локально из envelope
    successful: Optional[bool] = None  # None — неизвестно
    reason: str = ""  # коды результата / текст ошибки для FAILED и UNKNOWN
    failed_operations: list[int] = field(
        default_factory=list
    )  # индексы операций без op_success
    submitted: bool = False  # дошла до сети (есть в леджере, даже если не выполнилась)


def _result_codes(data) -> dict:
    if isinstance(data, dict):
        return (data.get("extras") or {}).get("result_codes") or {}
    return {}


def _failed_operations(result_codes: dict) -> list[int]:
    return [
        i
        for i, result in enumerate(result_codes.get("operations", []))
        if result != "op_success"
    ]


def _format_codes(result_codes: dict) -> str:
    parts = [result_codes.get("transaction", "")]
    parts.extend(
        f"operation {i}: {result}"
        for i, result in enumerate(result_codes.get("operations", []))
        if result != "op_success"
    )
    return "; ".join(part for part in parts if part)


def _result_from_transaction(tx_hash: str, data: dict) -> TransactionSubmitResult:
    """Ресурс транзакции (ответ на отправку или из леджера)."""
    return TransactionSubmitResult(
        state=SENT,
        tx_hash=tx_hash,
        successful=bool(data["successful"]),
        failed_operations=_failed_operations(_result_codes(data)),
        submitted=True,
    )


def interpret_submit_response(
    tx_hash: str, response: WebResponse
) -> TransactionSubmitResult:
    """Разбор ответа Horizon на отправку: по данным ответа, не только по коду."""
    data = response.data
    if not isinstance(data, dict):
        return TransactionSubmitResult(
            state=FAILED,
            tx_hash=tx_hash,
            reason=f"unexpected response from Horizon (status {response.status})",
        )
    if "hash" in data and "successful" in data:
        return _result_from_transaction(tx_hash, data)
    result_codes = _result_codes(data)
    if result_codes:
        # transaction_failed — транзакция попала в леджер невыполненной
        # (комиссия списана); прочие коды (tx_bad_seq, tx_no_source_account…)
        # — сеть её не приняла.
        return TransactionSubmitResult(
            state=FAILED,
            tx_hash=tx_hash,
            reason=_format_codes(result_codes),
            failed_operations=_failed_operations(result_codes),
            submitted=result_codes.get("transaction") == "tx_failed",
        )
    reason = data.get("title") or data.get("detail") or f"HTTP {response.status}"
    return TransactionSubmitResult(state=FAILED, tx_hash=tx_hash, reason=reason)


async def _post_xdr(url: str, xdr: str, timeout: float) -> WebResponse:
    return await http_session_manager.get_web_request(
        "POST", url, data={"tx": xdr}, timeout=timeout
    )


async def _fetch_transaction(
    tx_hash: str, horizon_url: str, timeout: float
) -> Optional[dict]:
    """Ресурс транзакции из Horizon или None, если её нет / ответ не получен."""
    try:
        response = await http_session_manager.get_web_request(
            "GET",
            f"{horizon_url}/transactions/{tx_hash}",
            return_type="json",
            timeout=timeout,
        )
    except Exception as e:
        logger.warning(f"Transaction status check {tx_hash} failed: {e}")
        return None
    if response.status == 200 and isinstance(response.data, dict):
        return response.data
    return None


async def submit_transaction(
    envelope: TransactionEnvelope,
    horizon_url: Optional[str] = None,
    timeouts: Optional[SubmitTimeouts] = None,
) -> TransactionSubmitResult:
    """Отправляет подписанную транзакцию и возвращает её состояние."""
    timeouts = timeouts or SubmitTimeouts()
    horizon_url = (horizon_url or config.horizon_url).rstrip("/")
    tx_hash = envelope.hash_hex()
    xdr = envelope.to_xdr()
    url = f"{horizon_url}/transactions"

    try:
        response = await _post_xdr(url, xdr, timeouts.post)
    except Exception as e:
        logger.exception(f"Transaction submit {tx_hash}: network error")
        return TransactionSubmitResult(state=FAILED, tx_hash=tx_hash, reason=str(e))
    if response.status != CLIENT_TIMEOUT_STATUS:
        return interpret_submit_response(tx_hash, response)

    logger.warning(
        f"Transaction submit {tx_hash}: no Horizon reply within {timeouts.post} s, "
        "checking the ledger"
    )
    found = await _fetch_transaction(tx_hash, horizon_url, timeouts.status)
    if found is not None:
        return _result_from_transaction(tx_hash, found)

    # В леджере ещё нет: могла не дойти — шлём тот же XDR ещё раз.
    try:
        response = await _post_xdr(url, xdr, timeouts.post)
    except Exception as e:
        logger.exception(f"Transaction submit {tx_hash}: second attempt network error")
        return TransactionSubmitResult(
            state=UNKNOWN, tx_hash=tx_hash, reason=f"network error on retry: {e}"
        )
    if response.status == CLIENT_TIMEOUT_STATUS:
        return TransactionSubmitResult(
            state=UNKNOWN,
            tx_hash=tx_hash,
            reason=f"no Horizon reply within {timeouts.post} s twice",
        )
    if (
        response.status == 400
        and _result_codes(response.data).get("transaction") == "tx_bad_seq"
    ):
        # Уже в леджере или настоящий конфликт последовательности — решает леджер.
        found = await _fetch_transaction(tx_hash, horizon_url, timeouts.status)
        if found is not None:
            return _result_from_transaction(tx_hash, found)
    return interpret_submit_response(tx_hash, response)
