"""Structure of the shared Liberty reader split (issue #8444).

``klayout_tools.liberty_parse`` is the one real Liberty parser, moved to
shared core so ``synthesize`` reads it without a cross-verb edge; the
unit-normalised ``Table`` / ``CellData`` loader moved to
``klayout_tools.liberty_cells``; ``liberty_compare`` keeps re-exporting
every name it was imported for. ``scripts/check_import_boundaries.py``
gates the group membership and the retired edge -- these tests pin the two
properties that gate does not see.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

from klayout_tools import liberty_cells, liberty_compare, liberty_parse


def test_parser_module_imports_stdlib_only():
    """No ``klayout_tools`` import of any kind: the parser must stay
    importable from every verb group, which is what lets ``synthesize``
    read Liberty without importing the ``characterize`` group."""
    tree = ast.parse(Path(liberty_parse.__file__).read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert node.level == 0, "relative import pulls in klayout_tools"
            assert node.module == "__future__" or (
                node.module.split(".")[0] in sys.stdlib_module_names
            ), f"non-stdlib import: {node.module}"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] in sys.stdlib_module_names


def test_compare_module_re_exports_the_split_names():
    """``liberty_compare`` stays the import path its callers and tests use:
    every re-export is the split module's own object, and the historical
    ``LibertyCompareError`` is the parser's ``LibertyParseError``."""
    assert liberty_compare.LibertyCompareError is liberty_parse.LibertyParseError
    assert liberty_compare.Group is liberty_parse.Group
    assert liberty_compare.parse_liberty is liberty_parse.parse_liberty
    assert liberty_compare.parse_liberty_text is liberty_parse.parse_liberty_text
    assert liberty_compare.TIMING_FIELDS is liberty_cells.TIMING_FIELDS
    assert liberty_compare.POWER_FIELDS is liberty_cells.POWER_FIELDS
    assert liberty_compare.Table is liberty_cells.Table
    assert liberty_compare.CellData is liberty_cells.CellData
    assert liberty_compare.load_cells is liberty_cells.load_cells


# --------------------------------------------------------------------------- #
# Opt-in strict mode (issues #9384 and #12593)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("value", ['"A', 'A"'])
@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_strict_unmatched_quote_names_the_original_line(value, newline):
    text = newline.join(
        [
            "library (x) {",
            '  /* a stray "',
            "     in a comment */",
            "  related_pin : \\",
            f"    {value};",
            "}",
        ]
    )
    assert liberty_parse.parse_liberty_text(text).attributes["related_pin"] == "A"
    with pytest.raises(liberty_parse.LibertyParseError) as refused:
        liberty_parse.parse_liberty_text(text, source="bad.lib", strict=True)
    assert str(refused.value) == "'bad.lib': unmatched double quote on line 5"


def test_strict_quotes_respect_escapes_comments_and_continuations():
    text = r"""library ("x") {
  /* " */
  comment : "a \"quote\" and \
literal /* text */";
  values ("a\\", "b");
}"""
    library = liberty_parse.parse_liberty_text(text, strict=True)
    assert library.attributes["comment"] == r"a \"quote\" and  literal /* text */"
    assert library.complex_attributes["values"] == ["a\\\\", "b"]


def test_strict_unmatched_quote_cannot_pair_with_one_on_a_later_line():
    text = 'library (x) {\n  values ("first,\n    second");\n}'
    with pytest.raises(
        liberty_parse.LibertyParseError, match="unmatched double quote on line 2"
    ):
        liberty_parse.parse_liberty_text(text, strict=True)


_BEFORE_GROUP = (
    "library (x) {\n cell (A) {\n area : 0.23\n pg_pin (VDD) { a : 1 ; }\n }\n}\n"
)
_BEFORE_CLOSE = 'library (x) {\n cell (A) {\n area : "0.23"\n }\n}\n'
_INTO_NEXT = "library (x) {\n cell (A) {\n area : 0.23\n direction : input;\n }\n}\n"
_COMPLEX = 'library (x) {\n capacitive_load_unit (1, pf)\n time_unit : "1ns";\n}\n'
_COMPLEX_AT_CLOSE = "library (x) {\n cell (A) {\n capacitance (1)\n }\n}\n"


@pytest.mark.parametrize(
    "text",
    [_BEFORE_GROUP, _BEFORE_CLOSE, _INTO_NEXT, _COMPLEX, _COMPLEX_AT_CLOSE],
    ids=["before-group", "before-close", "into-next", "complex", "complex-at-close"],
)
def test_strict_mode_requires_the_semicolon_the_default_forgives(text):
    """Each text parses in the default mode and is refused in strict mode,
    naming the attribute and the group it sits in."""
    liberty_compare.parse_liberty_text(text)
    with pytest.raises(liberty_compare.LibertyCompareError) as refused:
        liberty_compare.parse_liberty_text(text, strict=True)
    assert "is missing its terminating ';'" in str(refused.value)


