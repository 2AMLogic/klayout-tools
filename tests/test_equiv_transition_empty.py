"""A comparison circuit that asserts nothing is never a proof (issue #8185).

Split out of ``tests/test_equiv_transition.py`` to keep that module under the
500-line governed-source limit: the Yosys-driven verdicts and the shared fake
live there, and this module reuses them. See c23cf8451 for the refusal itself.
"""

from __future__ import annotations

import pytest

from klayout_tools.equiv_transition import (
    ANALYSIS_JSON,
    ANALYSIS_LOG,
    ANALYSIS_SCRIPT,
    MITER_JSON,
    PROOF_LOG,
    PROOF_SCRIPT,
)
from test_equiv_transition import _FakeYosys, _run_outcome

pytestmark = pytest.mark.usefixtures("frozen_transition_clock")

_EMPTY_DESIGN = {
    "modules": {
        side: {
            "ports": {
                "a": {"direction": "input", "bits": [2]},
                "b": {"direction": "input", "bits": [3]},
            },
            "cells": {
                "w": {
                    "type": kind,
                    "port_directions": {"A": "input", "B": "input", "Y": "output"},
                    "connections": {"A": [2], "B": [3], "Y": [4]},
                }
            },
            "netnames": {
                name: {"hide_name": 0, "bits": [bit]}
                for name, bit in (("a", 2), ("b", 3), ("w", 4))
            },
        }
        for side, kind in (("gold", "$_AND_"), ("gate", "$_OR_"))
    }
}


def test_driver_refuses_to_prove_an_empty_comparison_circuit(tmp_path):
    fake = _FakeYosys(
        "SAT proof finished - no model found: SUCCESS!\n", design=_EMPTY_DESIGN
    )

    outcome = _run_outcome(tmp_path, fake)

    assert fake.scripts == [ANALYSIS_SCRIPT]
    assert outcome.status == "unsupported"
    assert outcome.block["status"] == "unsupported"
    assert "the comparison circuit asserts nothing" in outcome.block["reason"]
    assert outcome.block["violations"] is None
    assert outcome.diagnostic["severity"] == "info"
    assert outcome.diagnostic["code"] == "equiv_transition_unsupported"
    assert (outcome.miter_path, outcome.script_path, outcome.log_path) == (
        None,
        None,
        None,
    )
    assert outcome.elapsed_s == 0.5
    for name in (ANALYSIS_SCRIPT, ANALYSIS_LOG, ANALYSIS_JSON):
        assert (tmp_path / name).is_file()
    for name in (MITER_JSON, PROOF_SCRIPT, PROOF_LOG):
        assert not (tmp_path / name).exists()
