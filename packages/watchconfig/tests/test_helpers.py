import pytest

from watchconfig import ConfigError, check_keys, mapping, parse_chat_id, terms


def test_parse_chat_id_accepts_numbers_and_channel_names():
    assert parse_chat_id("w", 42) == 42
    assert parse_chat_id("w", "@chan") == "@chan"


@pytest.mark.parametrize("bad", [True, "", 1.5, None, []])
def test_parse_chat_id_rejects_anything_else(bad: object):
    with pytest.raises(ConfigError, match=r"w: expected a chat id"):
        parse_chat_id("w", bad)


def test_check_keys_names_the_unknown_keys_sorted():
    check_keys("w", {"a": 1}, {"a"})
    with pytest.raises(ConfigError, match=r"w: unknown key\(s\) b, c"):
        check_keys("w", {"c": 1, "b": 2, "a": 3}, {"a"})


def test_mapping_requires_a_mapping():
    assert mapping("w", {"a": 1}) == {"a": 1}
    with pytest.raises(ConfigError, match="w: expected a mapping"):
        mapping("w", [1])


def test_terms():
    assert terms("w", "a") == ("a",)
    assert terms("w", ["a", "b"]) == ("a", "b")
    with pytest.raises(ConfigError, match="w: expected a list of strings"):
        terms("w", [1])
