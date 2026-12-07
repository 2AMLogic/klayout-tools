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
# Opt-in strict mode (issue #9384): the two defects the default tolerates
# --------------------------------------------------------------------------- #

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


def test_strict_mode_keeps_repeated_groups_and_repeatable_attributes():
    """``timing()`` groups stay distinct, and the two attributes Liberty lets
    repeat keep every value rather than being called duplicates."""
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
