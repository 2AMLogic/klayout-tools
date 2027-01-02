"""Live half of ``tests/test_place_and_route_spef_openrcx.py`` (issue #12654):
a small sky130A block routed by the real engine, its SPEF extracted by OpenRCX
with the PDK's own rules file, then timed and written out as SDF."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools.place_and_route import run_place_and_route
from test_post_route_sta import _LIVE_ONLY

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

#: `\u_sub/w` and `\r[1]` need escaping in a SPEF.
_NETLIST = """\
module top (input wire clk, input wire [1:0] d, output wire [1:0] q);
  wire n0, n1;
  wire \\u_sub/w ;
  sky130_fd_sc_hd__dfxtp_1 r0 (.CLK(clk), .D(d[0]), .Q(n0));
  sky130_fd_sc_hd__inv_2 i0 (.A(n0), .Y(\\u_sub/w ));
  sky130_fd_sc_hd__nand2_1 g0 (.A(\\u_sub/w ), .B(d[1]), .Y(n1));
  sky130_fd_sc_hd__dfxtp_1 \\r[1] (.CLK(clk), .D(n1), .Q(q[1]));
  sky130_fd_sc_hd__buf_2 b0 (.A(\\u_sub/w ), .X(q[0]));
endmodule
"""


@_LIVE_ONLY
def test_live_openrcx_spef_is_timed_and_follows_the_rules(tmp_path):
    (tmp_path / "top.v").write_text(_NETLIST, encoding="utf-8")
    request = {
        "netlist": "top.v",
        "hdl_toplevel": "top",
        "pdk": {
            "cell_library": "sky130_fd_sc_hd",
            "corner": "tt_025C_1v80",
            "sweep_corners": [],
        },
        "floorplan": {
            "method": "explicit",
            "die_area_um": [0, 0, 60, 60],
            "core_area_um": [5.06, 5.44, 54.74, 54.4],
            "site": "unithd",
        },
        "io": {"layer_h": "met3", "layer_v": "met2"},
        "constraints": {"clock_port": "clk", "clock_period_ns": 5.0},
        "seed": 1,
        "post_route_spef": True,
        "post_route_spef_engine": "openrcx",
        "post_route_sdf": True,
    }
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request), encoding="utf-8")

    default = run_place_and_route(str(path), pdk_variant="sky130A")["spef_sta"]

    assert default["engine"] == "openrcx"
    assert "rules.openrcx.sky130A.nom" in default["rules_path"]
    assert default["extraction_warnings"] == []
    assert default["annotation_complete"] is True
    assert default["nets_annotated"] == default["nets_total"] > 0
    assert "*NAME_MAP" in Path(default["spef_path"]).read_text(encoding="utf-8")
    assert "INTERCONNECT" in Path(default["sdf_path"]).read_text(encoding="utf-8")

    # Another model on the same route: no stage re-runs, and the slack moves.
    librelane = "$PDK_ROOT/sky130A/libs.tech/librelane"
    request["post_route_spef_rules"] = f"{librelane}/rules.openrcx.sky130A.max.magic"
    path.write_text(json.dumps(request), encoding="utf-8")
    resumed = run_place_and_route(str(path), pdk_variant="sky130A", resume=True)

    assert resumed["resume"]["resumed_stages"][-1] == "route"
    other = resumed["spef_sta"]
    assert other["rules_content_hash"] != default["rules_content_hash"]
    assert other["worst_slack_ns"] != default["worst_slack_ns"]
