"""``reset_check.coverage`` counted from a paired export and its logs (issue
#12453), without Yosys. ``tests/test_equiv_fsm_coverage_yosys.py`` runs the
engine."""

from __future__ import annotations

import pytest

from klayout_tools.equiv_fsm_coverage import analysis_coverage, imported_conditions

_LOG = """\
2. Executing EQUIV_MAKE pass.
Presumably equivalent wires: in_gold (a), in_gate (b) -> in
Presumably equivalent wires: p_gold (c), p_gate (d) -> p
Presumably equivalent wires: q_gold (c), q_gate (d) -> q
"""


def _compare(gold: int, gate: int, result: int, enable: str | int = "1") -> dict:
    nets = {"A": [gold], "B": [gate], "Y": [result]}
    return {
        f"eqx{result}": {"type": "$eqx", "connections": nets},
        f"assert{result}": {
            "type": "$assert",
            "connections": {"A": [result], "EN": [enable]},
        },
    }


def _module(cells: dict) -> dict:
    """``in`` is an input; ``p`` and ``q`` name one net on each side."""
    bits = {"in": 2, "in_gold": 2, "in_gate": 2, "p_gold": 3, "q_gold": 3}
    bits |= {"p_gate": 4, "q_gate": 4, "$a": 10, "$b": 11, "$c": 12}
    return {
        "ports": {
            "in": {"direction": "input", "bits": [2]},
            "p": {"direction": "output", "bits": [3]},
        },
        "netnames": {name: {"bits": [bit]} for name, bit in bits.items()},
        "cells": cells,
    }


def _counts(cells: dict, imported: set[str] | None) -> tuple:
    return tuple(analysis_coverage(_module(cells), _LOG).block(imported).values())


def test_each_pair_needs_an_assertion_of_its_own():
    one = _compare(3, 4, 10)
    both = one | _compare(3, 4, 11)
    assert _counts({}, set()) == (3, 2, 0, 0)
    assert _counts(one, {"$a"}) == (3, 2, 1, 1)
    assert _counts(both, {"$a", "$b"}) == (3, 2, 2, 2)
    assert _counts(both, {"$a"}) == (3, 2, 2, 1)
    assert _counts(both, None) == (3, 2, 2, None)


@pytest.mark.parametrize(
    "other",
    [
        _compare(3, 9, 12),  # not the two wires of a pair
        _compare(3, 4, 12, enable=7),  # only asserted some of the time
        {"s": {"type": "$assert", "connections": {"A": [12], "EN": ["1"]}}},
        {"s": {"type": "$check", "connections": {"A": [12], "EN": ["1"]}}},
    ],
)
def test_an_assertion_that_compares_no_pair_is_not_counted(other):
    both = _compare(3, 4, 10) | _compare(3, 4, 11)
    assert _counts(both | other, {"$a", "$b", "$c", "1'1"}) == (3, 2, 2, 2)
    # It must not stand in for a comparison the proof did not import either.
    assert _counts(both | other, {"$a", "$c", "1'1"}) == (3, 2, 2, 1)


def test_a_surplus_comparison_of_one_pair_does_not_add_to_the_count():
    """A cell named alike on both sides compares its inputs, paired or not."""
    cells = _compare(3, 4, 10) | _compare(3, 4, 11) | _compare(3, 4, 12)
    assert _counts(cells, {"$a", "$b", "$c"}) == (3, 2, 2, 2)


def test_missing_evidence_is_null():
    cells = _compare(3, 4, 10)
    unknown = (None, None, None, None)
    for log in ("", _LOG + "Presumably equivalent wires: truncated"):
        coverage = analysis_coverage(_module(cells), log)
        assert tuple(coverage.block({"$a"}).values()) == unknown
    module = _module(cells)
    del module["netnames"]["q_gate"]
    coverage = analysis_coverage(module, _LOG)
    assert tuple(coverage.block({"$a"}).values()) == (3, None, None, None)


def test_imports_are_distinct_conditions_of_a_complete_setup():
    step = (
        "Import proof for assert: $a when 1'1.\n"
        "Import proof for assert: $src#sampled$63 when $and$62.\n"
    )
    done = "Solving problem with 12 variables and 34 clauses..\n"
    assert imported_conditions(step * 3 + done) == {"$a", "$src#sampled$63"}
    assert imported_conditions(done + step) == set()
    assert imported_conditions(step) is None
    assert imported_conditions("Import proof for assert: ???\n" + done) is None
