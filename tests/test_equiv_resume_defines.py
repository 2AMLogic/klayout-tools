"""`defines` in the `--resume` stage fingerprint (issue #10879).

``equiv_stage.stage_fingerprint`` decides whether an on-disk
``stage1.commit.json`` still applies to *this* request. It keyed on the
sources, the liberty and ``parameters`` but not on the per-side ``defines``
(issue #4196), which change what ``read_verilog`` elaborates just as
``parameters`` do -- so a ``--resume`` run whose defines had changed adopted
the old request's record and reported the old request's verdict.

Fingerprint-level tests first (no Yosys), then the issue's reproduction on
live Yosys. This is a sibling of ``tests/test_equiv_resume.py`` because that
file sits at its entry in ``file-size-baseline.json``; the helpers are
imported from it.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from klayout_tools.equiv import run_equiv
from klayout_tools.equiv_stage import stage_fingerprint
from test_equiv_resume import (
    _assert_verdict_identical,
    _record_path,
    _side,
    _write,
    _write_request,
)

needs_yosys = pytest.mark.skipif(
    shutil.which("yosys") is None, reason="yosys is not installed"
)

_INVERTER = """\
module top(input clk, input a, output reg y);
  always @(posedge clk) y <= ~a;
endmodule
"""

# An inverter under `-D INV`, a buffer without it. Both sides read the same
# text, so each side's `defines` selects what that side elaborates to.
_IFDEF_INVERTER = """\
module top(input clk, input a, output reg y);
`ifdef INV
  always @(posedge clk) y <= ~a;
`else
  always @(posedge clk) y <= a;
