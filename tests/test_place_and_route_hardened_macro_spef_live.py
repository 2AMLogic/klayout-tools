"""Live (real OpenROAD) check that a parent placing a block hardened by this
flow gets a fully annotated `post_route_spef` (issue #11488).

The block-level, no-OpenROAD reproduction is
`tests/test_extract.py::test_def_net_names_ignores_the_names_inside_an_abstracted_macro`.
This module runs the real composition the issue reports: `ctr8` is routed
with `macro_views` + `post_route_spef`, then `wrap8` places that routed GDS
as `u_core` and routes around it. Both of the block's views are real
OpenROAD outputs, so the parent's `read_spef` session links against a real
Liberty model of the block and annotates from a real SPEF.

Named apart from `test_place_and_route_macro_views_live.py`, which PR #11477
adds on its own branch, so the two never collide at merge.

Gated like `test_place_and_route_macro_views.py`'s real-engine test: the
installed `openroad` and a real sky130A install that `list_pdks()` resolves.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from klayout_tools.place_and_route import run_place_and_route
from test_place_and_route import (
    _REAL_SKY130_PNR_VARIANT,
    HAVE_OPENROAD,
    _base_request,
    _write_request,
)

_CONSTRAINTS = {"clock_port": "clk", "clock_period_ns": 10}

_XOR = "  sky130_fd_sc_hd__xor2_1 x{i} (.A({a}), .B({b}), .X(d[{i}]));\n"
_AND = "  sky130_fd_sc_hd__and2_1 a{i} (.A({a}), .B({b}), .X({y}));\n"


def _flops() -> str:
    return "".join(
        f"  sky130_fd_sc_hd__dfrtp_1 f{i} (.CLK(clk), .D(d[{i}]), "
        f".RESET_B(rst_n), .Q(q[{i}]));\n"
        for i in range(8)
    )


#: The issue's block: an enable-gated 8-bit counter with a `zero` flag,
#: gate-level so the flow routes it as is.
_CTR8 = (
    "module ctr8 (input clk, input rst_n, input en, output [7:0] q, output zero);\n"
    "  wire [7:0] d;\n  wire [6:0] c;\n  wire zl, zh;\n"
    + _XOR.format(i=0, a="q[0]", b="en")
    + _AND.format(i=0, a="q[0]", b="en", y="c[0]")
    + "".join(
        _XOR.format(i=i, a=f"q[{i}]", b=f"c[{i - 1}]")
        + _AND.format(i=i, a=f"q[{i}]", b=f"c[{i - 1}]", y=f"c[{i}]")
        for i in range(1, 7)
    )
    + _XOR.format(i=7, a="q[7]", b="c[6]")
    + _flops()
    + "  sky130_fd_sc_hd__nor4_1 n0 (.A(q[3]), .B(q[2]), .C(q[1]), .D(q[0]), .Y(zl));\n"
    "  sky130_fd_sc_hd__nor4_1 n1 (.A(q[7]), .B(q[6]), .C(q[5]), .D(q[4]), .Y(zh));\n"
    "  sky130_fd_sc_hd__and2_1 az (.A(zl), .B(zh), .X(zero));\n"
    "endmodule\n"
)

#: The issue's parent: `u_core.q` is wired to `count[7:0]` and
#: `q <= count ^ {8{en}}` -- eight more flops on the same clock, so the
#: clock tree has a leaf net of its own feeding `u_core/clk`.
_WRAP8 = (
    "module wrap8 (input clk, input rst_n, input en, output [7:0] q);\n"
    "  wire [7:0] count;\n  wire zero;\n  wire [7:0] d;\n"
    "  ctr8 u_core (.clk(clk), .rst_n(rst_n), .en(en), .q(count), .zero(zero));\n"
    + "".join(_XOR.format(i=i, a=f"count[{i}]", b="en") for i in range(8))
    + _flops()
    + "endmodule\n"
)


def _net_on(def_text: str, instance: str, pin: str) -> str:
    """The DEF `NETS` name of the net listing ``( <instance> <pin> )``."""
    nets = def_text.split("\nNETS ", 1)[1].split("\nEND NETS", 1)[0]
    for match in re.finditer(
        r"^\s*- (\S+)(.*?)(?=^\s*- |\Z)", nets, re.MULTILINE | re.DOTALL
    ):
        if f"( {instance} {pin} )" in match.group(2):
            return match.group(1)
    raise AssertionError(f"no DEF net lists ( {instance} {pin} )")


@pytest.mark.skipif(not HAVE_OPENROAD, reason="openroad is not installed")
@pytest.mark.skipif(
    _REAL_SKY130_PNR_VARIANT is None,
    reason="no real sky130_fd_sc_hd LEF/liberty/GDS set resolves via list_pdks()",
)
def test_live_parent_of_a_hardened_block_annotates_every_design_net(
    tmp_path, monkeypatch
):
    """Before the fix the parent's SPEF lost some of its own net names to the
    block's: `u_core`'s routed GDS still carries the block's DEF net names on
    its pin metal, and `klt extract --def-net-names` wrote those onto the
    parent nets wired to the pins, so `read_spef` could not find
    `count[...]` or the clock leaf and `annotation_complete` was `false`
    (34 of 36 design nets on this composition). With the block abstracted,
    none of its names reach the parent's SPEF."""
    root, variant = _REAL_SKY130_PNR_VARIANT
    monkeypatch.setenv("PDK_ROOT", root)
    monkeypatch.setenv("PDK", variant)
    monkeypatch.chdir(tmp_path)

    (tmp_path / "ctr8.v").write_text(_CTR8, encoding="utf-8")
    child = run_place_and_route(
        _write_request(
            tmp_path / "ctr8.json",
            _base_request(
                netlist="ctr8.v",
                hdl_toplevel="ctr8",
                floorplan=_base_request()["floorplan"]
                | {"utilization_pct": 20, "core_margin_um": 10.0},
                constraints=_CONSTRAINTS,
                post_route_spef=True,
                macro_views=True,
                outputs={"dir": "ctr8_out"},
            ),
        )
    )
    assert child["spef_sta"]["annotation_complete"] is True
    views = child["macro_views"]
    assert views["parasitics_source"] == "post_route_spef"

    (tmp_path / "wrap8.v").write_text(_WRAP8, encoding="utf-8")
    lef_text = Path(views["lef"]["path"]).read_text(encoding="utf-8")
    width, height = (
        float(value)
        for value in re.search(r"SIZE ([\d.]+) BY ([\d.]+)", lef_text).groups()
    )
    far_x, far_y = 2 * width + 200, 2 * height + 200
    parent = run_place_and_route(
        _write_request(
            tmp_path / "wrap8.json",
            _base_request(
                netlist="wrap8.v",
                hdl_toplevel="wrap8",
                floorplan={
                    "method": "explicit",
                    "die_area_um": [0, 0, far_x, far_y],
                    "core_area_um": [10, 10, far_x - 10, far_y - 10],
                    "site": "unithd",
                },
                constraints=_CONSTRAINTS,
                post_route_spef=True,
                outputs={"dir": "wrap8_out"},
                macros=[
                    {
                        "instance": "u_core",
                        "lef": views["lef"]["path"],
                        "lib": {"default": views["lib"]["path"]},
                        "gds": child["gds_path"],
                        "cell_name": "ctr8",
                        "x_um": 20.0,
                        "y_um": 20.0,
                        "orientation": "R0",
                    }
                ],
            ),
        )
    )

    spef_sta = parent["spef_sta"]
    assert spef_sta["annotation_complete"] is True, spef_sta.get("annotation_warning")
    assert spef_sta["design_nets_annotated"] == spef_sta["design_nets_total"]

    # Every parent net on a block pin is in the SPEF under the parent's own
    # DEF name -- the `count[i]` wires onto `u_core.q[i]`, and the clock
    # tree's leaf net onto `u_core.clk` -- and no name is written twice
    # (the issue's SPEF carried two `*D_NET clk` blocks).
    def_text = Path(parent["def_path"]).read_text(encoding="utf-8")
    spef_text = Path(spef_sta["spef_path"]).read_text(encoding="utf-8")
    d_nets = re.findall(r"^\*D_NET (\S+)", spef_text, re.MULTILINE)
    expected = {_net_on(def_text, "u_core", f"q[{i}]") for i in range(8)}
    expected.add(_net_on(def_text, "u_core", "clk"))
    assert {f"count[{i}]" for i in range(8)} <= expected
    assert expected <= set(d_nets)
    assert len(d_nets) == len(set(d_nets))
