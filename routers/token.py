import hashlib
import secrets
from datetime import datetime, timezone

from loguru import logger
from quart import (
    Blueprint,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    session,
)
from sqlalchemy import select, update

from db.sql_models import ApiToken

blueprint = Blueprint("api_token", __name__)

LABEL_MAX_LEN = 64


def generate_token() -> str:
    """128 бит энтропии, 32 hex-символа."""
    return secrets.token_hex(16)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def parse_orgs(orgs: str | None) -> set[str]:
    """Привязка токена к оргам (CSV имён) → множество; пусто = все видимые
    владельцу. Гранулы через запятую — как scope_allows."""
    return {g.strip() for g in (orgs or "").split(",") if g.strip()}


async def revoke_token(db_session, tg_id: int, token_hash: str) -> bool:
    """Отзыв одного СВОЕГО токена. True — был активен и отозван; False —
    нет такого или уже отозван (чужой hash не отличается от несуществующего)."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    result = await db_session.execute(
        update(ApiToken)
        .where(
            ApiToken.tg_id == tg_id,
            ApiToken.token_hash == token_hash,
            ApiToken.revoked_at.is_(None),
        )
        .values(revoked_at=now)
    )
    return bool(result.rowcount)


async def create_token(
    db_session, tg_id: int, username: str, scope: str, label: str = "", orgs: str = ""
) -> str:
    """Создать токен; предыдущие токены человека остаются действовать
    (несколько токенов на юзера — агенты с разными оргами). Возвращает сырой
    токен (один раз). label — метка для списка и лога, orgs — CSV орг
    (пусто = все видимые владельцу)."""
    raw = generate_token()
    db_session.add(
        ApiToken(
            token_hash=hash_token(raw),
            tg_id=tg_id,
            username=username.removeprefix("@"),
            scope=scope,
            label=(label or "").strip()[:LABEL_MAX_LEN] or None,
            orgs=(orgs or "").strip() or None,
        )
    )
    await db_session.commit()
    return raw


async def authenticate_bearer(authorization_header: str | None):
    """Bearer-токен → ApiToken | None. Только активные, не отозванные."""
    if not authorization_header or not authorization_header.startswith("Bearer "):
        return None
    raw = authorization_header.removeprefix("Bearer ").strip()
    if not raw:
        return None
    async with current_app.db_pool() as db_session:
        result = await db_session.execute(
            select(ApiToken).filter(
                ApiToken.token_hash == hash_token(raw),
                ApiToken.revoked_at.is_(None),
            )
        )
        return result.scalars().first()


def scope_allows(scope: str, granule: str) -> bool:
    """Гранулы через запятую: 'd2' или 'd2,d2_publish'."""
    return granule in [g.strip() for g in (scope or "").split(",") if g.strip()]


async def _active_token_rows(db_session, tg_id: int) -> list:
    """Активные токены пользователя для списка на /token (новые сверху)."""
    result = await db_session.execute(
        select(ApiToken)
        .filter(ApiToken.tg_id == tg_id, ApiToken.revoked_at.is_(None))
        .order_by(ApiToken.created_at.desc())
    )
    return list(result.scalars().all())


@blueprint.route("/token", methods=("GET", "POST"))
async def token_page():
    userdata = session.get("userdata")
    if userdata is None:
        return redirect("/login")

    try:
        tg_id = int(userdata.get("id"))
    except (TypeError, ValueError):
        return redirect("/login")
    # Лениво: routers.mcp импортирует этот модуль — прямой импорт цикличен.
    from routers.decision import _identity_orgs

    new_token = None
    async with current_app.db_pool() as db_session:
        if request.method == "POST":
            form = await request.form
            action = form.get("action", "")
            if action == "revoke":
                token_hash = (form.get("token_hash") or "").strip()
                revoked = await revoke_token(db_session, tg_id, token_hash)
                await db_session.commit()
                if revoked:
                    logger.info(
                        f"API token revoked by @{userdata.get('username') or tg_id} "
                        f"(tg_id={tg_id}) hash={token_hash[:8]}"
                    )
                    await flash("Токен отозван.", "good")
                else:
                    await flash("Токен не найден или уже отозван.", "error")
                return redirect("/token")
            if action == "create":
                username = userdata.get("username")
                if not username:
                    await flash(
                        "Для выпуска API-токена нужен Telegram @username — "
                        "задайте его в настройках Telegram и перезайдите.",
                        "error",
                    )
                    return redirect("/token")
                label = (form.get("label") or "").strip()
                org = (form.get("org") or "").strip()
                if org and org not in await _identity_orgs(tg_id):
                    await flash(f"Организация «{org}» вам недоступна.", "error")
                    return redirect("/token")
                new_token = await create_token(
                    db_session, tg_id, username, scope="d2", label=label, orgs=org
                )
                logger.info(
                    f"API token created by @{username} (tg_id={tg_id}) "
                    f"label={label!r} orgs={org or 'все'!r}"
                )
        active_tokens = await _active_token_rows(db_session, tg_id)

    org_options = sorted(await _identity_orgs(tg_id))
    return await render_template(
        "token.html",
        active_tokens=active_tokens,
        new_token=new_token,
        org_options=org_options,
    )
