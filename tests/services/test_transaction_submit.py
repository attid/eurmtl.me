"""Отправка транзакции в Horizon: разбор ответов и цепочка POST → GET → POST.

Без подмен: разборщик проверяется на реальных WebResponse, цепочка — на
локальном двойнике Horizon (fixtures/horizon.py) с таймаутами 0,2 с, чтобы
тест не ждал продовых 30 с. Транзакции настоящие (TransactionBuilder +
случайный keypair), в сеть ничего не уходит.
"""

import pytest
import pytest_asyncio
from stellar_sdk import (
    Account,
    Asset,
    Keypair,
    Network,
    TransactionBuilder,
    TransactionEnvelope,
)

from other.web_tools import WebResponse, http_session_manager
from services.transaction_submit import (
    FAILED,
    SENT,
    UNKNOWN,
    SubmitTimeouts,
    interpret_submit_response,
    submit_transaction,
)

pytestmark = pytest.mark.core

TX_HASH = "ab" * 32
FAST = SubmitTimeouts(post=0.2, status=0.2)
# Задержка двойника дольше FAST.post: Horizon «молчит», клиент уходит по таймауту.
SLOW_REPLY = {"delay": 0.5, "status": 200, "body": {"successful": True}}
ACCEPTED = {"status": 200, "body": {"hash": TX_HASH, "successful": True}}
LEDGER_TX = {"hash": TX_HASH, "successful": True, "ledger": 12345}
REJECTED = {
    "status": 400,
    "body": {
        "title": "Transaction Failed",
        "extras": {
            "result_codes": {
                "transaction": "tx_failed",
                "operations": ["op_success", "op_underfunded"],
            }
        },
    },
}
BAD_SEQ = {
    "status": 400,
    "body": {
        "title": "Transaction Failed",
        "extras": {"result_codes": {"transaction": "tx_bad_seq"}},
    },
}


def signed_envelope() -> TransactionEnvelope:
    keypair = Keypair.random()
    envelope = (
        TransactionBuilder(
            source_account=Account(keypair.public_key, 123456789),
            network_passphrase=Network.PUBLIC_NETWORK_PASSPHRASE,
            base_fee=100,
        )
        .append_payment_op(
            destination=Keypair.random().public_key,
            asset=Asset.native(),
            amount="1",
        )
        .set_timeout(600)
        .build()
    )
    envelope.sign(keypair)
    return envelope


def ledger_result(tx_hash: str = TX_HASH, successful: bool = True) -> dict:
    return {"hash": tx_hash, "successful": successful}


@pytest_asyncio.fixture(autouse=True)
async def fresh_http_session():
    """http_session_manager держит aiohttp-сессию между вызовами, а loop у
    каждого теста свой: сессию закрываем до и после теста, иначе запрос в
    чужом loop падает с «Event loop is closed»."""
    await http_session_manager.close()
    yield
    await http_session_manager.close()


class TestInterpretSubmitResponse:
    """Разбор ответа Horizon: по данным, не только по коду."""

    def test_accepted_transaction_is_sent(self):
        result = interpret_submit_response(TX_HASH, WebResponse(200, ledger_result()))

        assert (result.state, result.successful, result.submitted) == (
            SENT,
            True,
            True,
        )

    def test_ledger_transaction_that_failed_is_sent_with_failure(self):
        result = interpret_submit_response(
            TX_HASH, WebResponse(200, ledger_result(successful=False))
        )

        assert (result.state, result.successful, result.submitted) == (
            SENT,
            False,
            True,
        )

    def test_transaction_failed_codes_name_failed_operation(self):
        response = WebResponse(400, REJECTED["body"])

        result = interpret_submit_response(TX_HASH, response)

        assert result.state == FAILED
        assert result.reason == "tx_failed; operation 1: op_underfunded"
        assert result.failed_operations == [1]
        assert result.submitted is True

    def test_rejected_transaction_is_not_submitted(self):
        response = WebResponse(
            400,
            {
                "title": "Transaction Failed",
                "extras": {"result_codes": {"transaction": "tx_bad_seq"}},
            },
        )

        result = interpret_submit_response(TX_HASH, response)

        assert (result.state, result.reason, result.submitted) == (
            FAILED,
            "tx_bad_seq",
            False,
        )

    @pytest.mark.parametrize(
        "response, reason_part",
        [
            (WebResponse(408, "Request timed out"), "status 408"),
            (WebResponse(502, "<html>Bad gateway</html>"), "status 502"),
            (
                WebResponse(504, {"title": "Gateway Timeout", "detail": "timeout"}),
                "Gateway Timeout",
            ),
            (WebResponse(400, {"title": "Bad Request", "extras": None}), "Bad Request"),
        ],
    )
    def test_unexpected_reply_is_failed_with_reason(self, response, reason_part):
        result = interpret_submit_response(TX_HASH, response)

        assert result.state == FAILED
        assert reason_part in result.reason
        assert result.submitted is False


