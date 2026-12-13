"""Shared analysis for Sign Tools. Drafts are temporary, saved transactions use the DB."""

import asyncio
from datetime import datetime, timezone
from html.parser import HTMLParser
from weakref import WeakValueDictionary

from other.cache_tools import AsyncTTLCache
from services.xdr_parser import decode_xdr_to_text, _parse_transaction_envelope

_drafts = AsyncTTLCache(ttl_seconds=3600)
_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()


class AnalysisLoginRequired(Exception):
    def __init__(self, snapshot: dict):
        self.snapshot = snapshot


class TransactionNotFound(Exception):
    pass


class _PlainDecode(HTMLParser):
    """Preserve the readable legacy text including contract details, without active markup."""

    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


async def attach_draft(repo, tx_hash: str):
    draft = await _drafts.get(tx_hash)
    if draft and not await repo.analysis(tx_hash):
        await repo.save_analysis(tx_hash, draft)
        await _drafts.invalidate(tx_hash)


async def analyze(
    service, *, identifier: str | None, xdr: str, logged_in: bool, refresh: bool
):
    repo = service.repo
    if identifier:
        tx = await service.get_transaction_by_hash(identifier)
        if not tx:
            raise TransactionNotFound
        tx_hash = tx.hash
        xdr = tx.body
    else:
        tx_hash = _parse_transaction_envelope(xdr).hash_hex()
        tx = await repo.get_by_hash(tx_hash)

    if not refresh:
        return await repo.analysis(tx_hash)

    lock = _locks.setdefault(tx_hash, asyncio.Lock())
    waiting = lock.locked()
    async with lock:
        previous = await repo.analysis(tx_hash) if tx else await _drafts.get(tx_hash)
        if previous and not logged_in:
            raise AnalysisLoginRequired(previous)
        if previous and waiting:
            return previous
        snapshot = {"version": 1, "accounts": {}, "issues": []}
        lines = await decode_xdr_to_text(xdr, analysis=snapshot)
        plain = _PlainDecode()
        plain.feed("\n".join(lines))
        plain.close()
        snapshot["text"] = "".join(plain.parts)
        if any(issue["code"] == "missing_sequence" for issue in snapshot["issues"]):
            raise ConnectionError
        snapshot["analyzed_at"] = datetime.now(timezone.utc).isoformat()
        if tx:
            await repo.save_analysis(tx_hash, snapshot)
        else:
            await _drafts.set(tx_hash, snapshot)
        return snapshot
