"""The SDF side of the conditional-path wrapper (issue #11246):
``functional_verification_sdf_cond_entries`` -- which ``CELL`` blocks need a
wrapper and what their ``COND`` entries carry. The fixtures are
``tests/test_functional_verification_sdf_cond_wrapper.py``'s.
"""

from __future__ import annotations

import pytest

from klayout_tools import functional_verification_sdf_cond_entries as entries
from test_functional_verification_sdf_cond_wrapper import (
    _cell,
    _four,
    _four_entries_text,
    _sdf,
)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("0.022", "0.022"),
        ("(0.022)", "0.022"),
        ("22e-3", "0.022"),
        (".022", "0.022"),
        ("(0.020:0.022:0.024)", "0.020:0.022:0.024"),
        ("(0.020::0.024)", None),
        ("(::)", None),
        ("(1)", "1"),
        ("(1:2)", None),
        ("(t)", None),
        ("(1)(2)", None),
    ],
)
def test_rvalue_keeps_numbers_and_full_triples_only(text, expected):
    assert entries._rvalue(text) == expected


def test_operands_are_one_or_two_values_after_the_two_ports():
    assert entries._rvalues("(0.022) (0.018)") == ("0.022", "0.018")
    assert entries._rvalues(" 0.022  0.018 ") == ("0.022", "0.018")
    assert entries._rvalues("(0.022)") == ("0.022",)
    assert entries._rvalues("(1) (2) (3)") is None
    assert entries._rvalues("() ()") is None


def test_a_cond_only_cell_with_no_twin_is_a_cell_to_carry():
    cells = entries._cond_cells(_sdf(_four()))
    assert len(cells) == 1
    cell = cells[0]
    assert (cell.celltype, cell.instance, cell.bare, cell.clean) == (
        "cellx",
        "u",
        False,
        True,
    )
    assert [(e.condition, e.source, e.target, e.arc) for e in cell.entries] == [
        ("~B", "A", "Y", ("A", "Y")),
        ("B", "A", "Y", ("A", "Y")),
        ("~A", "B", "Y", ("B", "Y")),
        ("A", "B", "Y", ("B", "Y")),
    ]
    assert cell.entries[0].delays == ("0.030:0.032:0.034", "0.026:0.027:0.028")


def test_a_twin_in_the_same_cell_means_nothing_to_carry():
    bare = "(IOPATH A Y (1) (1))\n      (IOPATH B Y (1) (1))"
    assert (
        entries._cond_cells(_sdf(_cell("u", _four_entries_text() + "\n      " + bare)))
        == []
    )


def test_an_empty_delay_twin_does_not_count_and_an_operandless_cond_is_ignored():
    body = _four_entries_text() + "\n      (IOPATH A Y)\n      (COND B (IOPATH A Y))"
    cells = entries._cond_cells(_sdf(_cell("u", body)))
    assert len(cells) == 1 and len(cells[0].entries) == 4 and cells[0].clean


@pytest.mark.parametrize(
    ("extra", "bare", "clean"),
    [
        ("(IOPATH A Y (1) (1))", True, True),
        ("(CONDELSE (IOPATH A Y (1) (1)))", False, False),
        ("(PORT A (1))", False, False),
    ],
)
def test_a_bare_twin_or_another_entry_form_beside_the_cond_entries_is_recorded(
    extra, bare, clean
):
    cell = entries._cond_cells(
        _sdf(_cell("u", _four_entries_text() + "\n      " + extra))
    )[0]
    assert (cell.bare, cell.clean) == (bare, clean)


def test_an_increment_clause_is_not_clean():
    cell = entries._cond_cells(
        _sdf(_cell("u", _four_entries_text(), kind="INCREMENT"))
    )[0]
    assert not cell.clean


def test_the_instance_is_read_before_the_delay_clause():
    text = _sdf(_four("sub.u")).replace("(INSTANCE sub.u)", "(INSTANCE sub.u)")
    assert entries._cond_cells(text)[0].instance == "sub.u"
    assert entries._cond_cells(_sdf(_four("*")))[0].instance == "*"


@pytest.mark.parametrize(
    ("unit", "expected"),
    [
        ("1ns", ("1ns", "1ps")),
        ("100ps", ("100ps", "100fs")),
        ("10ns", ("10ns", "10ps")),
        ("1ps", ("1ps", "1fs")),
        ("1fs", ("1fs", "1fs")),
    ],
)
def test_the_wrapper_declares_the_sdf_unit_and_a_thousandth_of_it(unit, expected):
    assert entries._precision(unit) == expected


@pytest.mark.parametrize(
    ("unit", "operands", "expected"),
    [
        ("1ns", ["0.022", "0.020:0.022:0.024"], ("1ns", "1ps")),
        ("1ns", ["0.0003:0.0004:0.0005"], ("1ns", "100fs")),
        ("1ns", ["1", "0.000001"], ("1ns", "1fs")),
        ("100ps", ["0.00001"], ("100ps", "1fs")),
        ("1ns", ["0.0000001"], None),  # finer than 1fs
        ("1fs", ["0.5"], None),
        ("1ns", ["1:-1:2"], None),  # negative
    ],
)
def test_the_precision_represents_every_operand_or_none_does(unit, operands, expected):
    assert entries._precision(unit, operands) == expected
