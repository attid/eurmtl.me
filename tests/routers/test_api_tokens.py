"""API-токены: несколько на человека, привязка к орге, отзыв по одному, /token.

Видимость орг для страницы — реальный путь тест-режима (подписанты из
grist_cache, секретари из _secretaries_by_account); транспорт Grist подменён
теми же патчами, что в test_mcp.py (разрешение владельца 2026-12-27):
пользователь — подписант всех орг с адресом и не секретарь, поэтому TFM
(без адреса, видна только секретарям) ему недоступна.
"""

import hashlib
import re
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select

from db.sql_models import ApiToken
from routers.token import (
    create_token,
    hash_token,
    parse_orgs,
    revoke_token,
    scope_allows,
)

TEST_USERDATA = {"id": 1837984392, "username": "itolstov"}
PFM_ADDRESS = "GACKTN5DAZGWXRWB2WLM6OPBDHAMT6SJNGLJZPQMEZBUR4JUGBX2UK7V"


@pytest.fixture(autouse=True)
def _visible_orgs():
    """Кеши видимости чистим между тестами (TTL 5 минут); транспорт Grist
    подменён на всё время теста."""
    from other.grist_tools import org_signers_cache
    from routers.decision import secretary_ids_cache

    org_signers_cache.cache.clear()
    secretary_ids_cache.cache.clear()
    signer = patch(
        "other.grist_cache.grist_cache.find_by_index",
        return_value={
            "telegram_id": TEST_USERDATA["id"],
            "account_id": PFM_ADDRESS,
            "username": "itolstov",
        },
    )
    secretaries = patch(
        "routers.decision._secretaries_by_account",
        new=AsyncMock(return_value={}),
    )
    with signer, secretaries:
        yield
    org_signers_cache.cache.clear()
    secretary_ids_cache.cache.clear()


async def _active_tokens(db_pool, tg_id):
    async with db_pool() as session:
        result = await session.execute(
            select(ApiToken).filter(
                ApiToken.tg_id == tg_id, ApiToken.revoked_at.is_(None)
            )
        )
        return result.scalars().all()


async def _all_tokens(db_pool, tg_id):
    async with db_pool() as session:
        result = await session.execute(select(ApiToken).filter(ApiToken.tg_id == tg_id))
        return result.scalars().all()


async def _login(client):
    async with client.session_transaction() as session:
        session["userdata"] = TEST_USERDATA
        session["user_id"] = TEST_USERDATA["id"]


@pytest.mark.asyncio
async def test_create_token_stores_hash_not_raw(db_pool):
    async with db_pool() as session:
        raw = await create_token(session, TEST_USERDATA["id"], "itolstov", "d2")
    assert len(raw) == 32 and all(c in "0123456789abcdef" for c in raw)  # 32 hex
    tokens = await _all_tokens(db_pool, TEST_USERDATA["id"])
    assert len(tokens) == 1
    assert tokens[0].token_hash == hashlib.sha256(raw.encode()).hexdigest()
    assert tokens[0].revoked_at is None
    assert tokens[0].username == "itolstov"


@pytest.mark.asyncio
async def test_several_tokens_stay_active(db_pool):
    """Несколько токенов на человека (решение 2026-12-27): новый не отзывает старый."""
    async with db_pool() as session:
        raw1 = await create_token(session, TEST_USERDATA["id"], "itolstov", "d2")
        raw2 = await create_token(session, TEST_USERDATA["id"], "itolstov", "d2")
    active = await _active_tokens(db_pool, TEST_USERDATA["id"])
    assert {t.token_hash for t in active} == {hash_token(raw1), hash_token(raw2)}


@pytest.mark.asyncio
async def test_create_token_stores_label_and_orgs(db_pool):
    """Метка и привязка сохраняются; без привязки — NULL = все видимые орги."""
    async with db_pool() as session:
        await create_token(
            session,
            TEST_USERDATA["id"],
            "itolstov",
            "d2",
            label="бот USDM",
            orgs="USDMM",
        )
        await create_token(session, TEST_USERDATA["id"], "itolstov", "d2")
    bound, plain = await _all_tokens(db_pool, TEST_USERDATA["id"])
    assert (bound.label, bound.orgs) == ("бот USDM", "USDMM")
    assert (plain.label, plain.orgs) == (None, None)


@pytest.mark.asyncio
async def test_parse_orgs():
    assert parse_orgs("USDM, TFM") == {"USDM", "TFM"}
    assert parse_orgs("") == set() and parse_orgs(None) == set()


