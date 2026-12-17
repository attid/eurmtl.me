"""Автоматические пометки хода подписания в тексте чтения D2 — на стенде без моков.

Пометка после ссылки на Sign Tools принадлежит системе: ручные пути (публикация,
правка, предпросмотр) ставят её перед записью, фоновые события по транзакции
актуализируют BODY в Grist и пост в Telegram. Идентичности сида: itolstov
(1837984392) — секретарь PFM, вопрос PFM №2 (id 2).
"""

import json
import re

import pytest
from sqlalchemy import event, select
from sqlalchemy_firebird_async.firebird_driver import AsyncFirebirdDialect
from stellar_sdk import Account, Keypair, Network, TransactionBuilder

from db.sql_models import Signatures, Signers, Transactions
from other.config_reader import config
from other.grist_tools import MTLGrist, grist_manager
from routers.decision import _d2_invalidate_cache
from services import d2_marks
from services.d2_marks import format_mark, refresh_marks
from services.transaction_service import TransactionService

pytestmark = pytest.mark.core

SECRETARY = {"id": 1837984392, "username": "itolstov"}
READING = "f" * 32
ACTIVE = "❗️ #active"
DONE = "✅ #done"
HASH = "a" * 64
UUID = "b" * 32


def _envelope(source: str):
    return (
        TransactionBuilder(Account(source, 1), Network.PUBLIC_NETWORK_PASSPHRASE, 100)
        .append_manage_data_op("q706_update", "930")
        .set_timeout(3600)
        .build()
    )


def _link(tx: Transactions) -> str:
    url = f"https://eurmtl.me/sign_tools/{tx.hash}"
    return f'<p>Подписать <a href="{url}">{url}</a></p>'


async def _add_reading(body: str, status: str = ACTIVE):
    await grist_manager.post_data(
        MTLGrist.QUESTION_DATA,
        {
            "records": [
                {
                    "fields": {
                        "QUESTION_ID": 2,
                        "READING": 2,
                        "UUID": READING,
                        "BODY": body,
                        "EXTRA": "",
                        "STATUS": status,
                        "CREATED_BY": "@itolstov",
                        "CREATED_AT": "2026-12-14T00:00:00+00:00",
                    }
                }
            ]
        },
    )
    _d2_invalidate_cache()


def _row(d2_stand) -> dict:
    return next(r for r in d2_stand.rows("QUESTION_DATA") if r.get("UUID") == READING)


async def _save(client, d2_stand, body: str, status: str):
    title = next(q for q in d2_stand.rows("QUESTIONS") if q["id"] == 2)["TITLE"]
    return await client.post(
        f"/d2/{READING}",
        form={
            "short_subject": title,
            "inquiry": body,
            "status": status,
            "reading": "2",
        },
    )


def _tg_texts(d2_stand) -> list[dict]:
    """Вызовы двойника Telegram с раскрытым текстом: новый пост — sendRichMessage,
    правка — editMessageText; rich_message внутри — JSON с экранированным юникодом."""
    calls = []
    for call in d2_stand.tg_calls():
        payload = dict(call["payload"])
        if isinstance(payload.get("rich_message"), str):
            payload["rich_message"] = json.loads(payload["rich_message"])
        calls.append(
            {"method": call["method"], "text": json.dumps(payload, ensure_ascii=False)}
        )
    return calls


# --- чистая функция -----------------------------------------------------------------

PENDING = {"state": 0, "weights": [("G1", 35, 54)], "ready": False}
MULTI = {
    "state": 0,
    "weights": [("a", 35, 54), ("b", 41, 54), ("c", 8, 11)],
    "ready": False,
}
SAME = {"state": 0, "weights": [("a", 59, 54)] * 6, "ready": True}
SENT = {"state": 2, "weights": [("a", 59, 54)], "ready": True}


def test_marks_follow_statuses_and_keep_author_text():
    anchor = f'<a href="https://eurmtl.me/sign_tools/{HASH}">x</a>'
    body = f'<p>{anchor} и <a href="https://eurmtl.me/sign_tools/{UUID}">y</a> 🟡 (0/1) (done)</p>'
    statuses = {HASH: SENT, UUID: MULTI}
    out = refresh_marks(body, statuses)
    assert f"{anchor} ✅ (done) и" in out
    assert "🟡 (35/54, 41/54, 8/11) (done)</p>" in out
    assert refresh_marks(out, statuses) == out  # идемпотентность
    assert format_mark(SAME) == "🟢 (59/54 × 6)"
    assert format_mark({"state": 10, "weights": [], "ready": False}) == "🔴 (failed)"
    # <br> между ссылкой и старой пометкой сохраняется; неизвестной транзакции пометка снимается.
    with_br = f"<p>{anchor}<br>🟡 (1/1)</p>"
    assert refresh_marks(with_br, {HASH: PENDING}) == f"<p>{anchor} 🟡 (35/54)<br></p>"
    assert refresh_marks(f"<p>{anchor} 🟢 (1/1)</p>", {}) == f"<p>{anchor}</p>"
    assert (
        refresh_marks("<p>🟡 (35/54) без ссылки</p>", statuses)
        == "<p>🟡 (35/54) без ссылки</p>"
    )


