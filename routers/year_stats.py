"""Личная страница итогов 2026 года: GET /2026.

Гостю — «Вы не авторизованы», без чисел и без редиректа (решение владельца
2026-12-17). Авторизованному — его числа из базы (services/year_stats.py) и
строки D2 из Grist по организациям, которые ему видны. Кто это — теми же
функциями сессии, что и D2 (routers/decision.py).
"""

from quart import Blueprint, current_app, render_template, request, session

from services import year_stats

blueprint = Blueprint("year_stats", __name__)


async def _my_stats() -> dict | None:
    """Числа текущего пользователя; None — неавторизован."""
    from routers import decision

    user_id = await decision._session_user_telegram_id()
    if user_id is None:
        return None
    async with current_app.db_pool() as db_session:
        stats = await year_stats.collect_year_stats(db_session, user_id)
    questions, question_data, _ = await decision._load_question_tables()
    visible = await decision._user_visible_orgs()
    stats["d2_created"] = year_stats.count_d2_rows(
        questions, question_data, visible, decision._session_username()
    )
    stats["title"] = year_stats.year_title(stats)
    return stats


@blueprint.route("/2026")
async def year_2026():
    session["return_to"] = request.url
    stats = await _my_stats()
    if stats is None:
        return await render_template("tabler_year.html", authorized=False)
    return await render_template("tabler_year.html", authorized=True, **stats)
