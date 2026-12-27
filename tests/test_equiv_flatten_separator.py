"""A `klt equiv` side's ``flatten_separator`` (issue #11118).

A hierarchical netlist against a flat one whose names are ``inst/object``,
as OpenROAD writes it, pairs no register below the top by stage 1's name
matching unless both sides flatten with ``/``. Plumbing first, then
live-Yosys runs with no PDK.
"""

from __future__ import annotations

import json
import shutil

import pytest

from klayout_tools import equiv
from klayout_tools.equiv_errors import EquivError
from klayout_tools.equiv_flatten import flatten_command
from klayout_tools.equiv_report import _resolve_side
from klayout_tools.equiv_stage import stage_fingerprint
from klayout_tools.equiv_yosys import _side_prep_lines
from test_synthesize_equiv_gate import _write, _write_request

needs_yosys = pytest.mark.skipif(
    shutil.which("yosys") is None, reason="yosys is not installed"
)

# No register is a top-level port, so only its name pairs one. `n` is a plain
# combinational output for the altered-netlist case.
_HIERARCHICAL = """\
module bank (input wire clk, input wire d, output wire q, output wire n);
  assign n = ~d;
  reg r0, r1;
  always @(posedge clk) {r1, r0} <= {r0, d};
  assign q = r1;
endmodule
module mid (input wire clk, input wire d, output wire q, output wire n);
  bank u_bank (.clk(clk), .d(d), .q(q), .n(n));
endmodule
module top (input wire clk, input wire d, output wire q, output wire n);
  mid u_mid (.clk(clk), .d(d), .q(q), .n(n));
endmodule
"""

_FLAT = r"""
module top (input wire clk, input wire d, output wire q, output wire n);
  assign n = ~d;
  reg \u_mid/u_bank/r0 ;
  reg \u_mid/u_bank/r1 ;
  always @(posedge clk) begin
    \u_mid/u_bank/r0  <= d;
    \u_mid/u_bank/r1  <= \u_mid/u_bank/r0 ;
  end
  assign q = \u_mid/u_bank/r1 ;
endmodule
"""


def _side(tmp_path, **fields):
    source = _write(tmp_path / "top.v", _FLAT)
    return _resolve_side(
        {"sources": [source], "top": "top", **fields}, str(tmp_path), "gold"
    )


@pytest.mark.parametrize("separator", [".", "/"])
def test_the_separator_reaches_the_flatten_line(tmp_path, separator):
    side = _side(tmp_path, flatten_separator=separator)
    assert side["flatten_separator"] == separator
    lines = _side_prep_lines("gold", side, {}, extra_opt=True)
    assert f"flatten -separator {separator}" in lines
    assert "flatten" not in lines


def test_a_side_without_it_is_unchanged(tmp_path):
    side = _side(tmp_path)
    assert "flatten_separator" not in side
    assert flatten_command(side) == "flatten"


@pytest.mark.parametrize("value", ["", "//", "; shell", "_", 1, ["/"]])
def test_only_a_hierarchy_divider_is_accepted(tmp_path, value):
    with pytest.raises(EquivError, match="gold.flatten_separator must be"):
        _side(tmp_path, flatten_separator=value)


@pytest.mark.parametrize("side", ["gold", "gate"])
def test_a_stage_record_does_not_resume_across_a_separator_change(tmp_path, side):
    def fingerprint(**fields):
        sides = {"gold": _side(tmp_path), "gate": _side(tmp_path)}
        sides[side].update(fields)
        return stage_fingerprint(
            **sides,
            port_map={},
            effective_timeout_s=60.0,
            engine="yosys-sequential",
            engine_version="0.67",
            induction_depth=4,
            sim_backend="iverilog",
        )

    assert fingerprint() != fingerprint(flatten_separator="/")


def _cheap_separator_checks(tmp_path, recorded, requested):
    source = _write(tmp_path / "top.v", _FLAT)
    echo, fields = (
        {} if value is None else {"flatten_separator": value}
        for value in (recorded, requested)
    )
    side = {"sources": [source], "top": "top", **fields}
    report = tmp_path / "report.json"
    report.write_text(json.dumps({"gold": echo, "gate": echo}))
    result = equiv.check_equiv_report(
        str(report),
        _write_request(tmp_path / "request.json", {"gold": side, "gate": side}),
    )
    return {
        check["field"]: check["match"]
        for check in result["checks"]
        if check["field"].endswith(".flatten_separator")
    }


@pytest.mark.parametrize(
    ("recorded", "requested", "match"),
    [
        ("/", "/", True),
        ("/", None, False),
        (None, "/", False),
        ("/", ".", False),
        (".", None, True),
        (None, ".", True),
    ],
)
def test_check_compares_each_sides_effective_separator(
    tmp_path, recorded, requested, match
):
    assert _cheap_separator_checks(tmp_path, recorded, requested) == {
        "gold.flatten_separator": match,
        "gate.flatten_separator": match,
    }


def test_check_adds_no_entry_when_neither_side_gives_a_separator(tmp_path):
    assert _cheap_separator_checks(tmp_path, None, None) == {}


def _run(tmp_path, gate_text, **fields):
    request = {"engine": "yosys-sequential"}
    for side, text in (("gold", _HIERARCHICAL), ("gate", gate_text)):
        source = _write(tmp_path / f"{side}.v", text)
        request[side] = {"sources": [source], "top": "top", **fields}
    return equiv.run_equiv(_write_request(tmp_path / "request.json", request))


@needs_yosys
def test_two_levels_of_hierarchy_prove_against_slash_names(tmp_path):
    report = _run(tmp_path, _FLAT, flatten_separator="/")
    assert report["status"] == "equivalent"
    assert report["gold"]["flatten_separator"] == "/"
    # Stage 1 alone: the names pair without the register-transition check.
    assert report["transition_check"] is None


@needs_yosys
def test_the_default_divider_proves_through_the_register_map(tmp_path):
    """Stage 1 cannot pair ``u_mid.u_bank.r0`` with ``u_mid/u_bank/r0``; the
    register-transition check reads ``/`` as ``.`` and can (issue #11218)."""
    report = _run(tmp_path, _FLAT)
    assert report["status"] == "equivalent"
    assert "flatten_separator" not in report["gold"]
    check = report["transition_check"]
    assert check["status"] == "proven"
    assert check["registers"] == {"gold": 2, "gate": 2, "mapped": 2}
    assert check["hierarchy_separator_normalised"] is True


@needs_yosys
def test_an_altered_flat_netlist_is_still_rejected(tmp_path):
    altered = _FLAT.replace("assign n = ~d;", "assign n = d;")
    assert altered != _FLAT
    report = _run(tmp_path, altered, flatten_separator="/")
    assert report["status"] == "counterexample"