def test_lenient_mode_keeps_the_last_duplicate_and_strict_refuses_it():
    text = (
        "library (x) {\n cell (A) {\n area : 1;\n area : 2;"
        "\n values (1);\n values (2);\n }\n}\n"
    )
    cell = liberty_compare.parse_liberty_text(text).children("cell")[0]
    assert cell.attributes == {"area": "2"} and cell.complex_attributes == {
        "values": ["2"]
    }
    with pytest.raises(
        liberty_compare.LibertyCompareError, match="duplicate attribute 'area'"
    ):
        liberty_compare.parse_liberty_text(text, strict=True)


def test_strict_mode_keeps_repeated_groups_and_repeated_simple_attributes():
    """``timing()`` groups stay distinct, and a simple attribute Liberty lets
    repeat (``related_pin``, a bundle's ``pins``) keeps every value rather than
    being called a duplicate."""
    text = """library (x) {
 cell (A) {
  bundle (B) { pins : "A1, A2"; pins : "A3"; }
  pin (Y) {
   timing () { related_pin : "A1"; related_pin : "A2"; }
   timing () { related_pin : "A1"; when : "!A1"; }
  }
 }
}
"""
    cell = liberty_parse.parse_liberty_text(text, strict=True).children("cell")[0]
    assert cell.children("bundle")[0].attributes["pins"] == "A1, A2, A3"
    arcs = cell.children("pin")[0].children("timing")
    assert [arc.attributes["related_pin"] for arc in arcs] == ["A1, A2", "A1"]


def test_strict_error_names_its_group_and_attribute():
    with pytest.raises(liberty_parse.LibertyParseError) as refused:
        liberty_parse.parse_liberty_text(_INTO_NEXT, source="bad.lib", strict=True)
    error = refused.value
    expected = "attribute 'area' in library(x)/cell(A) is missing its terminating ';'"
    assert str(error) == f"'bad.lib': {expected}"
    assert (error.group, error.attribute) == ("library(x)/cell(A)", "area")


@pytest.mark.parametrize(
    "text, group",
    [
        ("library (x) {\n cell (A) {\n area : 1;\n", "library(x)/cell(A)"),
        ("library (x) {\n cell (A) {\n area : 1;\n }\n", "library(x)"),
    ],
    ids=["cell", "library"],
)
def test_unclosed_group_is_refused_in_both_modes(text, group):
    for strict in (False, True):
        with pytest.raises(liberty_parse.LibertyParseError) as refused:
            liberty_parse.parse_liberty_text(text, strict=strict)
        assert "is never closed" in str(refused.value)
        assert refused.value.group == group


def test_parse_liberty_passes_strict_through(tmp_path):
    path = tmp_path / "x.lib"
    path.write_text(_BEFORE_CLOSE)
    assert liberty_parse.parse_liberty(path).args == ["x"]
    with pytest.raises(liberty_parse.LibertyParseError):
        liberty_parse.parse_liberty(path, strict=True)


# A multi-supply library as a vendor ships it: every attribute below is valid
# Liberty that repeats within one group, and none of it is what ``klt
# characterize`` writes (the review of issue #9384's strict mode).
_VENDOR_SHAPED = """library (v) {
 voltage_map (VPWR, 1.8);
 voltage_map (VGND, 0.0);
 define (drive_strength, cell, string);
 define (is_isolation, cell, boolean);
 define_group (cell_class, cell);
 define_group (pin_class, pin);
 define_cell_area (bond_pads, pad_slot);
 define_cell_area (macros, macro_slot);
 power_supply () { power_rail (VPWR, 1.8); power_rail (VGND, 0.0); }
 wire_load (small) { fanout_length (1, 0.5); fanout_length (2, 1.0); }
 wire_load_selection (by_area) {
  wire_load_from_area (0, 100, small);
  wire_load_from_area (100, 1000, small);
 }
 cell (ff) {
  pin_opposite ("Q", "QN");
  pin_opposite ("Q2", "QN2");
  pin_equal ("Q", "Q2");
  pin_equal ("QN", "QN2");
  rail_connection (vdd_conn, VPWR);
  rail_connection (gnd_conn, VGND);
 }
}
"""


def _vendor_shaped(strict: bool):
    return liberty_parse.parse_liberty_text(_VENDOR_SHAPED, strict=strict)


