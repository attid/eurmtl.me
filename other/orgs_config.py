"""Организации D2: конфиг в коде вместо Grist-таблицы ORGS.

Источник истины по именам, адресам, каналам и числу чтений.
Доступ потребителей — только через атрибут модуля
(`from other import orgs_config` → `orgs_config.ORGS`), не `from … import
ORGS`: патч `other.orgs_config.ORGS` в тестах виден всем потребителям.
"""

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Org:
    name: str
    main_address: str  # "" = заглушка: не видна никому, кроме секретарей
    channels: tuple[str, ...]  # числовые chat_id строками (без префикса -100)
    readings: int  # 0 = одно чтение, один канал на любое
    hash_position: str = "suffix"  # где статус+теги чтения в TG-посте:
    # "suffix" (PFM/USDMM/GORA): первая строка "❗️ #active", ссылки чтений внизу
    # "prefix" (MTLA): первая строка "☑️ #next #first_reading", вопрос ниже
    # Тег чтения N в prefix-посте (без #). В МТЛА и RELY третье чтение —
    # "decision": тега third_reading в канале совета нет (выгрузка 2026-11-28,
    # решение владельца тот же день). Источник и для импорта постов.
    reading_tags: tuple[str, ...] = ("first_reading", "second_reading", "third_reading")

    def reading_tag(self, reading: int) -> str:
        """Тег чтения для prefix-поста; нет в кортеже — "<N>_reading"."""
        if 0 < reading <= len(self.reading_tags):
            return self.reading_tags[reading - 1]
        return f"{reading}_reading"

    def reading_of_tag(self, tag: str) -> int | None:
        """Номер чтения по тегу (без #), без учёта регистра; не тег чтения — None."""
        wanted = tag.lower()
        return next(
            (i + 1 for i, t in enumerate(self.reading_tags) if t.lower() == wanted),
            None,
        )


ORGS: tuple[Org, ...] = (
    Org(
        "PFM",
        "GACKTN5DAZGWXRWB2WLM6OPBDHAMT6SJNGLJZPQMEZBUR4JUGBX2UK7V",
        ("1863399780", "1652080456", "1649743884"),
        3,
    ),
    Org(
        "GORA",
        "GCVTXUMIUAENJH2XY4AOVGTJKPSCOXW3746PUH7QFGPBDOPPHYLIGORA",
        ("1767165598",),  # канал -1001767165598 (старая группа 84131737 была без -100)
        3,  # один канал на 3 чтения
    ),
    Org(
        "USDMM",
        "GDHDC4GBNPMENZAOBB4NCQ25TGZPDRK6ZGWUGSI22TVFATOLRPSUUSDM",
        ("1789207509",),
        0,  # одно чтение; канал -1001789207509
    ),
    Org(
        "MTLA",
        "GCNVDZIHGX473FEI7IXCUAEXUJ4BGCKEMHF36VYP5EMS7PX2QBLAMTLA",
        ("2042260878",),  # канал -1002042260878, Council Announcements
        3,
        hash_position="prefix",
        reading_tags=("first_reading", "second_reading", "decision"),
    ),
    Org(
        "RELY",
        "GC5WBT3D5GPZ3FU7MTUMVWTLAS3IUU7EPCTFJSLHI5RYMPTLEIX2RELY",
        ("3247417561",),  # канал -1003247417561, Council; один канал на 3 чтения
        3,
        hash_position="prefix",  # как MTLA: "статус #first_reading" + "Вопрос N: тема"
        reading_tags=("first_reading", "second_reading", "decision"),  # как MTLA
    ),
    Org(
        "TFM",
        "",
        (),
        0,  # TODO(владелец): адрес, канал, чтения
    ),
)

DEFAULT_ORG_NAME = "PFM"


def _validate(orgs: tuple[Org, ...]) -> None:
    """Целостность конфига; вызывается на импорте (битый конфиг = падение старта)."""
    seen: set[str] = set()
    for org in orgs:
        if not org.name:
            raise ValueError("orgs_config: имя организации не может быть пустым")
        if org.name in seen:
            raise ValueError(f"orgs_config: дубликат имени организации {org.name!r}")
        seen.add(org.name)
        if org.readings < 0:
            raise ValueError(
                f"orgs_config: {org.name}: readings не может быть отрицательным"
            )
        if org.main_address and not org.channels:
            raise ValueError(
                f"orgs_config: {org.name}: у организации с адресом должны быть каналы"
            )
        if org.readings > 0 and len(org.reading_tags) < org.readings:
            raise ValueError(
                f"orgs_config: {org.name}: тегов чтений меньше, чем чтений"
            )
        for tag in org.reading_tags:
            if not re.fullmatch(r"[a-z_]+", tag):
                raise ValueError(
                    f"orgs_config: {org.name}: тег чтения {tag!r} — только [a-z_]"
                )
        if len(set(org.reading_tags)) != len(org.reading_tags):
            raise ValueError(f"orgs_config: {org.name}: дубликат тега чтения")


_validate(ORGS)
