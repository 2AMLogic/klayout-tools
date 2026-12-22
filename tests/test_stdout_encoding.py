"""Tests for the shared stdout encoding helpers."""

from klayout_tools.cli._stdout_encoding import escaped

#: Every Unicode ``Cc`` character: C0, DEL, then C1.
_CONTROLS = "".join(map(chr, (*range(0x20), 0x7F, *range(0x80, 0xA0))))


def test_escaped_shows_each_control_character_as_a_visible_escape():
    """A control character a carried value holds prints as the escape ``repr``
    gives it, whatever the stdout; everything else is left as it is."""
    assert (
        escaped("a\tb\nc\r\x1b[0md\x7f\x85\x9b")
        == "a\\tb\\nc\\r\\x1b[0md\\x7f\\x85\\x9b"
    )
    assert escaped(_CONTROLS) == "".join(repr(char)[1:-1] for char in _CONTROLS)
    assert escaped(_CONTROLS).isascii()
    assert escaped("café.gds 👩\u200d💻") == "café.gds 👩\u200d💻"
    assert escaped("") == ""
    assert escaped(None) == "None"