class TestSubmitTransaction:
    """Цепочка на двойнике Horizon: таймаут → статус по hash → повторный POST."""

    @pytest.mark.asyncio
    async def test_accepted_on_first_post(
        self, horizon_test_server, horizon_server_config
    ):
        horizon_test_server.submit_script.append(ACCEPTED)
        envelope = signed_envelope()
        horizon_test_server.set_transaction(envelope.hash_hex())

        result = await submit_transaction(envelope, horizon_server_config["url"], FAST)

        assert result.state == SENT and result.successful is True
        assert horizon_test_server.submit_calls == [envelope.to_xdr()]

    @pytest.mark.asyncio
    async def test_timeout_then_found_in_ledger(
        self, horizon_test_server, horizon_server_config
    ):
        horizon_test_server.submit_script.append(SLOW_REPLY)
        envelope = signed_envelope()
        horizon_test_server.set_transaction(envelope.hash_hex())

        result = await submit_transaction(envelope, horizon_server_config["url"], FAST)

        assert result.state == SENT and result.successful is True
        assert len(horizon_test_server.submit_calls) == 1

    @pytest.mark.asyncio
    async def test_timeout_then_not_in_ledger_then_resent(
        self, horizon_test_server, horizon_server_config
    ):
        # В леджере нет ни до, ни после: статус 404, тот же XDR уходит ещё раз
        # и принимается. Вторую транзакцию повторная отправка не создаёт.
        horizon_test_server.submit_script.append(SLOW_REPLY)
        horizon_test_server.submit_script.append(ACCEPTED)
        envelope = signed_envelope()

        result = await submit_transaction(envelope, horizon_server_config["url"], FAST)

        assert result.state == SENT and result.successful is True
        assert horizon_test_server.submit_calls == [envelope.to_xdr()] * 2

    @pytest.mark.asyncio
    async def test_timeout_then_bad_seq_on_resent_then_found_in_ledger(
        self, horizon_test_server, horizon_server_config
    ):
        # Первый POST висит, статуса ещё нет (404); к повторной отправке
        # транзакция уже в леджере — Horizon отвечает tx_bad_seq, и леджер
        # решает: это «уже отправлена», а не конфликт последовательности.
        horizon_test_server.submit_script.append(SLOW_REPLY)
        horizon_test_server.submit_script.append(BAD_SEQ)
        envelope = signed_envelope()
        horizon_test_server.set_transaction(
            envelope.hash_hex(), visible_after_submits=2
        )

        result = await submit_transaction(envelope, horizon_server_config["url"], FAST)

        assert result.state == SENT and result.successful is True
        assert len(horizon_test_server.submit_calls) == 2

    @pytest.mark.asyncio
    async def test_rejected_reply_is_failed(
        self, horizon_test_server, horizon_server_config
    ):
        horizon_test_server.submit_script.append(REJECTED)
        envelope = signed_envelope()

        result = await submit_transaction(envelope, horizon_server_config["url"], FAST)

        assert result.state == FAILED
        assert result.failed_operations == [1]
        assert result.reason == "tx_failed; operation 1: op_underfunded"
        assert len(horizon_test_server.submit_calls) == 1

    @pytest.mark.asyncio
    async def test_two_timeouts_are_unknown_with_hash(
        self, horizon_test_server, horizon_server_config
    ):
        horizon_test_server.submit_script.append(SLOW_REPLY)
        horizon_test_server.submit_script.append(SLOW_REPLY)
        envelope = signed_envelope()

        result = await submit_transaction(envelope, horizon_server_config["url"], FAST)

        assert result.state == UNKNOWN
        assert result.tx_hash == envelope.hash_hex()
        assert "twice" in result.reason
        assert len(horizon_test_server.submit_calls) == 2

    @pytest.mark.asyncio
    async def test_unreachable_horizon_is_failed(self):
        envelope = signed_envelope()

        result = await submit_transaction(envelope, "http://127.0.0.1:1", FAST)

        assert result.state == FAILED
        assert result.tx_hash == envelope.hash_hex()
        assert result.reason