# --- запрос статусов ----------------------------------------------------------------


def _firebird_sql(statement) -> tuple[str, dict]:
    """Запрос в том виде, в каком его собирает Firebird-диалект: параметры под CAST
    по длине колонки."""
    compiled = statement.compile(
        dialect=AsyncFirebirdDialect(), compile_kwargs={"render_postcompile": True}
    )
    return compiled.string, compiled.params


def _cast_overflows(sql: str, params: dict) -> list[str]:
    """CAST(:name AS VARCHAR(n)), где значение длиннее n — Firebird на таких падает
    обрезкой строки."""
    return [
        f"{name}: {len(params[name])} > {size}"
        for name, size in re.findall(r"CAST\(:(\w+) AS VARCHAR\((\d+)\)\)", sql)
        if len(params[name]) > int(size)
    ]


def _recording(db_session) -> list:
    """Список ORM-выражений, выполненных через сессию: запросы идут в настоящую
    базу, событие сессии их только видит."""
    executed = []
    event.listen(
        db_session.sync_session,
        "do_orm_execute",
        lambda state: executed.append(state.statement),
    )
    return executed


async def _statuses(db_session, keys: list[str]) -> tuple[dict, list]:
    """Статусы по ключам и ORM-выражения, выполненные ради них."""
    executed = _recording(db_session)
    statuses = await TransactionService(db_session).transactions_by_keys(keys)
    return statuses, executed


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "keys, branches",
    [
        ([HASH], ["hash"]),  # полный хеш — только ветка hash
        ([UUID], ["uuid"]),  # uuid — только ветка uuid
        ([HASH, UUID], ["hash", "uuid"]),
    ],
)
async def test_marks_lookup_casts_each_key_to_its_own_column(
    db_session, keys, branches
):
    """Сохранение чтения со ссылкой по полному хешу падало в проде на Firebird
    (EURMTL_ME-28): список ключей уходил в обе ветки запроса статусов, и хеш попадал
    в CAST(? AS VARCHAR(32)) ветки uuid — string right truncation. SQLite длину
    не проверяет, поэтому выполненный запрос компилируется под Firebird: длина
    каждого параметра в пределах его CAST, пустой ветки в запросе нет."""
    db_session.add(Transactions(hash=HASH, uuid=UUID, description="Q706", body="x"))
    await db_session.commit()

    statuses, executed = await _statuses(db_session, keys)

    assert set(statuses) == {HASH, UUID}  # транзакция найдена любым из написаний
    (lookup,) = [s for s in executed if "FROM t_transactions" in str(s)]
    sql, params = _firebird_sql(lookup)
    assert _cast_overflows(sql, params) == []
    assert re.findall(r"t_transactions\.(\w+) IN \(", sql) == branches


@pytest.mark.asyncio
@pytest.mark.parametrize("keys", [[], ["", ""]])
async def test_marks_lookup_without_keys_runs_no_query(db_session, keys):
    statuses, executed = await _statuses(db_session, keys)

    assert statuses == {} and executed == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "keys, branches",
    [
        ([HASH], ["hash"]),  # полный хеш — только ветка hash
        ([UUID], ["uuid"]),  # uuid — только ветка uuid
        ([HASH, UUID], ["hash", "uuid"]),
    ],
)
async def test_link_reading_casts_each_key_to_its_own_column(
    db_session, keys, branches
):
    """Привязка транзакций к чтению после сохранения ищет их тем же запросом по ключам
    ссылки и на Firebird падала так же (EURMTL_ME-28) — только молча: сбой привязки
    логируется, транзакции чтения оставались непривязанными. Проверка та же: под
    Firebird длина каждого параметра в пределах его CAST, пустой ветки в запросе нет."""
    db_session.add(Transactions(hash=HASH, uuid=UUID, description="Q706", body="x"))
    await db_session.commit()
    body = " ".join(f"https://eurmtl.me/sign_tools/{key}" for key in keys)
    executed = _recording(db_session)

    bound = await TransactionService(db_session).link_reading_transactions(
        READING, body
    )

    assert bound == {HASH}  # транзакция найдена любым из написаний
    (lookup,) = [s for s in executed if "FROM t_transactions" in str(s)]
    sql, params = _firebird_sql(lookup)
    assert _cast_overflows(sql, params) == []
    assert re.findall(r"t_transactions\.(\w+) IN \(", sql) == branches
    linked = await db_session.execute(select(Transactions.hash, Transactions.d2_uuid))
    assert dict(linked.all()) == {HASH: READING}


