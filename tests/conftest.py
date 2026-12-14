"""
Pytest configuration and shared fixtures.

This file imports all fixtures from the fixtures package.
For better organization, fixtures are split into separate modules:
- fixtures/constants.py: Test constants
- fixtures/app.py: Quart application fixtures
- fixtures/horizon.py: local Horizon test server (emulator on 127.0.0.1)
- fixtures/database.py: SQLite in-memory database fixtures
- fixtures/d2_stand.py: Grist double of the D2 dev stand over real HTTP

All fixtures are available to tests automatically via pytest's fixture discovery.
"""

# Import all fixture modules to make them available to tests
from tests.fixtures.app import app, client
from tests.fixtures.database import (
    async_engine,
    db_session,
    db_pool,
    seed_signers,
    seed_transactions,
    seed_signatures,
    seed_alerts,
)
from tests.fixtures.horizon import (
    horizon_server_config,
    horizon_test_server,
    HorizonTestServerState,
    get_free_port,
)
from tests.fixtures.d2_stand import D2Stand, d2_stand

# Make fixtures available at module level
__all__ = [
    "app",
    "client",
    "async_engine",
    "db_session",
    "db_pool",
    "seed_signers",
    "seed_transactions",
    "seed_signatures",
    "seed_alerts",
    "horizon_server_config",
    "horizon_test_server",
    "HorizonTestServerState",
    "get_free_port",
    "D2Stand",
    "d2_stand",
]
