"""``request.latch_map``'s single-control keys on real engines (issue
#11072): the issue's reproducer on gf180mcu, a truth-table simulation against
the library's own Verilog models, and sky130's reset latches. The fixture
tests live in ``test_synthesize_latch_map_reset_set.py``."""

from __future__ import annotations

import json
import os
import shutil
import subprocess

import pytest

from klayout_tools import synthesize, synthesize_driving_cell
from klayout_tools.cli import main
from klayout_tools.synthesize import SynthesizeError
from test_synthesize import _write_request
from test_synthesize_arithmetic import _synth_script_path, requires_engine
from test_synthesize_latch_map import _REAL_SKY130_VARIANT, requires_latch_engine
from test_synthesize_latch_map_invert_enable import _CONNECTION_RE, _INSTANCE_RE
from test_synthesize_latch_map_polarity import _find_real_library_variant

# --------------------------------------------------------------------------- #
# Real engines
# --------------------------------------------------------------------------- #

_GF180_9T5V0 = "gf180mcu_fd_sc_mcu9t5v0"
_REAL_GF180_9T5V0_VARIANT = _find_real_library_variant(_GF180_9T5V0)
requires_gf180_9t5v0 = pytest.mark.skipif(
    _REAL_GF180_9T5V0_VARIANT is None,
    reason="needs an installed gf180mcu_fd_sc_mcu9t5v0 liberty",
)
_GF180_MODELS = (
    []
    if _REAL_GF180_9T5V0_VARIANT is None
    else [
        os.path.join(
            _REAL_GF180_9T5V0_VARIANT[0],
            _REAL_GF180_9T5V0_VARIANT[1],
            "libs.ref",
            _GF180_9T5V0,
            "verilog",
            name,
        )
        for name in ("primitives.v", "gf180mcu_fd_sc_mcu9t5v0.v")
    ]
)
requires_models = pytest.mark.skipif(
    not (shutil.which("iverilog") and shutil.which("vvp"))
    or not all(os.path.isfile(path) for path in _GF180_MODELS),
    reason="needs iverilog and the gf180mcu Verilog cell models",
)

#: The issue's reproducer: an active-low enable with an active-high reset.
_RESET_RTL = """
module lat (input clk, input rst, input d, output reg q);
  always @* if (rst) q = 1'b0; else if (!clk) q = d;
endmodule
"""
_SET_RTL = """
module lat (input clk, input set, input d, output reg q);
  always @* if (set) q = 1'b1; else if (!clk) q = d;
endmodule
"""
#: A parameterized multi-bit latch: one primitive per bit.
_WIDE_RESET_RTL = """
module lat #(parameter W = 3) (
  input clk, input rst, input [W-1:0] d, output reg [W-1:0] q
);
  always @* if (rst) q = {W{1'b0}}; else if (!clk) q = d;
endmodule
"""
#: sky130 has active-high-enable latches with an active-low reset only, so
#: one design with a reset of each polarity exercises both of a key's rules.
#: A latch with both a reset and a set, as a priority chain: Yosys reduces
#: it to a plain `$_DLATCH_N_` with gating logic, which `negative` maps.
_BOTH_CONTROLS_RTL = """
module lat (
  input clk, input rst, input set, input d, output reg q
);
  always @* if (rst) q = 1'b0; else if (set) q = 1'b1; else if (!clk) q = d;
endmodule
"""
_SKY130_BOTH_RESETS_RTL = """
module lat (
  input clk, input rst, input rstn, input d, output q_hi, output q_lo
);
  reg hi, lo;
  always @* if (rst) hi = 1'b0; else if (clk) hi = d;
  always @* if (!rstn) lo = 1'b0; else if (clk) lo = d;
  assign q_hi = hi;
  assign q_lo = lo;
endmodule
"""
_GF180_RESET = {
    "cell": "gf180mcu_fd_sc_mcu9t5v0__latrnq_1",
    "enable": "E",
    "data": "D",
    "q": "Q",
    "reset": "RN",
    "invert_enable": True,
}
_GF180_SET = {
    "cell": "gf180mcu_fd_sc_mcu9t5v0__latsnq_1",
    "enable": "E",
    "data": "D",
    "q": "Q",
    "set": "SETN",
    "invert_enable": True,
}
#: Each gf180mcu entry under the key of the other kind: the same control
#: pin, named for that kind.
_GF180_SET_AS_RESET = {**_GF180_SET, "reset": _GF180_SET["set"]}
del _GF180_SET_AS_RESET["set"]
_GF180_RESET_AS_SET = {**_GF180_RESET, "set": _GF180_RESET["reset"]}
del _GF180_RESET_AS_SET["reset"]
_GF180_PLAIN = {
    "cell": "gf180mcu_fd_sc_mcu9t5v0__latq_1",
    "enable": "E",
    "data": "D",
    "q": "Q",
    "invert_enable": True,
}
_SKY130_RESET = {
    "cell": "sky130_fd_sc_hd__dlrbp_1",
    "enable": "GATE",
    "data": "D",
    "q": "Q",
    "reset": "RESET_B",
}


