"""A plain ``latch_map`` entry on a latch with a reset or a set, on real
engines (issue #11883): the issue's reproducer on IHP sg13g2 -- the open
``RESET_B`` the scan used to report is held high by ``sg13g2_tiehi``, the
verdict is clean and the run exits ``0`` -- and, against a fixture liberty
Yosys maps for real, an active-high control tied low through ``conb_1.LO``.
The fixture tests are in ``test_synthesize_latch_map_ties.py``."""

from __future__ import annotations

import hashlib
import json
import os
import re

import pytest

from klayout_tools.cli import main
from klayout_tools.place_and_route_open_inputs import reject_open_inputs
from test_synthesize import _isolate_pdk, _make_pdk_install, _write_request
from test_synthesize_arithmetic import _synth_script_path, requires_engine
from test_synthesize_latch_map_invert_enable import _CONNECTION_RE
from test_synthesize_latch_map_polarity import _find_real_library_variant

#: One cell instantiation: the type, the instance and its connection list.
#: Anchored on a line's own indentation, so the module header -- which
#: Yosys writes without one -- is not read as an instance.
_INSTANCE_RE = re.compile(r"^[ \t]+(\S+)[ \t]+(\S+)[ \t]*\((.*?)\);", re.M | re.S)

# --------------------------------------------------------------------------- #
# Real engines
# --------------------------------------------------------------------------- #

_SG13G2 = "sg13g2_stdcell"
_REAL_SG13G2_VARIANT = _find_real_library_variant(_SG13G2)
requires_sg13g2 = pytest.mark.skipif(
    _REAL_SG13G2_VARIANT is None, reason="needs an installed sg13g2_stdcell liberty"
)

#: The issue's reproducer: a transparent-low latch, no reset in the RTL.
_LATCH_RTL = """
module latch_demo(input gate_n, input d, output reg q);
  always @* if (!gate_n) q = d;
endmodule
"""
#: The same latch transparent while its enable is high, for the fixture
#: library's active-high-enable cells.
_LATCH_HIGH_RTL = _LATCH_RTL.replace("if (!gate_n)", "if (gate_n)")
_SG13G2_ENTRY = {
    "cell": "sg13g2_dllrq_1",
    "enable": "GATE_N",
    "data": "D",
    "q": "Q",
}
#: The fixture install ships under sky130's library name, so `klt synthesize`
#: gives it that library's `hilomap` cells and no other library default.
_FIXTURE_LIBRARY = "sky130_fd_sc_hd"

#: A liberty Yosys maps for real: latches with an active-high and an
#: active-low reset, a plain one, one whose clear is not a single pin, a
#: two-input gate for an unrelated open input, and sky130's tie cell under
#: the name `klt synthesize` gives `hilomap` for this cell library.
_FIXTURE_LIBERTY = """\
library (fixture) {
  delay_model : "table_lookup";
  time_unit : "1ns";
  capacitive_load_unit (1.0, pf);
  pulling_resistance_unit : "1kohm";
  leakage_power_unit : "1nW";
  operating_conditions (tt_025C_1v80) {
    process : 1.0;
    voltage : 1.8;
    temperature : 25.0;
  }
  default_operating_conditions : "tt_025C_1v80";
  nom_process : 1.0;
  nom_voltage : 1.8;
  nom_temperature : 25.0;
  cell (LAT_R) {
    area : 10;
    latch (IQ, IQN) { data_in : "D"; enable : "E"; clear : "R"; }
    pin (Q) { direction : output; function : "IQ"; }
    pin (D) { direction : input; }
    pin (E) { direction : input; }
    pin (R) { direction : input; }
  }
  cell (LAT_RN) {
    area : 10;
    latch (IQ, IQN) { data_in : "D"; enable : "E"; clear : "!RN"; }
    pin (Q) { direction : output; function : "IQ"; }
    pin (D) { direction : input; }
    pin (E) { direction : input; }
    pin (RN) { direction : input; }
  }
  cell (LAT) {
    area : 8;
    latch (IQ, IQN) { data_in : "D"; enable : "E"; }
    pin (Q) { direction : output; function : "IQ"; }
    pin (D) { direction : input; }
    pin (E) { direction : input; }
  }
  cell (LAT_COMPOUND_CLEAR) {
    area : 10;
    latch (IQ, IQN) { data_in : "D"; enable : "E"; clear : "RN&EN"; }
    pin (Q) { direction : output; function : "IQ"; }
    pin (D) { direction : input; }
    pin (E) { direction : input; }
    pin (RN) { direction : input; }
  }
  cell (NAND2) {
    area : 4;
    pin (Y) { direction : output; function : "!(A&B)"; }
    pin (A) { direction : input; }
    pin (B) { direction : input; }
  }
  cell (sky130_fd_sc_hd__conb_1) {
    area : 2;
    pin (HI) { direction : output; function : "1"; }
    pin (LO) { direction : output; function : "0"; }
  }
  cell (sky130_fd_sc_hd__buf_1) {
    area : 2;
    pin (X) { direction : output; function : "A"; }
    pin (A) { direction : input; }
  }
}
"""
_FIXTURE_ENTRY = {"cell": "LAT_R", "enable": "E", "data": "D", "q": "Q"}


