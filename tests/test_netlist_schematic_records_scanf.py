"""klt's reading of a number field against the C library's own ``fscanf``
(issue #10586).

xschem reads a record's numbers with ``fscanf`` and discards the rest of the
line the stream is on when a conversion fails, so the gates of ``klt
netlist`` need the exact offset each conversion leaves the stream at. This
asks ``fscanf`` itself, over every short string of the characters a number
can be made of. It needs glibc and no xschem.
"""

from __future__ import annotations

import ctypes
import itertools
import platform

import pytest

from klayout_tools.netlist_schematic_records import _DOUBLE_RE, _INT_RE, _double_re

_needs_glibc = pytest.mark.skipif(
    platform.libc_ver()[0] != "glibc", reason="states what glibc's fscanf consumes"
)

#: Longer spellings than the exhaustive strings reach.
_LONG = [
    *("infinity"[:n] + tail for n in range(3, 9) for tail in ("", "\nC", "x", " 1")),
    "+infinit\n",
    "-InFiNiTy0",
    "nan(0)",
    "NaN()",
    "0x1.ap0",
    "0x.8p-3\n",
    "0x.p1",
    "0x1p+\n",
    "-0X.fP+2z",
    "1.5e+10\n",
    "00x1",
]


def _strings(alphabet: str, longest: int):
    for length in range(longest + 1):
        for chars in itertools.product(alphabet, repeat=length):
            yield "".join(chars)


def _disagreements(pattern, conversion: bytes, value, texts) -> list:
    """``(text, klt, libc)`` where ``(converted, offset)`` differs."""
    libc = ctypes.CDLL(None)
    libc.fmemopen.restype = ctypes.c_void_p
    libc.fmemopen.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p]
    libc.ftell.argtypes = libc.fclose.argtypes = [ctypes.c_void_p]
    libc.ftell.restype = ctypes.c_long
    found = []
    for text in texts:
        data = text.encode()
        stream = ctypes.c_void_p(libc.fmemopen(data, len(data), b"r"))
        assert stream.value, repr(text)
        converted = libc.fscanf(stream, conversion, ctypes.byref(value)) == 1
        expected = (converted, libc.ftell(stream))
        libc.fclose(stream)
        read = pattern.match(data)
        actual = (read["ok"] is not None, read.end())
        if actual != expected:
            found.append((text, actual, expected))
    return found


@_needs_glibc
@pytest.mark.parametrize(
    ("alphabet", "longest"),
    [("+-.0 1xpeaing\n(", 4), ("+.0xapnif\n", 5)],
    ids=["every-character", "longer"],
)
def test_a_double_leaves_the_stream_where_fscanf_does(alphabet, longest):
    # fmemopen rejects an empty buffer on older glibc.
    texts = itertools.chain(filter(None, _strings(alphabet, longest)), _LONG)
    assert _disagreements(_DOUBLE_RE, b"%lf", ctypes.c_double(), texts)[:10] == []


@_needs_glibc
def test_an_integer_leaves_the_stream_where_fscanf_does():
    texts = filter(None, _strings("+-.0 19xn\n", 4))
    assert _disagreements(_INT_RE, b"%d", ctypes.c_int(), texts)[:10] == []


@pytest.mark.parametrize(
    ("text", "converted", "end"),
    [
        (b"1e+ ", True, 1),
        (b"0x.", True, 1),
        (b"nan(0)", True, 6),
        (b"infi", True, 3),
        (b"+N\n", False, 3),
    ],
)
def test_the_reading_for_another_c_library(text, converted, end):
    """The standard forms, with glibc's failures. Not measured on any."""
    read = _double_re(False).match(text)

    assert (read["ok"] is not None, read.end()) == (converted, end)