def _request_path(tmp_path, monkeypatch, latch_map, rtl, library):
    variant = {
        _GF180_9T5V0: _REAL_GF180_9T5V0_VARIANT,
        "sky130_fd_sc_hd": _REAL_SKY130_VARIANT,
    }[library]
    monkeypatch.setenv("PDK_ROOT", variant[0])
    monkeypatch.setenv("PDK", variant[1])
    (tmp_path / "lat.v").write_text(rtl)
    return _write_request(
        tmp_path / "request.json",
        {
            "sources": ["lat.v"],
            "hdl_toplevel": "lat",
            "pdk": {"cell_library": library},
            "latch_map": latch_map,
        },
    )


def _synthesized(tmp_path, monkeypatch, capsys, latch_map, rtl, library=_GF180_9T5V0):
    """``klt synthesize`` on ``rtl`` with ``latch_map``, asserted to exit 0;
    the JSON report."""
    request_path = _request_path(tmp_path, monkeypatch, latch_map, rtl, library)
    exit_code = main(["synthesize", request_path, "--format", "json"])
    assert exit_code == 0, capsys.readouterr().err
    return json.loads(capsys.readouterr().out)


def _assert_mapped(report, key, entry, count=1):
    """``entry``'s latch reached the library: none left, only library cells,
    the cell counted ``count`` times, the entry echoed under ``key``."""
    counts = report["instance_counts_by_type"]
    prefix = entry["cell"].split("__")[0] + "__"
    assert report["structural"]["latches"] == 0
    assert report["structural"]["has_critical"] is False
    assert not any("dlatch" in name.lower() for name in counts)
    assert all(name.startswith(prefix) for name in counts)
    assert counts[entry["cell"]] == count
    assert report["latch_map"]["mapped"] == {key: entry}
    assert report["latch_map"]["validated"] is True


def _netlist(tmp_path, report):
    """``[(cell, {pin: net})]`` for every instance of the run's
    ``lat_synth.v``."""
    run_dir = os.path.dirname(_synth_script_path(tmp_path, report, "lat"))
    with open(os.path.join(run_dir, "lat_synth.v"), encoding="utf-8") as handle:
        text = handle.read()
    assert "DLATCH" not in text
    return [
        (match.group(1), dict(_CONNECTION_RE.findall(match.group(3))))
        for match in _INSTANCE_RE.finditer(text)
    ]


@requires_engine
@requires_gf180_9t5v0
def test_integration_issue_11072_reset_latch_maps_onto_latrnq(
    tmp_path, monkeypatch, capsys
):
    """The issue's own reproducer, mapped with ``negative_reset`` onto
    ``latrnq_1``: the latch no key covered is a library cell, the verdict is
    clean and the run exits ``0`` without ``expected_latches``."""
    report = _synthesized(
        tmp_path, monkeypatch, capsys, {"negative_reset": _GF180_RESET}, _RESET_RTL
    )
    _assert_mapped(report, "negative_reset", _GF180_RESET)
    assert "netlist_behavioural_latch" not in report["warnings"]["by_category"]
    # E is the inversion of clk and RN the inversion of rst: transparent
    # while clk is low, cleared while rst is high, as the RTL says.
    latch = [
        pins
        for cell, pins in _netlist(tmp_path, report)
        if cell == _GF180_RESET["cell"]
    ]
    assert len(latch) == 1
    assert latch[0]["D"] == "d" and latch[0]["Q"] == "q"