def _fixture_install(tmp_path, monkeypatch) -> str:
    """A fabricated sky130 install whose liberty is the fixture; the
    ``PDK_ROOT`` to point the request at."""
    _isolate_pdk(monkeypatch, tmp_path)
    install_root = tmp_path / "install"
    _make_pdk_install(install_root, "sky130A")
    (
        install_root
        / "sky130A"
        / "libs.ref"
        / _FIXTURE_LIBRARY
        / "lib"
        / f"{_FIXTURE_LIBRARY}__tt_025C_1v80.lib"
    ).write_text(_FIXTURE_LIBERTY, encoding="utf-8")
    return str(install_root)


def _synthesize(tmp_path, capsys, pdk_root, latch_map, rtl=_LATCH_HIGH_RTL):
    """``klt synthesize`` on ``rtl`` with ``latch_map``; ``(exit code, the
    JSON emitted)``."""
    (tmp_path / "latch_demo.v").write_text(rtl)
    request_path = _write_request(
        tmp_path / "request.json",
        {
            "sources": ["latch_demo.v"],
            "hdl_toplevel": "latch_demo",
            "pdk": {"cell_library": _FIXTURE_LIBRARY},
            "latch_map": latch_map,
        },
    )
    exit_code = main(["synthesize", request_path, "--format", "json"])
    captured = capsys.readouterr()
    report = captured.out if exit_code in (0, 3) else captured.err
    return exit_code, json.loads(report)


def _instances(tmp_path, report):
    """``[(cell, {pin: net})]`` for every instance of the run's netlist,
    and the netlist's bytes."""
    run_dir = os.path.dirname(_synth_script_path(tmp_path, report, "latch_demo"))
    with open(os.path.join(run_dir, "latch_demo_synth.v"), "rb") as handle:
        text = handle.read().decode("utf-8")
    assert "DLATCH" not in text
    with open(os.path.join(run_dir, "latch_demo_latch_map.v"), encoding="utf-8") as h:
        rule = h.read()
    return (
        [
            (match.group(1), dict(_CONNECTION_RE.findall(match.group(3))))
            for match in _INSTANCE_RE.finditer(text)
        ],
        text.encode("utf-8"),
        rule,
    )


