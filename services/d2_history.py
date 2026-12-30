"""Сравнение видимого текста двух соседних версий для истории D2."""

import re
from difflib import SequenceMatcher

from bs4 import BeautifulSoup


def _words(body: str) -> list[str]:
    soup = BeautifulSoup(body, "html.parser")
    for tag in soup.find_all(["p", "br", "li", "div", "blockquote", "h1", "h2", "h3"]):
        tag.insert_after("\n")
    return re.findall(r"\w+|[^\w\s]|\s+", soup.get_text().strip())


def describe_edit(before: dict, after: dict) -> dict:
    """Возвращает обычный текст для автоэкранирования шаблоном."""
    title_changed = before["title"] != after["title"]
    body_changed = before["body"] != after["body"]
    changes = []
    if body_changed:
        old, new = _words(before["body"]), _words(after["body"])
        if old != new:
            for op, i, j, k, end in SequenceMatcher(None, old, new).get_opcodes():
                if op == "equal":
                    changes.append(("same", "".join(old[i:j])))
                else:
                    if i < j:
                        changes.append(("del", "".join(old[i:j])))
                    if k < end:
                        changes.append(("ins", "".join(new[k:end])))
    if title_changed:
        kind = "Изменены тема и текст" if body_changed else "Изменена тема"
    else:
        kind = "Изменён текст" if body_changed else "Без изменений"
    return {
        "kind": kind,
        "title_changed": title_changed,
        "new_title": after["title"],
        "body_changed": body_changed,
        "changes": changes,
    }
