"""Structural pins for the FinFET bulk-policy split (issue #8801).

The opt-in ``options.finfet_bulk`` subsystem moved out of ``lvs_finfet.py``
into ``klayout_tools.lvs_finfet_bulk``, beside ``lvs_finfet_flatten`` and
``lvs_finfet_power``, so ``lvs_finfet.py`` fits the file-size ceiling and
carries no baselined mypy diagnostic. Behaviour is covered by
``tests/test_asap7_finfet.py`` and ``tests/test_asap7_stack_normalise.py``,
which import ``apply_finfet_bulk`` from ``klayout_tools.lvs_finfet`` exactly
as before; these tests pin the properties the split exists for, so a later
edit cannot quietly undo them.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from klayout_tools import lvs_finfet, lvs_finfet_bulk
from klayout_tools.lvs_base import LvsError

_SRC = Path(lvs_finfet.__file__).resolve().parent

_MOVED = (
    "BULK_POLARITIES",
    "parse_finfet_bulk",
    "apply_finfet_bulk",
    "apply_finfet_bulk_hierarchy",
    "bulk_disclosures",
    "finfet_bulk_replay_options",
)


@pytest.mark.parametrize("name", _MOVED)
def test_bulk_policy_names_are_re_exported_from_lvs_finfet(name):
    # `lvs.py`, `lvs_layout_stage.py` and the tests keep importing from
    # `klayout_tools.lvs_finfet`; each name must be the sibling's own object,
    # not a copy, so monkeypatching and `is` checks keep working.
    assert getattr(lvs_finfet, name) is getattr(lvs_finfet_bulk, name)


def _defined_names(module_file: Path) -> set[str]:
    tree = ast.parse(module_file.read_text())
    functions = {
        node.name
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    }
    assignments = {
        target.id
        for node in ast.walk(tree)
        if isinstance(node, (ast.Assign, ast.AnnAssign))
        for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
        if isinstance(target, ast.Name)
    }
    return functions | assignments


def test_lvs_finfet_re_exports_rather_than_redefines_the_bulk_policy():
    owner = _defined_names(_SRC / "lvs_finfet_bulk.py")
    former = _defined_names(_SRC / "lvs_finfet.py")
    assert owner >= set(_MOVED)
    assert not former & set(_MOVED)


def test_lvs_finfet_bulk_is_a_leaf_beside_lvs_finfet():
    # `lvs_finfet` imports `lvs_finfet_bulk`; the sibling must import nothing
    # `lvs_finfet*` back, or the split reintroduces a cycle. Checked on the
    # AST, like the import-boundary gate.
    tree = ast.parse((_SRC / "lvs_finfet_bulk.py").read_text())
    imported = [
        node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
    ]
    assert [m for m in imported if "lvs_finfet" in m] == []


@pytest.mark.parametrize(
    ("params", "key"),
    [({}, "L"), ({"L": None}, "L"), ({"L": "wide"}, "L"), ({}, "W")],
)
def test_checked_positive_refuses_a_missing_or_non_numeric_parameter(params, key):
    # The explicit `None` guard matches `_checked_nfin` and clears the mypy
    # diagnostic; a missing and a non-numeric parameter must keep raising the
    # one message the reader has always reported for both.
    card = "MM0 (model 'NMOS_RVT') in circuit 'T'"
    with pytest.raises(LvsError, match=f"has no valid {key.lower()}= parameter") as exc:
        lvs_finfet._checked_positive(params, key, card)
    assert exc.value.__cause__ is None


def test_checked_positive_accepts_numbers():
    assert lvs_finfet._checked_positive({"L": 2e-08, "W": 1.0}, "L", "card") == 2e-08
    with pytest.raises(LvsError, match="w=0.0 must be positive"):
        lvs_finfet._checked_positive({"W": 0.0}, "W", "card")