@requires_engine
@requires_gf180_9t5v0
def test_integration_issue_11072_set_latch_maps_onto_latsnq(
    tmp_path, monkeypatch, capsys
):
    report = _synthesized(
        tmp_path, monkeypatch, capsys, {"negative_set": _GF180_SET}, _SET_RTL
    )
    _assert_mapped(report, "negative_set", _GF180_SET)


@requires_engine
@requires_gf180_9t5v0
def test_integration_wide_latch_maps_every_bit(tmp_path, monkeypatch, capsys):
    report = _synthesized(
        tmp_path, monkeypatch, capsys, {"negative_reset": _GF180_RESET}, _WIDE_RESET_RTL
    )
    _assert_mapped(report, "negative_reset", _GF180_RESET, count=3)


@requires_engine
@requires_gf180_9t5v0
def test_integration_both_reset_and_set_is_a_plain_latch(tmp_path, monkeypatch, capsys):
    """A reset and a set in one `always` block infer no single-control
    primitive: the plain key maps it, and no single-control key is needed."""
    report = _synthesized(
        tmp_path, monkeypatch, capsys, {"negative": _GF180_PLAIN}, _BOTH_CONTROLS_RTL
    )
    _assert_mapped(report, "negative", _GF180_PLAIN)


@requires_engine
@requires_gf180_9t5v0
@pytest.mark.parametrize(
    "key, entry, fragment",
    [
        ("negative_reset", _GF180_SET_AS_RESET, "only preset"),
        ("negative_set", _GF180_RESET_AS_SET, "only clear"),
        (
            "negative_reset",
            {**_GF180_RESET, "cell": "gf180mcu_fd_sc_mcu9t5v0__latrsnq_1"},
            "both latch clear",
        ),
        ("negative_reset", _GF180_RESET | {"invert_enable": False}, "active-high"),
    ],
)
def test_integration_refused_entries_write_no_techmap(
    tmp_path, monkeypatch, key, entry, fragment
):
    with pytest.raises(SynthesizeError) as excinfo:
        synthesize.run_synthesize(
            _request_path(tmp_path, monkeypatch, {key: entry}, _RESET_RTL, _GF180_9T5V0)
        )
    message = str(excinfo.value)
    assert f"request.latch_map.{key}" in message
    assert "gf180mcu_fd_sc_mcu9t5v0__" in message and ".lib'" in message
    assert fragment in message
    assert not list((tmp_path / ".klt").rglob("*_latch_map.v"))


_TESTBENCH = """
module ref_lat (input clk, input {control}, input d, output reg q);
  always @* if ({control}) q = {value}; else if (!clk) q = d;
endmodule
module tb;
  reg clk, {control}, d;
  wire q_dut, q_ref;
  integer a, b, errors;
  lat dut (.clk(clk), .{control}({control}), .d(d), .q(q_dut));
  ref_lat reference (.clk(clk), .{control}({control}), .d(d), .q(q_ref));
  task check;
    begin
      #1;
      if (q_dut !== q_ref) begin
        errors = errors + 1;
        $display("MISMATCH clk=%b {control}=%b d=%b dut=%b ref=%b",
                 clk, {control}, d, q_dut, q_ref);
      end
    end
  endtask
  initial begin
    errors = 0;
    // Every transition between the eight input combinations, the control
    // and data settling before the clock edge so neither races it.
    for (a = 0; a < 8; a = a + 1)
      for (b = 0; b < 8; b = b + 1) begin
        {{{control}, d}} = a;
        check;
        clk = a[2];
        check;
        {{{control}, d}} = b;
        check;
        clk = b[2];
        check;
      end
    $display("ERRORS %0d", errors);
    $finish;
  end
endmodule
"""


