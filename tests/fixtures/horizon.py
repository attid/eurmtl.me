"""
Fixtures for the local Stellar Horizon test server (emulator on 127.0.0.1).
"""

import asyncio
import socket
import random
import pytest
import pytest_asyncio
from aiohttp import web
from .constants import (
    HORIZON_PORT_START,
    HORIZON_PORT_END,
    HORIZON_PORT_RETRIES,
    TEST_FUNDED_ACCOUNT,
)
from other.config_reader import config


def get_free_port(
    start_port=HORIZON_PORT_START,
    end_port=HORIZON_PORT_END,
    retries=HORIZON_PORT_RETRIES,
):
    """Find a free port for testing."""
    for _ in range(retries):
        port = random.randint(start_port, end_port)
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind(("127.0.0.1", port))
            sock.close()
            return port
        except OSError:
            continue
    raise RuntimeError(f"Could not find a free port in range {start_port}-{end_port}")


@pytest.fixture(scope="function")
def horizon_server_config():
    """Configuration for horizon test server."""
    port = get_free_port()
    return {"host": "localhost", "port": port, "url": f"http://localhost:{port}"}


class HorizonTestServerState:
    """State of the local Horizon test server."""

    def __init__(self):
        self.requests = []
        self.accounts = {}
        self.not_found_accounts = set()
        # POST /transactions: ответы по сценарию, по порядку. Каждый шаг —
        # {"delay": секунды, "status": код, "body": dict}; delay дольше
        # клиентского таймаута имитирует молчащий Horizon (EURMTL_ME-25).
        self.submit_script = []
        self.submit_calls = []  # XDR, принятые POST /transactions, по порядку
        self.transactions = {}  # hash -> ресурс транзакции (леджер)

    def set_transaction(
        self, tx_hash: str, successful: bool = True, visible_after_submits: int = 0
    ):
        """Транзакция в леджере двойника: GET /transactions/{hash} отдаёт её,
        когда POST /transactions уже принимал её visible_after_submits раз
        (0 — сразу; так имитируется «появилась в леджере к повторной отправке»)."""
        self.transactions[tx_hash] = {
            "id": tx_hash,
            "hash": tx_hash,
            "successful": successful,
            "ledger": 12345,
            "operation_count": 1,
            "visible_after_submits": visible_after_submits,
        }

    def set_account(self, account_id: str, balances=None, sequence="123456789"):
        """Configure account data served by the test server."""
        self.not_found_accounts.discard(account_id)
        self.accounts[account_id] = {
            "id": account_id,
            "account_id": account_id,
            "sequence": sequence,
            "balances": balances
            or [{"asset_type": "native", "balance": "100.0000000"}],
            "signers": [{"key": account_id, "weight": 1, "type": "ed25519_public_key"}],
            "thresholds": {"low_threshold": 0, "med_threshold": 0, "high_threshold": 0},
            "flags": {
                "auth_required": False,
                "auth_revocable": False,
                "auth_immutable": False,
            },
            "paging_token": account_id,
        }


@pytest_asyncio.fixture
async def horizon_test_server(horizon_server_config):
    """
    Starts a local Horizon test server: real client code talks to it over 127.0.0.1.

    На время теста `config.horizon_url` указывает на этот сервер: код, читающий
    адрес Horizon из настройки, ходит сюда, а не в сеть. Меняется только адрес
    запроса — клиент, SDK и разбор ответа настоящие.

    Usage:
        async def test_something(horizon_test_server):
            horizon_test_server.set_account("GABC...", balances=[...])
            # ... test code ...
    """
    routes = web.RouteTableDef()
    state = HorizonTestServerState()

    # Default funded account for tests
    state.set_account(TEST_FUNDED_ACCOUNT)

    @routes.get("/accounts/{account_id}")
    async def get_account(request):
        account_id = request.match_info["account_id"]
        state.requests.append(
            {"endpoint": "accounts", "method": "GET", "account_id": account_id}
        )

        if account_id in state.not_found_accounts:
            return web.json_response(
                {
                    "status": 404,
                    "title": "Resource Missing",
                    "detail": "Account not found",
                },
                status=404,
            )

        if account_id in state.accounts:
            return web.json_response(state.accounts[account_id])

        # Default reply for unknown accounts so tests that expect success keep working
        return web.json_response(
            {
                "id": account_id,
                "account_id": account_id,
                "sequence": "123456789",
                "balances": [{"asset_type": "native", "balance": "100.0000000"}],
                "signers": [
                    {"key": account_id, "weight": 1, "type": "ed25519_public_key"}
                ],
                "thresholds": {
                    "low_threshold": 0,
                    "med_threshold": 0,
                    "high_threshold": 0,
                },
                "flags": {},
                "paging_token": account_id,
            }
        )

    @routes.get("/")
    async def root(request):
        return web.json_response(
            {
                "horizon_version": "mock",
                "core_version": "mock",
                "network_passphrase": "Test SDF Network ; September 2015",
            }
        )

    @routes.post("/transactions")
    async def submit_transaction(request):
        form = await request.post()
        state.submit_calls.append(form.get("tx"))
        step = (
            state.submit_script.pop(0)
            if state.submit_script
            else {
                "status": 400,
                "body": {
                    "title": "Script exhausted",
                    "extras": {"result_codes": {"transaction": "tx_script_exhausted"}},
                },
            }
        )
        if step.get("delay"):
            await asyncio.sleep(step["delay"])
        return web.json_response(step.get("body", {}), status=step.get("status", 200))

    @routes.get("/transactions/{tx_hash}")
    async def get_transaction(request):
        tx_hash = request.match_info["tx_hash"]
        transaction = state.transactions.get(tx_hash)
        if (
            transaction
            and len(state.submit_calls) >= transaction["visible_after_submits"]
        ):
            return web.json_response(transaction)
        return web.json_response(
            {"status": 404, "title": "Resource Missing", "detail": "Not found"},
            status=404,
        )

    app = web.Application()
    app.add_routes(routes)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(
        runner, horizon_server_config["host"], horizon_server_config["port"]
    )
    await site.start()

    saved_horizon_url = config.horizon_url
    config.horizon_url = horizon_server_config["url"]
    try:
        yield state
    finally:
        config.horizon_url = saved_horizon_url
        await runner.cleanup()