@pytest.mark.asyncio
async def test_revoke_token_revokes_only_own_one(db_pool):
    async with db_pool() as session:
        raw1 = await create_token(session, TEST_USERDATA["id"], "itolstov", "d2")
        raw2 = await create_token(session, TEST_USERDATA["id"], "itolstov", "d2")
        other_raw = await create_token(session, 42, "other", "d2")
        assert await revoke_token(session, TEST_USERDATA["id"], hash_token(raw1))
        assert not await revoke_token(session, TEST_USERDATA["id"], hash_token(raw1))
        assert not await revoke_token(session, 7, hash_token(raw2))  # чужой tg_id
        assert not await revoke_token(session, TEST_USERDATA["id"], "0" * 64)
        await session.commit()
    assert [
        t.token_hash for t in await _active_tokens(db_pool, TEST_USERDATA["id"])
    ] == [hash_token(raw2)]
    assert [t.token_hash for t in await _active_tokens(db_pool, 42)] == [
        hash_token(other_raw)
    ]


@pytest.mark.asyncio
async def test_scope_allows_granules():
    assert scope_allows("d2", "d2")
    assert not scope_allows("d2", "d2_publish")
    assert scope_allows("d2,d2_publish", "d2_publish")
    assert not scope_allows("", "d2")


@pytest.mark.asyncio
async def test_token_page_requires_login(client):
    response = await client.get("/token")
    assert response.status_code == 302


@pytest.mark.asyncio
async def test_token_page_lists_only_visible_orgs(client):
    """Select орги — только видимые пользователю: TFM без адреса не показывается."""
    await _login(client)
    response = await client.get("/token")
    html = await response.get_data(as_text=True)
    assert 'value="PFM"' in html and 'value="GORA"' in html
    assert 'value="TFM"' not in html


@pytest.mark.asyncio
async def test_token_page_create_shows_once(client, db_pool):
    """Создание с меткой и оргой: сырой токен показан один раз и совпадает с
    хешем в БД; в списке — метка и привязка, без сырого токена."""
    await _login(client)

    response = await client.post(
        "/token", form={"action": "create", "label": "бот PFM", "org": "PFM"}
    )
    assert response.status_code == 200
    html = await response.get_data(as_text=True)
    tokens = await _active_tokens(db_pool, TEST_USERDATA["id"])
    assert len(tokens) == 1
    assert (tokens[0].label, tokens[0].orgs) == ("бот PFM", "PFM")
    match = re.search(
        r'<pre class="m-2 p-2 bg-secondary-lt rounded user-select-all">([0-9a-f]{32})</pre>',
        html,
    )
    assert match, "токен должен быть показан на странице"
    raw = match.group(1)
    assert tokens[0].token_hash == hashlib.sha256(raw.encode()).hexdigest()

    # GET после создания сырой токен больше не показывает.
    response = await client.get("/token")
    html = await response.get_data(as_text=True)
    assert raw not in html
    assert "бот PFM" in html


@pytest.mark.asyncio
async def test_token_page_create_foreign_org_rejected(client, db_pool):
    """Орга вне видимости (TFM видна только секретарям) — flash, без записи."""
    await _login(client)

    response = await client.post("/token", form={"action": "create", "org": "TFM"})
    assert response.status_code == 302
    assert await _active_tokens(db_pool, TEST_USERDATA["id"]) == []


@pytest.mark.asyncio
async def test_token_page_create_without_username_rejected(client, db_pool):
    """userdata без username (Telegram-аккаунт без @handle) — 500 недопустим."""
    async with client.session_transaction() as session:
        session["userdata"] = {"id": TEST_USERDATA["id"], "username": None}
        session["user_id"] = TEST_USERDATA["id"]

    response = await client.post("/token", form={"action": "create"})
    assert response.status_code == 302  # flash + redirect, не 500
    assert await _active_tokens(db_pool, TEST_USERDATA["id"]) == []


@pytest.mark.asyncio
async def test_token_page_revoke_without_username_ok(client, db_pool):
    """Ревок у юзера без username — не 500 (KeyError в логгере, круг 2)."""
    async with client.session_transaction() as session:
        session["userdata"] = {"id": TEST_USERDATA["id"], "username": None}
        session["user_id"] = TEST_USERDATA["id"]
    async with db_pool() as session:
        raw = await create_token(session, TEST_USERDATA["id"], "itolstov", "d2")

    response = await client.post(
        "/token", form={"action": "revoke", "token_hash": hash_token(raw)}
    )
    assert response.status_code == 302
    assert await _active_tokens(db_pool, TEST_USERDATA["id"]) == []


@pytest.mark.asyncio
async def test_token_page_revoke_one_of_two(client, db_pool):
    """Отзыв по одному: второй токен человека остаётся действовать."""
    await _login(client)
    async with db_pool() as session:
        raw1 = await create_token(session, TEST_USERDATA["id"], "itolstov", "d2")
        raw2 = await create_token(session, TEST_USERDATA["id"], "itolstov", "d2")

    response = await client.post(
        "/token", form={"action": "revoke", "token_hash": hash_token(raw1)}
    )
    assert response.status_code == 302
    assert [
        t.token_hash for t in await _active_tokens(db_pool, TEST_USERDATA["id"])
    ] == [hash_token(raw2)]
