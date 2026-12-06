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
