"""`request.synthesis.tie_undriven` (issue #12094) against a real Yosys and
sky130: the added statistics, the netlist's validity, `klt equiv`'s verdicts,
and what a real synthesis leaves for the pass to do.

The hierarchical fixture is hand-written. The negative-index RTL also
produces a floating bit through the real synthesis frontend.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from klayout_tools import synthesize
from klayout_tools.netlist_connectivity_tie import tie_undriven_nets
from klayout_tools.place_and_route import PlaceAndRouteError
from klayout_tools.place_and_route_open_inputs import reject_open_inputs
from klayout_tools.synthesize import SynthesizeError, run_synthesize
from klayout_tools.synthesize_abc import resolve_mapping
from klayout_tools.synthesize_tie_undriven import tie_netlist
from klayout_tools.synthesize_x_scan import open_input_scan
from test_synthesize import (
    _REAL_SKY130_VARIANT,
    _abs_path,
    _base_request,
    _write,
    _write_request,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_OPT_IN = {"tie_undriven": "zero"}


@pytest.fixture
def tmp_path(tmp_path: Path) -> Path:
    """A repo root, so report paths resolve inside it (issue #1844)."""
    (tmp_path / ".git").mkdir()
    return tmp_path


requires_real_sky130 = pytest.mark.skipif(
    shutil.which("yosys") is None or _REAL_SKY130_VARIANT is None,
    reason="needs yosys and an installed sky130_fd_sc_hd liberty",
)


def _sky130_views(monkeypatch) -> tuple[str, str]:
    root, variant = _REAL_SKY130_VARIANT
    monkeypatch.setenv("PDK_ROOT", root)
    monkeypatch.setenv("PDK", variant)
    library = Path(root) / variant / "libs.ref" / "sky130_fd_sc_hd"
    return (
        str(library / "lib" / "sky130_fd_sc_hd__tt_025C_1v80.lib"),
        str(library / "lef" / "sky130_fd_sc_hd.lef"),
    )


def _live_request(tmp_path, rtl: str, **overrides) -> str:
    _write(tmp_path / "rtl.v", rtl)
    request = _base_request(sources=["rtl.v"], hdl_toplevel="top", **overrides)
    return _write_request(tmp_path / "request.json", request)


def _yosys_stats(tmp_path, netlist: str, liberty: str) -> dict:
    """Real Yosys `stat -liberty` over ``netlist``, after its own
    `check -assert`, read the way `klt synthesize` reads it."""
    name = f"stat_{abs(hash(netlist))}"
    source = _write(tmp_path / f"{name}.v", netlist)
    stats = tmp_path / f"{name}.json"
    script = _write(
        tmp_path / f"{name}.ys",
        f"read_liberty -lib {liberty}\n"
        f"read_verilog {source}\n"
        "hierarchy -check -top top\n"
        "check -assert\n"
        f"tee -q -o {stats} stat -liberty {liberty} -json -top top\n",
    )
    synthesize._run_yosys(script)
    return synthesize._read_stats(str(stats), "top")


_HIERARCHY = """\
module leaf(a, y);
  input a;
  output y;
  wire [1:0] w;
  sky130_fd_sc_hd__xor2_1 _0_ (.A(w[1]), .B(a), .X(y));
endmodule
module mid(a, y, z);
  input a;
  output y;
  output z;
  leaf u0 (.a(a), .y(y));
  leaf u1 (.a(a), .y(z));
endmodule
module top(a, y, z, q);
  input a;
  output y;
  output z;
  output q;
  wire \\u_leaf.b ;
  mid u (.a(a), .y(y), .z(z));
  leaf v (.a(\\u_leaf.b ), .y(q));
endmodule
"""


@requires_real_sky130
def test_live_figures_match_yosys_over_the_tied_netlist(tmp_path, monkeypatch):
    """The added figures are what `stat` itself reports for the tied netlist,
    and Yosys's own `check -assert` passes on it (it fails on the input)."""
    liberty, lef = _sky130_views(monkeypatch)
    with pytest.raises(SynthesizeError, match="problems"):
        _yosys_stats(tmp_path, _HIERARCHY, liberty)
    untied = tmp_path / "untied.v"
    untied.write_text(_HIERARCHY, "utf-8")
    plain = _HIERARCHY.replace("wire [1:0] w;", "wire [1:0] w;\n  assign w = 2'b00;")
    plain = plain.replace("wire \\u_leaf.b ;", "wire \\u_leaf.b = 1'b0;")
    stats = _yosys_stats(tmp_path, plain, liberty)
    netlist = tmp_path / "netlist.v"
    netlist.write_text(_HIERARCHY, "utf-8")

    fields = tie_netlist(
        resolve_mapping({"synthesis": dict(_OPT_IN)}, str(netlist), SynthesizeError),
        netlist_path=str(netlist),
        stats=stats,
        cell_library="sky130_fd_sc_hd",
        liberty_path=liberty,
        macros=[],
        hdl_toplevel="top",
    )

    assert len(fields["tied_undriven"]["bits"]) == 2
    engine = _yosys_stats(tmp_path, netlist.read_text("utf-8"), liberty)
    assert stats["num_cells"] == engine["num_cells"] == 7
    assert stats["num_cells_by_type"] == engine["num_cells_by_type"]
    assert stats["area"] == pytest.approx(engine["area"])
    rows = {row["module"]: row for row in stats["module_rows"]}
    for row in engine["module_rows"]:
        assert rows[row["module"]]["instance_count"] == row["instance_count"]
        assert rows[row["module"]]["area_um2"] == pytest.approx(row["area_um2"])
    reject_open_inputs(str(netlist), "top", lef)
    with pytest.raises(PlaceAndRouteError):
        reject_open_inputs(str(untied), "top", lef)


_PARTLY_DRIVEN_RTL = """\
module top(input [1:0] a, output y);
  wire [2:0] t;
  assign t[1:0] = a;
  assign y = ^t;
endmodule
"""


def _tied_by_hand(tmp_path, liberty: str) -> str:
    """The netlist the pass makes of an `xor3` reading `t[2]`, which the RTL
    above leaves undriven."""
    netlist = tmp_path / "gate.v"
    netlist.write_text(
        """\
module top(a, y);
  input [1:0] a;
  output y;
  wire [2:0] t;
  sky130_fd_sc_hd__xor3_1 _0_ (.A(t[0]), .B(t[1]), .C(t[2]), .X(y));
  assign t[1:0] = a;
endmodule
""",
        "utf-8",
    )
    fields = tie_netlist(
        resolve_mapping({"synthesis": dict(_OPT_IN)}, str(netlist), SynthesizeError),
        netlist_path=str(netlist),
        stats={"num_cells": 1, "area": 11.0},
        cell_library="sky130_fd_sc_hd",
        liberty_path=liberty,
        macros=[],
        hdl_toplevel="top",
    )
    assert fields["tied_undriven"]["bits"] == [{"module": "top", "net": "t", "bit": 2}]
    return str(netlist)


@requires_real_sky130
@pytest.mark.parametrize("engine", [None, "yosys-sequential"])
def test_live_equivalence_outcome_on_a_tied_bit(tmp_path, monkeypatch, engine):
    """The RTL leaves `t[2]` `x`. The default engine treats it as a free
    value and refuses the tied netlist; `yosys-sequential` reads it as 0 and
    proves it."""
    liberty, _ = _sky130_views(monkeypatch)
    rtl = _write(tmp_path / "rtl.v", _PARTLY_DRIVEN_RTL)
    kwargs = {
        "synthesize_output_dir": str(tmp_path),
        "resolved_sources": [rtl],
        "hdl_toplevel": "top",
        "netlist_path": _tied_by_hand(tmp_path, liberty),
        "liberty_path": liberty,
        "timeout_s": 120,
        "engine": engine,
    }

    if engine is None:
        with pytest.raises(SynthesizeError, match="NOT equivalent"):
            synthesize._verify_synthesis_equivalence(**kwargs)
    else:
        verdict = synthesize._verify_synthesis_equivalence(**kwargs)
        assert verdict["status"] == "equivalent"


@requires_real_sky130
def test_live_rtl_yosys_already_ties_gets_the_same_netlist(tmp_path, monkeypatch):
    """Real Yosys folds this undriven bit into its own `x` handling, so the
    opt-in finds nothing to add and the netlist is the plain run's."""
    _sky130_views(monkeypatch)
    plain = run_synthesize(_live_request(tmp_path, _PARTLY_DRIVEN_RTL))

    report = run_synthesize(
        _live_request(tmp_path, _PARTLY_DRIVEN_RTL, synthesis=dict(_OPT_IN))
    )

    assert report["tied_undriven"]["bits"] == []
    assert report["netlist_sha256"] == plain["netlist_sha256"]
    assert report["instance_count"] == plain["instance_count"]


#: The blackbox declares `A` bidirectional, so Yosys keeps the floating bit in
#: the mapped netlist; the library declares it an input.
_NEGATIVE_INDEX_RTL = """\
(* blackbox *) module sky130_fd_sc_hd__xor2_1(inout A, input B, output X);
endmodule
module top(input a, output y);
  (* keep *) wire [-1:0] t;
  assign t[0] = a;
  sky130_fd_sc_hd__xor2_1 u(.A(t[-1]), .B(t[0]), .X(y));
endmodule
"""


@requires_real_sky130
def test_live_negative_index_is_tied_without_a_second_driver(tmp_path, monkeypatch):
    """A tie written as `.LO(t)` would drive `t[0]`, and so `a`, a second
    time; `check -assert` over the tied netlist reports that."""
    liberty, _ = _sky130_views(monkeypatch)

    report = run_synthesize(
        _live_request(tmp_path, _NEGATIVE_INDEX_RTL, synthesis=dict(_OPT_IN))
    )

    assert report["tied_undriven"]["bits"] == [{"module": "top", "net": "t", "bit": -1}]
    assert report["structural"]["has_critical"] is False
    netlist = Path(_abs_path(report["netlist_path"], tmp_path)).read_text("utf-8")
    assert _yosys_stats(tmp_path, netlist, liberty)["num_cells"] == 2


@requires_real_sky130
def test_live_omitted_port_stays_critical_with_the_opt_in(tmp_path, monkeypatch):
    _sky130_views(monkeypatch)
    rtl = """\
module leaf(input a, input b, output y);
  assign y = ~(a & b);
endmodule
module top(input a, output y);
  leaf u_leaf(.a(a), .y(y));
endmodule
"""

    report = run_synthesize(_live_request(tmp_path, rtl, synthesis=dict(_OPT_IN)))

    assert report["tied_undriven"]["bits"] == []
    assert report["structural"]["open_input_pins"] == 1
    assert report["structural"]["has_critical"] is True


@requires_real_sky130
def test_setundef_undriven_disagrees_with_the_physical_pin_scan(tmp_path, monkeypatch):
    """Compare the proposed native pass with the scan at the mapping boundary."""
    liberty, _ = _sky130_views(monkeypatch)
    source = _write(
        tmp_path / "mapped.v",
        _NEGATIVE_INDEX_RTL.replace(
            "input a, output y", "input a, output y, output lost"
        ),
    )
    before = tmp_path / "before.v"
    after = tmp_path / "after.v"
    script = _write(
        tmp_path / "setundef.ys",
        f"read_liberty -lib {liberty}\n"
        f"read_verilog {source}\n"
        "hierarchy -check -top top\n"
        f"write_verilog -noattr {before}\n"
        "setundef -undriven -zero\n"
        "hilomap -hicell sky130_fd_sc_hd__conb_1 HI "
        "-locell sky130_fd_sc_hd__conb_1 LO\n"
        "clean\n"
        f"write_verilog -noattr {after}\n",
    )
    synthesize._run_yosys(script)
    original = open_input_scan(str(before), liberty, [], "top")
    native = open_input_scan(str(after), liberty, [], "top")

    for scan in (original, native):
        assert [(f["net"], f["bits"]) for f in scan["undriven_nets"]] == [("t", [-1])]
    assert [f["port"] for f in original["undriven_outputs"]] == ["lost"]
    assert native["undriven_outputs"] == []
    assert ".LO(lost)" in after.read_text("utf-8")

    written, tied, _ = tie_undriven_nets(
        before.read_text("utf-8"),
        original["undriven_nets"],
        cell="sky130_fd_sc_hd__conb_1",
        port="LO",
    )
    selective = tmp_path / "selective.v"
    selective.write_text(written, encoding="utf-8")
    checked = open_input_scan(str(selective), liberty, [], "top")
    assert tied == [{"module": "top", "net": "t", "bit": -1}]
    assert checked["undriven_nets"] == []
    assert [f["port"] for f in checked["undriven_outputs"]] == ["lost"]