@requires_engine
@requires_sg13g2
def test_integration_issue_11883_reset_b_is_held_by_a_tiehi(
    tmp_path, monkeypatch, capsys
):
    """The issue's own request, unchanged: the latch maps onto
    ``sg13g2_dllrq_1``, its ``RESET_B`` is driven by ``sg13g2_tiehi.L_HI``,
    both cells are counted, the verdict is clean and the run exits ``0``."""
    root, variant = _REAL_SG13G2_VARIANT
    monkeypatch.setenv("PDK_ROOT", root)
    monkeypatch.setenv("PDK", variant)
    (tmp_path / "latch_demo.v").write_text(_LATCH_RTL)
    request_path = _write_request(
        tmp_path / "request.json",
        {
            "sources": ["latch_demo.v"],
            "hdl_toplevel": "latch_demo",
            "pdk": {"cell_library": _SG13G2},
            "latch_map": {"negative": _SG13G2_ENTRY},
        },
    )

    exit_code = main(["synthesize", request_path, "--format", "json"])

    captured = capsys.readouterr()
    assert exit_code == 0, captured.err
    report = json.loads(captured.out)
    assert report["status"] == "ok"
    assert report["instance_counts_by_type"] == {
        "sg13g2_dllrq_1": 1,
        "sg13g2_tiehi": 1,
    }
    assert report["instance_count"] == 2
    assert report["area_um2"] == pytest.approx(29.0304 + 7.2576)
    structural = report["structural"]
    assert structural["latches"] == 0
    assert structural["open_input_pins"] == 0
    assert structural["undriven_nets"] == 0
    assert structural["open_inputs"] == []
    assert structural["has_critical"] is False
    assert report["latch_map"]["mapped"] == {
        "negative": {**_SG13G2_ENTRY, "ties": {"RESET_B": "high"}}
    }
    assert report["latch_map"]["validated"] is True

    instances, netlist_bytes, rule = _instances(tmp_path, report)
    assert hashlib.sha256(netlist_bytes).hexdigest() == report["netlist_sha256"]
    assert ".RESET_B(1'b1)" in rule
    cells = dict(instances)
    latch, tie = cells["sg13g2_dllrq_1"], cells["sg13g2_tiehi"]
    assert (latch["D"], latch["GATE_N"], latch["Q"]) == ("d", "gate_n", "q")
    assert latch["RESET_B"] == tie["L_HI"]

    # The netlist `klt place-and-route` reads, against the library's own LEF:
    # its open-input pre-flight, which refused the untied netlist, accepts it.
    run_dir = os.path.dirname(_synth_script_path(tmp_path, report, "latch_demo"))
    cell_lef = os.path.join(root, variant, "libs.ref", _SG13G2, "lef", f"{_SG13G2}.lef")
    reject_open_inputs(
        os.path.join(run_dir, "latch_demo_synth.v"), "latch_demo", cell_lef
    )


@requires_engine
@pytest.mark.parametrize(
    "cell, control, tie_pin, level, constant",
    [
        ("LAT_R", "R", "LO", "low", "1'b0"),
        ("LAT_RN", "RN", "HI", "high", "1'b1"),
    ],
)
def test_active_high_and_active_low_controls_tie_through_conb(
    tmp_path, monkeypatch, capsys, cell, control, tie_pin, level, constant
):
    """Against the fixture liberty: an active-high control (``clear : "R"``)
    is tied low and an active-low one (``clear : "!RN"``) high, each through
    the ``conb_1`` pin of that level, and both are counted in area."""
    pdk_root = _fixture_install(tmp_path, monkeypatch)
    monkeypatch.setenv("PDK_ROOT", pdk_root)
    monkeypatch.setenv("PDK", "sky130A")
    entry = {**_FIXTURE_ENTRY, "cell": cell}

    exit_code, report = _synthesize(tmp_path, capsys, pdk_root, {"positive": entry})

    assert exit_code == 0, report
    assert report["instance_counts_by_type"] == {cell: 1, "sky130_fd_sc_hd__conb_1": 1}
    assert report["area_um2"] == pytest.approx(12.0)
    assert report["structural"]["has_critical"] is False
    assert report["structural"]["open_input_pins"] == 0
    assert report["latch_map"]["mapped"] == {
        "positive": {**entry, "ties": {control: level}}
    }
    instances, _, rule = _instances(tmp_path, report)
    assert f".{control}({constant})" in rule
    cells = dict(instances)
    assert cells[cell][control] == cells["sky130_fd_sc_hd__conb_1"][tie_pin]