`endif
endmodule
"""

_INV = {"INV": None}

#: What ``stage_fingerprint`` returned for this exact request before #10879,
#: i.e. without any ``defines`` in the payload (with the payload of #10903).
_FINGERPRINT_WITHOUT_DEFINES = (
    "b81e519a941bf7e397cf7827b51b7f7c4e5afd75c4fc53848ac25ca827853110"
)


# --------------------------------------------------------------------------- #
# Fingerprint level (no Yosys)
# --------------------------------------------------------------------------- #


def _fingerprint(tmp_path: Path, *, gold_defines=None, gate_defines=None) -> str:
    """``stage_fingerprint`` of the ``_INVERTER`` pair under one fixed set of
    run parameters, each side carrying ``defines`` when not ``None``."""
    sides = {}
    for label, defines in (("gold", gold_defines), ("gate", gate_defines)):
        side = {
            "top": "top",
            "sources": [_write(tmp_path / f"{label}.v", _INVERTER)],
            "liberty": None,
        }
        if defines is not None:
            side["defines"] = defines
        sides[label] = side
    return stage_fingerprint(
        port_map=None,
        effective_timeout_s=60,
        engine="yosys-sequential",
        induction_depth=4,
        sim_backend="iverilog",
        engine_version=None,
        **sides,
    )


def test_fingerprint_without_defines_is_unchanged(tmp_path):
    """A request without defines keeps the fingerprint it had before
    #10879, so a record already committed without them still resumes; an
    explicit ``defines: {}`` is the same request as an omitted one."""
    assert _fingerprint(tmp_path) == _FINGERPRINT_WITHOUT_DEFINES
    assert (
        _fingerprint(tmp_path, gold_defines={}, gate_defines={})
        == _FINGERPRINT_WITHOUT_DEFINES
    )


@pytest.mark.parametrize("side", ["gold", "gate"])
def test_fingerprint_follows_each_side_defines(tmp_path, side):
    """A define on either side changes the fingerprint, and the two sides
    are keyed separately."""
    other = "gate" if side == "gold" else "gold"
    with_inv = _fingerprint(tmp_path, **{f"{side}_defines": _INV})

    assert with_inv != _fingerprint(tmp_path)
    assert with_inv != _fingerprint(tmp_path, **{f"{other}_defines": _INV})


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ({"INV": None}, {"INV": "1"}),
        ({"W": "8"}, {"W": "16"}),
        ({"INV": None}, {"INV": None, "EXTRA": None}),
    ],
    ids=["bare-vs-valued", "value", "added-name"],
)
def test_fingerprint_follows_define_values(tmp_path, before, after):
    assert _fingerprint(tmp_path, gold_defines=before) != _fingerprint(
        tmp_path, gold_defines=after
    )


def test_fingerprint_ignores_define_order(tmp_path):
    """``read_verilog`` emits defines in sorted-name order, so a reordered
    request is the same request and must keep its record."""
    assert _fingerprint(tmp_path, gold_defines={"A": None, "B": "1"}) == _fingerprint(
        tmp_path, gold_defines={"B": "1", "A": None}
    )


# --------------------------------------------------------------------------- #
# Live Yosys: the issue's reproduction
# --------------------------------------------------------------------------- #


def _request(tmp_path: Path, name: str, gold_defines, gate_defines) -> str:
    """A ``yosys-sequential`` request over the `` `ifdef `` pair, each side
    carrying ``defines`` as given (``None`` = the request omits the field).
    Every request in one ``tmp_path`` shares ``.klt/equiv/``, so a later one
    meets the record an earlier one committed."""
    sides = {}
    for label, defines in (("gold", gold_defines), ("gate", gate_defines)):
        _write(tmp_path / f"{label}.v", _IFDEF_INVERTER)
        extra = {} if defines is None else {"defines": defines}
        sides[label] = _side([f"{label}.v"], **extra)
    return _write_request(tmp_path / name, {**sides, "engine": "yosys-sequential"})


def _discard_diagnostic(report: dict) -> dict:
    return next(
        diag
        for diag in report["diagnostics"]
        if diag["code"] == "resume_stage_record_discarded"
    )


def _verdict_fields(report: dict, discard: dict) -> dict:
    """The envelope minus the discard warning, which is the one thing a
    resume that rejected its record adds over a fresh run."""
    return {
        **report,
        "diagnostics": [diag for diag in report["diagnostics"] if diag != discard],
    }


@pytest.mark.parametrize(
    ("first", "then", "first_status", "then_status"),
    [
        pytest.param(
            (_INV, _INV),
            (None, _INV),
            "equivalent",
            "counterexample",
            id="gold-define-removed",
        ),
        pytest.param(
            (_INV, _INV),
            (_INV, None),
            "equivalent",
            "counterexample",
            id="gate-define-removed",
        ),
        pytest.param(
            (None, _INV),
            (_INV, _INV),
            "counterexample",
            "equivalent",
            id="gold-define-added",
        ),
        pytest.param(
            (_INV, None),
            (_INV, _INV),
            "counterexample",
            "equivalent",
            id="gate-define-added",
        ),
        pytest.param(
            (_INV, _INV),
            ({"INV": "0"}, _INV),
            "equivalent",
            "equivalent",
            id="gold-define-value-changed",
        ),
    ],
)
@needs_yosys
def test_resume_after_a_define_change_discards_the_record(
    tmp_path, first, then, first_status, then_status
):
    """The issue's reproduction, per side and per kind of change: the first
    request commits a record; a second request whose defines differ must not
    adopt it, must say so, and must reach the verdict a fresh run reaches.
    ``gold-define-removed`` is the reported case -- before the fix it
    reported ``equivalent`` for a pair a fresh run refutes."""
    committed = run_equiv(_request(tmp_path, "first.json", *first), resume=True)
    assert committed["status"] == first_status
    assert committed["resume"]["resumed_stage"] == 0
    with open(_record_path(tmp_path), encoding="utf-8") as handle:
        assert json.load(handle)["partial"] is False

    then_path = _request(tmp_path, "then.json", *then)
    resumed = run_equiv(then_path, resume=True)

    assert resumed["resume"]["resumed_stage"] == 0
    discard = _discard_diagnostic(resumed)
    assert "fingerprint" in discard["message"]
    control = run_equiv(then_path)
    assert control["status"] == then_status
    _assert_verdict_identical(_verdict_fields(resumed, discard), control)


@needs_yosys
def test_resume_with_unchanged_defines_adopts_the_record(tmp_path):
    """A request that carries defines and did not change still resumes."""
    request_path = _request(tmp_path, "r.json", _INV, _INV)
    first = run_equiv(request_path, resume=True)
    assert first["status"] == "equivalent"
    assert first["resume"]["resumed_stage"] == 0

    resumed = run_equiv(request_path, resume=True)

    assert resumed["resume"]["resumed_stage"] == 1
    assert resumed["diagnostics"] == []
    _assert_verdict_identical(resumed, first)
