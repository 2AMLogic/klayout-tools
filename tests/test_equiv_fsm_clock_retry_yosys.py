"""Which nets a retry of a map-based stage 1 unpairs (issue #12502), with real
Yosys and no PDK: clock logic only for a failure its clock can explain, and
under any name. The pairs are built as in ``test_equiv_fsm_clock_yosys.py``.
"""

from __future__ import annotations

import re
import shutil

import pytest

from test_equiv_fsm_clock_yosys import (
    _DONT_CARE,
    _EN,
    _RIGHT,
    _TOG,
    _WRONG,
    _cells,
    _codes,
    _gate,
    _gold,
    _report,
    _toggled,
    _unpaired,
)

pytestmark = pytest.mark.skipif(
    shutil.which("yosys") is None, reason="yosys is not installed on this machine"
)

_IDX_PORTS = ", input idx, output z"
#: What the gold and the gate compute ``tog`` from, each from a toggling
#: register of its own name. An `x` could reach the gold's only by an index
#: or a divisor that cannot occur, or from an unused default.
_NEVER_X = {
    "index": ("  wire [1:0] w = {~a, a};\n  wire tog = w[idx];\n", "b ^ idx"),
    "division": ("  wire [1:0] w = {a, a};\n  wire tog = ~(w / 3);\n", "~b"),
    "default": (
        "  reg tog;\n  always @* case (idx)\n    1'b0: tog = a;\n"
        "    1'b1: tog = ~a;\n    default: tog = 1'bx;\n  endcase\n",
        "b ^ idx",
    ),
}


def _only_tog_relates(kind: str, enable: str, dont_care: bool) -> tuple[str, str]:
    """A pair that needs the one for ``tog``, and a retry for ``n``."""

    gold_tog, gate_tog = _NEVER_X[kind]
    plain = (
        "  reg r; always @(posedge clk or posedge rst)"
        " if (rst) r <= 1'b0; else r <= d[0];\n"
    )
    x = _DONT_CARE if dont_care else ""
    gold = _gold(
        f"{_TOG.replace('tog', 'a')}{plain}{gold_tog}"
        "  wire n = r & d[1];\n  assign z = n;\n"
        f"  wire en = {x}(state == 2'd1 && tog);\n",
        ports=_IDX_PORTS,
    )
    gate = _gate(
        f"{_TOG.replace('tog', 'b')}{plain}  wire tog = {gate_tog};\n"
        "  wire n = r | d[1];\n  assign z = n & r & d[1];\n"
        f"  wire en = ({enable}) & tog;\n",
        ports=_IDX_PORTS,
    )
    return gold, gate


@pytest.mark.parametrize("kind", _NEVER_X)
def test_an_unrelated_failure_leaves_the_clock_logic_paired(tmp_path, kind):
    """Only ``n`` fails the first pass, so the retry unpairs nothing else."""

    report = _report(tmp_path, *_only_tog_relates(kind, _RIGHT, dont_care=False))

    assert report["status"] == "equivalent"
    assert _unpaired(report) == ["n"]
    assert _cells(report) == (9, 9)
    assert report["reset_check"]["status"] == "proven"


@pytest.mark.parametrize("enable", [_RIGHT, _WRONG], ids=["right", "wrong"])
@pytest.mark.parametrize("kind", ["index", "division"])
def test_a_select_or_division_that_is_always_defined_stays_paired(
    tmp_path, kind, enable
):
    """Here ``q`` fails too, as the gold leaves ``en`` undefined."""

    report = _report(tmp_path, *_only_tog_relates(kind, enable, dont_care=True))

    assert _unpaired(report) == ["en", "n"]
    if enable == _RIGHT:
        assert report["status"] == "equivalent"
        assert report["reset_check"]["status"] == "proven"
    else:
        assert report["status"] == "inconclusive"
        assert report["coverage"]["equiv_cells"]["unproven"] == 2


@pytest.mark.parametrize("enable", [_RIGHT, _WRONG], ids=["right", "wrong"])
@pytest.mark.parametrize("name", [r"\0en", r"\$en", r"\\en"])
def test_an_escaped_enable_name_is_unpaired(tmp_path, name, enable):
    """Yosys keeps the escape of these names in its log and its JSON."""

    pair = [
        re.sub(r"\ben\b", lambda _: f"{name} ", rtl)
        for rtl in _toggled(enable, dont_care=True)
    ]
    report = _report(tmp_path, *pair)

    assert report["status"] == ("equivalent" if enable == _RIGHT else "inconclusive")
    assert _unpaired(report) == [name]


@pytest.mark.parametrize("name", [r"\0en", r"\$en"])
def test_an_escaped_output_port_stays_paired(tmp_path, name):
    pair = [
        re.sub(r"\ben\b", lambda _: f"{name} ", rtl)
        for rtl in _toggled(_RIGHT, dont_care=True, ports=_EN)
    ]
    report = _report(tmp_path, *pair)

    assert report["status"] == "inconclusive"
    assert _unpaired(report) == []
    assert "fsm_clock_reads_output_port" in _codes(report)