@pytest.mark.asyncio
async def test_zero_threshold_mark_and_card_wait_for_one_signature(app, db_session):
    """Порог 0 — не «подпись не нужна»: сеть без единственной подписи аккаунта
    отвечает tx_bad_auth. Пометка и карточка ждут её, а не загораются на пустом весе."""
    signer = Keypair.random()
    envelope = _envelope(signer.public_key)
    row = Signers(
        username="signer",
        public_key=signer.public_key,
        signature_hint=signer.signature_hint().hex(),
    )
    db_session.add(row)
    db_session.add(
        Transactions(
            hash=HASH,
            body=envelope.to_xdr(),
            description="Q706 zero threshold",
            source_account=signer.public_key,
            json=json.dumps(
                {
                    signer.public_key: {
                        "threshold": 0,
                        "signers": [
                            [signer.public_key, 1, signer.signature_hint().hex()]
                        ],
                    }
                }
            ),
        )
    )
    await db_session.commit()
    service = TransactionService(db_session)
    card = app.jinja_env.from_string(
        '{% from "_d2_tx_card.html" import tx_card %}{{ tx_card(t) }}'
    )

    async def snapshot() -> tuple[str, str]:
        status = (await service.transactions_by_keys([HASH]))[HASH]
        return format_mark(status), await card.render_async(t=status)

    mark, body = await snapshot()
    assert mark == "🟡 (0/0)"
    assert 'class="tx tx-wait"' in body and "Сбор подписей" in body
    assert "Готова к отправке" not in body
    assert '<b class="">0 / 0</b>' in body

    envelope.sign(signer)
    db_session.add(
        Signatures(
            transaction_hash=HASH,
            signer_id=row.id,
            signature_xdr=envelope.signatures[-1].to_xdr_object().to_xdr(),
        )
    )
    await db_session.commit()

    mark, body = await snapshot()
    assert mark == "🟢 (1/0)"
    assert 'class="tx tx-ready"' in body and "Готова к отправке" in body
    assert '<b class="reached">1 / 0</b>' in body


# --- стенд --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_marks_in_post_grist_and_background_refresh(
    app, client, db_session, d2_stand
):
    signer = Keypair.random()
    envelope = _envelope(signer.public_key)
    tx = Transactions(
        hash=envelope.hash_hex(),
        body=envelope.to_xdr(),
        uuid=UUID,
        description="Q706",
        source_account=signer.public_key,
        json=json.dumps(
            {
                signer.public_key: {
                    "threshold": 1,
                    "signers": [[signer.public_key, 1, signer.signature_hint().hex()]],
                }
            }
        ),
    )
    db_session.add(
        Signers(
            username="signer",
            public_key=signer.public_key,
            signature_hint=signer.signature_hint().hex(),
        )
    )
    db_session.add(tx)
    await db_session.commit()
    async with client.session_transaction() as session:
        session["userdata"] = SECRETARY
        session["user_id"] = SECRETARY["id"]
        session["d2_org"] = "PFM"

    old = config.d2_marks_debounce
    config.d2_marks_debounce = 0
    try:
        # Публикация: пометка уходит и в пост, и в BODY.
        await _add_reading(_link(tx))
        response = await client.post(f"/d2/{READING}/publish")
        assert response.status_code == 302
        assert "🟡 (0/1)" in _row(d2_stand)["BODY"]
        assert any("🟡 (0/1)" in call["text"] for call in _tg_texts(d2_stand))

        # Подпись через настоящий путь (вставка подписанного XDR) → фоновая актуализация.
        envelope.sign(signer)
        response = await client.post(
            f"/sign_tools/{tx.hash}", form={"tx_body": envelope.to_xdr()}
        )
        assert response.status_code == 200
        await d2_marks.pending()
        assert "🟢 (1/1)" in _row(d2_stand)["BODY"]
        assert any(
            "🟢 (1/1)" in call["text"] and call["method"] == "editMessageText"
            for call in _tg_texts(d2_stand)
        )

        # Предпросмотр ставит пометку по актуальным данным, ничего не записывая.
        before = d2_stand.rows("QUESTION_DATA")
        preview = await client.post(
            "/d2/preview",
            form={
                "uuid": READING,
                "inquiry": _link(tx),
                "status": ACTIVE,
                "reading": "2",
            },
        )
        assert preview.status_code == 200 and "🟢 (1/1)" in await preview.get_data(
            as_text=True
        )
        assert d2_stand.rows("QUESTION_DATA") == before

        # Попала в цепочку — фоновая актуализация ставит done (событие пришло бы из check_publish_state).
        tx.state = 2
        await db_session.commit()
        async with app.app_context():  # фоновая задача идёт в контексте приложения
            assert await d2_marks.refresh_reading(READING) is True
            assert not await d2_marks.refresh_reading(READING)  # без изменений
        assert "✅ (done)" in _row(d2_stand)["BODY"]

        # Закрытие: последний пересчёт в save, дальше чтение не трогаем.
        tx.state = 0
        await db_session.commit()
        response = await _save(client, d2_stand, _link(tx), DONE)
        assert response.status_code == 302
        assert "🟢 (1/1)" in _row(d2_stand)["BODY"]  # подпись есть, не отправлена
        tx.state = 2
        await db_session.commit()
        async with app.app_context():
            assert await d2_marks.refresh_reading(READING) is False  # закрытое чтение
        assert "🟢 (1/1)" in _row(d2_stand)["BODY"]
    finally:
        config.d2_marks_debounce = old
