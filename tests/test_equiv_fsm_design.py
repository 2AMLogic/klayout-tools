"""What a map-based ``klt equiv`` proof reads from the paired design (issue
#10176): which plans, refusals and aliases
:func:`klayout_tools.equiv_fsm_design.plan_proof` produces from a minimal
analysis export. No Yosys; ``tests/test_equiv_fsm_encoding_soundness_yosys.py``
runs the proofs themselves.
"""

from __future__ import annotations

import pytest

from klayout_tools.equiv_fsm_design import MODULE, _analysis_coverage, plan_proof


def _paired(cells: dict, netnames: dict | None = None, ports=()) -> dict:
    """A minimal analysis export: one recoded register ``state`` compared by
    ``$eqx``, plus ``cells`` and ``netnames``."""

    compare = {
        "type": "$eqx",
        "port_directions": {"A": "input", "B": "input", "Y": "output"},
        "connections": {"A": [2], "B": [3], "Y": [9]},
    }
    base = {
        "state_gold": {"bits": [2]},
        "state_decoded": {"bits": [3]},
        "state_encoded": {"bits": [4]},
        "state_gate": {"bits": [5]},
    }
    module = {
        "ports": {f"in{bit}": {"direction": "input", "bits": [bit]} for bit in ports},
        "netnames": {**base, **(netnames or {})},
        "cells": {"cmp": compare, **cells},
    }
    return {"modules": {"equiv_reset": module}}


def _flop(kind: str, reset: int, **parameters) -> dict:
    port = "ARST" if kind.startswith("$adff") else "R"
    return {"type": kind, "connections": {port: [reset]}, "parameters": parameters}


@pytest.mark.parametrize(
    ("cells", "reason"),
    [
        ({"a": _flop("$dffsr", 6)}, "has a reset this check does not read"),
        (
            {"a": _flop("$_DFF_PP0_", 6), "b": _flop("$_DFF_PN0_", 6)},
            "opposite polarity",
        ),
        # An internal reset net, and the gate's own: neither is the gold's input.
        ({"a_gold": _flop("$_DFF_PP0_", 8)}, "no reset contract"),
        ({"a_gate": _flop("$_DFF_PP0_", 6)}, "no reset contract"),
        # A reset, but nothing drives the re-encoded value.
        ({"a_gold": _flop("$_DFF_PP0_", 6)}, "cannot be isolated"),
    ],
)
def test_a_pair_the_proof_cannot_cover_is_inconclusive(cells, reason):
    status, why = plan_proof(_paired(cells, ports=[6]), ("state",), ["state"])
    assert status == "inconclusive"
    assert reason in why


def test_a_recoded_register_the_pairing_does_not_compare_is_inconclusive():
    document = _paired({})
    del document["modules"]["equiv_reset"]["netnames"]["state_decoded"]
    status, why = plan_proof(document, ("state",), ["state"])
    assert status == "inconclusive" and "does not compare" in why


@pytest.mark.parametrize(
    ("signals", "encoders"), [(("absent",), ["state"]), (("state",), [])]
)
def test_a_mismatch_between_reported_and_exported_encoders_is_inconclusive(
    signals, encoders
):
    status, why = plan_proof(_paired({}), signals, encoders)
    assert status == "inconclusive" and "encoders reported by equiv_make" in why


def test_a_map_that_recodes_nothing_is_inconclusive():
    status, why = plan_proof(_paired({}), ("absent",), [])
    assert status == "inconclusive" and "re-encoded no state register" in why


def test_the_plan_aliases_the_nets_the_proof_constrains():
    decode = {
        "type": "$not",
        "port_directions": {"A": "input", "Y": "output"},
        "connections": {"A": [5], "Y": [4]},
    }
    # The gold's input is held; the gate's own net must be implied by it.
    document = _paired(
        {
            "a_gold": _flop("$adff", 7, ARST_POLARITY="0"),
            "b_gate": _flop("$adff", 8, ARST_POLARITY="0"),
            "d": decode,
        },
        ports=[7],
    )

    plan = plan_proof(document, ("state",), ["state"])

    assert plan.signals == ["state"]
    assert plan.resets == {"in7": "0"}
    assert plan.reset_nets == {"klt_reset_0": "0"}
    assert plan.implied_nets == {"klt_implied_0": "0"}
    assert plan.faithful == [("klt_encoded_0", "klt_gate_0")]
    isolated = document["modules"]["klt_fsm_map"]
    assert list(isolated["cells"]) == ["d"]
    assert isolated["ports"]["klt_state"]["bits"] == [5]


def test_reset_coverage_counts_only_paired_inputs_and_actual_assertions():
    # The synthetic export compares state with $eqx but has no $assert.
    # The second input has no pairing and cannot reduce the non-input count.
    module = _paired({}, ports=[7, 8])["modules"][MODULE]
    log = (
        "2. Executing EQUIV_MAKE pass.\n"
        "Presumably equivalent wires: state_gold (a), state_decoded (b) -> state\n"
        "Presumably equivalent wires: in7_gold (c), in7_gate (d) -> in7\n"
    )
    assert _analysis_coverage(module, log) == {
        "paired_signals": 2,
        "non_input_pairs": 1,
        "asserted": 0,
    }
    for unreadable in ("", log + "Presumably equivalent wires: truncated"):
        assert _analysis_coverage(module, unreadable) == {
            "paired_signals": None,
            "non_input_pairs": None,
            "asserted": 0,
        }
    module["ports"]["in7"] = {}
    assert _analysis_coverage(module, log) == {
        "paired_signals": 2,
        "non_input_pairs": None,
        "asserted": 0,
    }
