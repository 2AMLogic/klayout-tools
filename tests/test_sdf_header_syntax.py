"""``sdf_syntax.header_syntax``: the mask of an SDF up to its first ``CELL``
(issue #12499), read without masking the cells that follow.

The header is masked a prefix at a time, so every case is also run with
prefixes of a few characters: the result must be the whole file's mask, cut
at its first ``(CELL``, wherever the prefixes happen to end.
"""

from __future__ import annotations

import random
import re

import pytest

from klayout_tools import sdf_syntax
from klayout_tools.sdf_syntax import header_syntax, mask_syntax

_CELL = re.compile(r"\(\s*CELL\b", re.IGNORECASE)
_CELLS = '(CELL (CELLTYPE "c") (DATE "in"))\n(CELL (CELLTYPE "d")))\n'


def _whole_file_header(text: str) -> str:
    syntax = mask_syntax(text)
    cell = _CELL.search(syntax)
    return syntax if cell is None else syntax[: cell.start()]


@pytest.fixture(params=[0, 1, 3, 8, 4096])
def chunk(request, monkeypatch) -> int:
    monkeypatch.setattr(sdf_syntax, "_HEADER_CHUNK", request.param)
    return request.param


def test_the_header_ends_at_the_first_cell_outside_a_literal(chunk):
    header = '(DELAYFILE (DESIGN "(CELL") /* (CELL */ (DATE "now") '

    syntax = header_syntax(header + _CELLS)

    assert syntax == '(DELAYFILE (DESIGN "xxxxx")             (DATE "xxx") '
    assert len(syntax) == len(header)


@pytest.mark.parametrize(
    ("header", "first_cell"),
    [
        # A comment between the parenthesis and its keyword is blank space.
        ("(DELAYFILE (TIMESCALE 1ps) ", "( /* the first */ CELL (INSTANCE u))"),
        # An escaped character after ``CELL`` makes a longer name, not a cell.
        ("(DELAYFILE (CELL\\(x y) // (CELL\n", '(CELL (CELLTYPE "c"))'),
        ("(DELAYFILE (CELLTYPE) ", "(cell)"),
        ("", "(CELL)"),
    ],
)
def test_what_counts_as_the_first_cell(chunk, header, first_cell):
    text = header + first_cell + _CELLS

    assert header_syntax(text) == mask_syntax(text)[: len(header)]


@pytest.mark.parametrize(
    ("text", "header"),
    [
        ("", ""),
        ("(DELAYFILE)", "(DELAYFILE)"),
        ('(DELAYFILE (DATE "now"))\n', '(DELAYFILE (DATE "xxx"))\n'),
        # A quote or comment that never closes is not a literal: it hides nothing.
        ('"(CELL', '"'),
        ("/* (CELL", "/* "),
        ("(CELL", ""),
    ],
)
def test_files_that_end_before_a_second_clause(chunk, text, header):
    assert header_syntax(text) == header == _whole_file_header(text)


def test_a_header_longer_than_one_prefix_is_read_whole():
    header = "(DELAYFILE /* " + "(CELL " * 2000 + '*/ (DATE "now") '
    assert len(header) > 2 * sdf_syntax._HEADER_CHUNK

    assert header_syntax(header + _CELLS) == mask_syntax(header)


def test_only_the_header_of_a_large_file_is_masked(monkeypatch):
    masked: list[int] = []
    mask = sdf_syntax.mask_syntax

    def counting(text: str) -> str:
        masked.append(len(text))
        return mask(text)

    monkeypatch.setattr(sdf_syntax, "mask_syntax", counting)
    text = '(DELAYFILE (DATE "now") ' + '(CELL (CELLTYPE "c"))\n' * 50_000 + ")\n"

    assert header_syntax(text) == '(DELAYFILE (DATE "xxx") '
    assert sum(masked) < len(text) // 100


_TOKENS = [
    "(DELAYFILE ", '(DATE "now") ', '(date "a) (CELL") ', '(DESIGN "(CELL") ',
    "// (CELL\n", "/* (CELL */ ", '(CELL (CELLTYPE "c") (DATE "in")) ', "( CELL ) ",
    ")", "(", '"', "\\(", '\\"', "(CELLTYPE ", "/*", "//", "*/", "\n", " ", "\\",
    "(CELL", "( /* c */ CELL x)", "CELL", "( ",
]  # fmt: skip


def test_any_mix_of_literals_and_cells_agrees_with_the_whole_file_mask(monkeypatch):
    draw = random.Random(12499)
    for _ in range(4000):
        text = "".join(draw.choice(_TOKENS) for _ in range(draw.randint(0, 16)))
        monkeypatch.setattr(sdf_syntax, "_HEADER_CHUNK", draw.choice([0, 2, 5, 13, 40]))
        assert header_syntax(text) == _whole_file_header(text), text