@requires_engine
@requires_gf180_9t5v0
@requires_models
@pytest.mark.parametrize(
    "key, entry, rtl, control, value",
    [
        ("negative_reset", _GF180_RESET, _RESET_RTL, "rst", "1'b0"),
        ("negative_set", _GF180_SET, _SET_RTL, "set", "1'b1"),
    ],
)
def test_truth_table_against_the_library_models(
    tmp_path, monkeypatch, capsys, key, entry, rtl, control, value
):
    """Function, not only cell counts: the mapped netlist and the RTL agree
    on every transition between all eight input combinations, simulated
    against gf180mcu's own Verilog models for the latch and the inverter."""
    report = _synthesized(tmp_path, monkeypatch, capsys, {key: entry}, rtl)
    _assert_mapped(report, key, entry)
    run_dir = os.path.dirname(_synth_script_path(tmp_path, report, "lat"))
    for name, text in (
        ("lat.v", open(os.path.join(run_dir, "lat_synth.v"), encoding="utf-8").read()),
        ("tb.v", _TESTBENCH.format(control=control, value=value)),
    ):
        (tmp_path / name).write_text(text, encoding="utf-8")
    binary = str(tmp_path / "sim.vvp")
    build = subprocess.run(
        ["iverilog", "-g2005", "-DFUNCTIONAL", "-o", binary]
        + [str(tmp_path / name) for name in ("tb.v", "lat.v")]
        + _GF180_MODELS,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert build.returncode == 0, build.stderr
    run = subprocess.run(
        ["vvp", "-n", binary], capture_output=True, text=True, timeout=120
    )
    assert "MISMATCH" not in run.stdout, run.stdout + run.stderr
    assert "ERRORS 0" in run.stdout, run.stdout + run.stderr


@requires_engine
@requires_latch_engine
def test_integration_sky130_one_key_covers_both_reset_polarities(
    tmp_path, monkeypatch, capsys
):
    """sky130's ``dlrbp_1`` (``clear : "!RESET_B"``) serves an active-high
    and an active-low reset under ``positive_reset``: the rule inverts ``R``
    for the former and wires it straight for the latter."""
    report = _synthesized(
        tmp_path,
        monkeypatch,
        capsys,
        {"positive_reset": _SKY130_RESET},
        _SKY130_BOTH_RESETS_RTL,
        "sky130_fd_sc_hd",
    )
    _assert_mapped(report, "positive_reset", _SKY130_RESET, count=2)
    instances = _netlist(tmp_path, report)
    latches = [pins for cell, pins in instances if cell == _SKY130_RESET["cell"]]
    assert len(latches) == 2
    assert all(pins["GATE"] == "clk" for pins in latches)
    resets = {pins["RESET_B"]: pins for pins in latches}
    # The active-low reset is wired straight; the active-high one reaches
    # RESET_B through an inverter of rst.
    assert resets["rstn"]["D"] == "d"
    inverted = [net for net in resets if net != "rstn"]
    assert len(inverted) == 1
    liberty = os.path.join(
        _REAL_SKY130_VARIANT[0],
        _REAL_SKY130_VARIANT[1],
        "libs.ref",
        "sky130_fd_sc_hd",
        "lib",
        "sky130_fd_sc_hd__tt_025C_1v80.lib",
    )
    cell, connections = _driver_of(instances, liberty, inverted[0])
    assert cell.startswith("sky130_fd_sc_hd__inv")
    assert connections["A"] == "rst"


def _driver_of(instances, liberty, net):
    """``(cell, connections)`` of the one instance whose output pin, as the
    Liberty declares the cell's pins, drives ``net``."""
    library = synthesize_driving_cell._parse_liberty_or_none(liberty)
    assert library is not None
    outputs = {
        (group.args[0], pin.args[0])
        for group in library.children("cell")
        if group.args
        for pin in group.children("pin")
        if pin.args and pin.attributes.get("direction", "").strip() == "output"
    }
    drivers = [
        (cell, pins)
        for cell, pins in instances
        if any((cell, pin) in outputs and pins.get(pin) == net for pin in pins)
    ]
    assert len(drivers) == 1
    return drivers[0]
