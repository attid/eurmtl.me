"""orgs_config: уникальность имён, каналы PFM, валидация конфига."""

import pytest

from other import orgs_config
from other.orgs_config import Org, _validate


def test_org_names_unique():
    names = [org.name for org in orgs_config.ORGS]
    assert len(names) == len(set(names))
    assert all(names)


def test_pfm_channels_match_first_fund_chat_id():
    assert orgs_config.DEFAULT_ORG_NAME == "PFM"
    pfm = next(org for org in orgs_config.ORGS if org.name == "PFM")
    assert pfm.channels == ("1863399780", "1652080456", "1649743884")
    # Паритет с fallback-константой фонда: ловит расхождение при правке
    # DEFAULT_FUND_CHAT_IDS в grist_tools без обновления конфига.
    from other.grist_tools import DEFAULT_FUND_CHAT_IDS

    assert pfm.channels == tuple(str(chat_id) for chat_id in DEFAULT_FUND_CHAT_IDS[1:])


def test_pfm_main_address_is_fund_address():
    from services.stellar_client import main_fund_address

    pfm = next(org for org in orgs_config.ORGS if org.name == "PFM")
    assert pfm.main_address == main_fund_address


def test_validate_rejects_duplicate_name():
    orgs = (
        Org("PFM", "GACKTN", ("1",), 1),
        Org("PFM", "GORAADDR", ("2",), 1),
    )
    with pytest.raises(ValueError, match="дубликат"):
        _validate(orgs)


def test_validate_rejects_empty_name():
    orgs = (Org("", "GACKTN", ("1",), 1),)
    with pytest.raises(ValueError, match="пустым"):
        _validate(orgs)


def test_validate_rejects_address_without_channels():
    orgs = (Org("TFM", "GACKTN", (), 1),)
    with pytest.raises(ValueError, match="каналы"):
        _validate(orgs)


def test_validate_rejects_negative_readings():
    orgs = (Org("TFM", "", (), -1),)
    with pytest.raises(ValueError, match="readings"):
        _validate(orgs)


def test_validate_allows_stub_without_address():
    """TFM-заглушка (пустой адрес без каналов) легитимна."""
    _validate((Org("TFM", "", (), 0),))


# --- reading_tags: тег третьего чтения МТЛА и RELY — «decision» ---


def test_reading_tags_mtla_and_rely_use_decision_for_third():
    """В канале совета МТЛА тега third_reading нет: третье чтение — #decision
    (выгрузка 2026-11-28, решение владельца). RELY — как MTLA."""
    for name in ("MTLA", "RELY"):
        org = next(o for o in orgs_config.ORGS if o.name == name)
        assert org.reading_tag(1) == "first_reading", name
        assert org.reading_tag(2) == "second_reading", name
        assert org.reading_tag(3) == "decision", name
        assert org.reading_of_tag("Decision") == 3, name
        assert org.reading_of_tag("third_reading") is None, name


def test_reading_tag_defaults_and_fallback():
    """Suffix-орги — прежний дефолт; вне кортежа — «<N>_reading», как раньше."""
    pfm = next(o for o in orgs_config.ORGS if o.name == "PFM")
    assert pfm.reading_tag(3) == "third_reading"
    org = Org("X", "", (), 0, reading_tags=("first_reading",))
    assert org.reading_tag(2) == "2_reading"
    assert org.reading_tag(0) == "0_reading"
    assert org.reading_of_tag("first_reading") == 1
    assert org.reading_of_tag("decision") is None


@pytest.mark.parametrize(
    ("tags", "message"),
    [
        (("first_reading",), "меньше"),  # 3 чтения — 1 тег
        (("first_reading", "second_reading", "3"), "[a-z_]"),
        (("first_reading", "second_reading", "se cond"), "[a-z_]"),
        (("first_reading", "second_reading", "second_reading"), "дубликат"),
    ],
)
def test_validate_rejects_bad_reading_tags(tags, message):
    with pytest.raises(ValueError, match=message):
        _validate((Org("X", "", (), 3, reading_tags=tags),))