def test_strict_mode_accepts_the_complex_attributes_a_vendor_library_repeats():
    """Each of these is valid Liberty; strict mode keeps every argument, in
    order, in the one flat ``list[str]`` ``complex_attributes`` declares --
    never the ``repr`` of two lists."""
    library = _vendor_shaped(strict=True)
    cell = library.children("cell")[0]
    [power_supply] = library.children("power_supply")
    [wire_load] = library.children("wire_load")
    [selection] = library.children("wire_load_selection")
    assert library.complex_attributes["voltage_map"] == ["VPWR", "1.8", "VGND", "0.0"]
    assert library.complex_attributes["define"] == [
        "drive_strength",
        "cell",
        "string",
        "is_isolation",
        "cell",
        "boolean",
    ]
    assert library.complex_attributes["define_group"] == [
        "cell_class",
        "cell",
        "pin_class",
        "pin",
    ]
    assert library.complex_attributes["define_cell_area"] == [
        "bond_pads",
        "pad_slot",
        "macros",
        "macro_slot",
    ]
    assert power_supply.complex_attributes["power_rail"] == [
        "VPWR",
        "1.8",
        "VGND",
        "0.0",
    ]
    assert wire_load.complex_attributes["fanout_length"] == ["1", "0.5", "2", "1.0"]
    assert selection.complex_attributes["wire_load_from_area"] == [
        "0",
        "100",
        "small",
        "100",
        "1000",
        "small",
    ]
    assert cell.complex_attributes["pin_opposite"] == ["Q", "QN", "Q2", "QN2"]
    assert cell.complex_attributes["pin_equal"] == ["Q", "Q2", "QN", "QN2"]
    assert cell.complex_attributes["rail_connection"] == [
        "vdd_conn",
        "VPWR",
        "gnd_conn",
        "VGND",
    ]


def test_repeated_complex_attributes_stay_lists_in_every_group():
    """The type ``Group`` declares holds for every stored complex attribute,
    so a reader of one never meets a ``str``."""

    def walk(group):
        yield group
        for child in group.groups:
            yield from walk(child)

    for group in walk(_vendor_shaped(strict=True)):
        for name, args in group.complex_attributes.items():
            assert isinstance(args, list), (group.kind, name)
            assert all(isinstance(arg, str) for arg in args), (group.kind, name)


def test_lenient_mode_still_keeps_the_last_of_a_repeated_attribute():
    """The default mode is unchanged for the attributes strict mode merges."""
    library = _vendor_shaped(strict=False)
    assert library.complex_attributes["voltage_map"] == ["VGND", "0.0"]
    assert library.complex_attributes["define"] == ["is_isolation", "cell", "boolean"]


@pytest.mark.parametrize(
    "line",
    [
        "capacitive_load_unit (1, pf); capacitive_load_unit (1, ff);",
        "time_unit : 1ns; time_unit : 1ps;",
        "voltage_map (VPWR, 1.8); voltage_map (VPWR, 1.2); nom_voltage : 1; "
        "nom_voltage : 2;",
    ],
    ids=["complex-singleton", "simple-singleton", "singleton-after-repeatable"],
)
def test_strict_mode_still_refuses_a_repeated_singleton(line):
    """Widening the repeatable set does not make a duplicate of any other
    attribute acceptable, and the error names the one that is."""
    text = f"library (v) {{\n {line}\n}}\n"
    liberty_parse.parse_liberty_text(text)
    with pytest.raises(liberty_parse.LibertyParseError) as refused:
        liberty_parse.parse_liberty_text(text, strict=True)
    assert refused.value.group == "library(v)"
    assert refused.value.attribute in {
        "capacitive_load_unit",
        "time_unit",
        "nom_voltage",
    }
    assert f"duplicate attribute '{refused.value.attribute}'" in str(refused.value)


def test_a_repeatable_name_is_a_repeat_only_within_its_own_form_and_group():
    """A simple and a complex attribute of one name are different attributes,
    and the same name in two groups is not a repeat at all."""
    text = (
        "library (v) {\n define : x;\n define (a, b, c);\n"
        " cell (one) { pin_equal (A, B); }\n cell (two) { pin_equal (C, D); }\n}\n"
    )
    library = liberty_parse.parse_liberty_text(text, strict=True)
    assert library.attributes["define"] == "x"
    assert library.complex_attributes["define"] == ["a", "b", "c"]
    assert [c.complex_attributes["pin_equal"] for c in library.children("cell")] == [
        ["A", "B"],
        ["C", "D"],
    ]
