"""Меню в шапке (templates/tabler_base.html): пункт «Decisions» — до 17.12.2026
«Add decision» — подсвечен на всех страницах решений (/decision и /d2…) и молчит
на остальных, гостю его нет. Без моков: страница /d2 читает видимые организации
через Grist-двойник стенда (идентичность сида: itolstov — секретарь PFM)."""

import re

import pytest

SECRETARY = {"id": 1837984392, "username": "itolstov"}


def decisions_item(body: str) -> tuple[bool, str]:
    """(подсвечен ли пункт, надпись) для пункта меню со ссылкой /decision."""
    match = re.search(
        r'<li class="nav-item ?(active)?">\s*<a class="nav-link" href="/decision">.*?'
        r'<span class="nav-link-title">(.*?)</span>',
        body,
        re.S,
    )
    assert match, "пункт меню /decision не найден"
    return bool(match.group(1)), match.group(2)


@pytest.mark.asyncio
async def test_decisions_item_is_highlighted_on_decision_pages(client, d2_stand):
    async with client.session_transaction() as session:
        session["userdata"] = SECRETARY
        session["user_id"] = SECRETARY["id"]

    workspace = await (await client.get("/d2")).get_data(as_text=True)
    assert decisions_item(workspace) == (True, "Decisions")

    other = await (await client.get("/sign_all")).get_data(as_text=True)
    assert decisions_item(other) == (False, "Decisions")


@pytest.mark.asyncio
async def test_guest_has_no_decisions_item(client):
    body = await (await client.get("/sign_all")).get_data(as_text=True)
    assert 'href="/decision"' not in body
