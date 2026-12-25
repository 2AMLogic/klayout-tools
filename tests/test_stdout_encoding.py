"""Tests for the shared stdout encoding helpers."""

from klayout_tools.cli._stdout_encoding import escaped

#: Every Unicode ``Cc`` character: C0, DEL, then C1.
_CONTROLS = "".join(map(chr, (*range(0x20), 0x7F, *range(0x80, 0xA0))))
#: The characters outside ``Cc`` that a terminal shows as nothing (issue
#: #10444): the soft hyphen; the bidi marks, embeddings, overrides and
#: isolates; the zero-width space, word joiner and ``FEFF``; and the line and
#: paragraph separators.
_INVISIBLE = "".join(
    map(
        chr,
        (
            0x00AD,
            0x061C,
            0x200B,
            0x200E,
            0x200F,
            0x2028,
            0x2029,
            *range(0x202A, 0x202F),
            0x2060,
            *range(0x2066, 0x206A),
            0xFEFF,
        ),
    )
)
#: More text a reader sees whole: the joiners that emoji sequences and
#: Persian and Indic text are built on, a variation selector, and the ``Cf``
#: tag characters of a flag emoji sequence.
_CLEAN = (
    "\U0001f3f3\ufe0f\u200d\U0001f308",
    "\u2614\ufe0f",
    "\U0001f3f4\U000e0067\U000e0062\U000e0065\U000e006e\U000e007f",
    "\u0645\u06cc\u200c\u0634\u0648\u062f",
    "\u0915\u094d\u200d\u0937",
)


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
    for clean in _CLEAN:
        assert escaped(clean) == clean
    assert escaped("") == ""
    assert escaped(None) == "None"


def test_escaped_shows_each_invisible_character_as_a_visible_escape():
    """Issue #10444: a bidi override, a zero-width character and a line
    separator in a carried value printed raw -- the override showed the text
    after it reversed, the zero-width character made two values look alike,
    and the separator split the line for a reader using ``str.splitlines``.
    Each now prints as the escape ``repr`` gives it, beside the ``Cc``
    characters, and the two together stay one line."""
    assert escaped("scope a\u202egnp.exe\u200b end\u2028[PASS] ls") == (
        "scope a\\u202egnp.exe\\u200b end\\u2028[PASS] ls"
    )
    assert escaped(_INVISIBLE) == "".join(repr(char)[1:-1] for char in _INVISIBLE)
    assert escaped(_INVISIBLE).isascii()
    assert escaped(_CONTROLS + _INVISIBLE) == "".join(
        repr(char)[1:-1] for char in _CONTROLS + _INVISIBLE
    )
    assert len(escaped(_CONTROLS + _INVISIBLE).splitlines()) == 1