@requires_engine
def test_a_latch_without_a_control_is_unchanged(tmp_path, monkeypatch, capsys):
    """The control: the pre-#11883 rule and netlist for a plain latch -- no
    tie, no tie cell, and a ``mapped`` echo with no ``ties``."""
    pdk_root = _fixture_install(tmp_path, monkeypatch)
    monkeypatch.setenv("PDK_ROOT", pdk_root)
    monkeypatch.setenv("PDK", "sky130A")
    entry = {**_FIXTURE_ENTRY, "cell": "LAT"}

    exit_code, report = _synthesize(tmp_path, capsys, pdk_root, {"positive": entry})

    assert exit_code == 0, report
    assert report["instance_counts_by_type"] == {"LAT": 1}
    assert report["latch_map"]["mapped"] == {"positive": entry}
    instances, _, rule = _instances(tmp_path, report)
    assert instances == [("LAT", {"D": "d", "E": "gate_n", "Q": "q"})]
    assert rule == (
        "// Generated by klt synthesize from request.latch_map (issue #4458)\n"
        "\n"
        "module \\$_DLATCH_P_ (input E, input D, output Q);\n"
        "  LAT _TECHMAP_REPLACE_ (.E(E), .D(D), .Q(Q));\n"
        "endmodule\n"
    )


@requires_engine
def test_a_control_the_liberty_does_not_state_stays_open_and_critical(
    tmp_path, monkeypatch, capsys
):
    """A compound ``clear`` names no single pin, so ``RN`` is not tied: the
    run still exits ``3`` with the pin-specific finding, as before #11883."""
    pdk_root = _fixture_install(tmp_path, monkeypatch)
    monkeypatch.setenv("PDK_ROOT", pdk_root)
    monkeypatch.setenv("PDK", "sky130A")
    entry = {**_FIXTURE_ENTRY, "cell": "LAT_COMPOUND_CLEAR"}

    exit_code, report = _synthesize(tmp_path, capsys, pdk_root, {"positive": entry})

    assert exit_code == 3
    assert report["status"] == "ok"
    assert report["latch_map"]["mapped"] == {"positive": entry}
    assert report["structural"]["open_inputs"] == [
        {
            "kind": "open_input_pin",
            "module": "latch_demo",
            "instance": "_0_",
            "cell": "LAT_COMPOUND_CLEAR",
            "port": "RN",
            "line": 10,
        }
    ]
    assert report["structural"]["has_critical"] is True


@requires_engine
def test_an_unrelated_omitted_input_is_still_critical(tmp_path, monkeypatch, capsys):
    """The tie clears only the control it ties: a NAND the RTL leaves without
    its ``B`` is still an open input, named by pin, exit ``3``."""
    pdk_root = _fixture_install(tmp_path, monkeypatch)
    monkeypatch.setenv("PDK_ROOT", pdk_root)
    monkeypatch.setenv("PDK", "sky130A")
    rtl = _LATCH_HIGH_RTL.replace("output reg q);", "output reg q, output y);").replace(
        "endmodule", "  NAND2 u_b (.A(gate_n), .Y(y));\nendmodule"
    )

    exit_code, report = _synthesize(
        tmp_path, capsys, pdk_root, {"positive": _FIXTURE_ENTRY}, rtl
    )

    assert exit_code == 3
    assert [
        (finding["cell"], finding["port"])
        for finding in report["structural"]["open_inputs"]
    ] == [("NAND2", "B")]
    assert report["structural"]["has_critical"] is True
