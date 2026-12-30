"""Resize the same GF180 7-track instance from both artifacts of one route (#12271)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from klayout_tools.cli import main
from klayout_tools.place_and_route import run_place_and_route
from test_place_and_route import (
    _REAL_GF180MCU_7T_PNR_VARIANT,
    HAVE_OPENROAD,
    _write_request,
)

LIBRARY = "gf180mcu_fd_sc_mcu7t5v0"
INSTANCE = "gate_10_15"
OLD_MASTER = f"{LIBRARY}__nand2_1"
NEW_MASTER = f"{LIBRARY}__nand2_2"

REQUEST = {
    "netlist": "pipeline.v",
    "hdl_toplevel": "pipeline",
    "pdk": {
        "cell_library": LIBRARY,
        "corner": "tt_025C_3v30",
        "sweep_corners": ["tt_025C_3v30"],
    },
    "power": {"preset": "gf180mcu_7t_6M"},
    "floorplan": {
        "method": "utilization",
        "utilization_pct": 38,
        "aspect_ratio": 1.0,
        "core_margin_um": 2.0,
        "site": "GF018hv5v_mcu_sc7",
    },
    "io": {"layer_h": "Metal3", "layer_v": "Metal4"},
    "constraints": {"clock_port": "clk", "clock_period_ns": 20},
    "target_stage": "route",
    "seed": 1,
    "threads": 1,
    "stage_timeout_s": 300,
}


def _pipeline() -> str:
    """20 registered stages of 30 NANDs, each reading two adjacent lanes."""
    lines = ["module pipeline(input clk, input [29:0] d, output [29:0] q);"]
    previous = "d"
    for stage in range(20):
        current = "q" if stage == 19 else f"q_{stage}"
        if current != "q":
            lines.append(f"wire [29:0] {current};")
        for lane in range(30):
            name = f"{stage}_{lane}"
            lines += [
                f"wire n_{name};",
                f"{OLD_MASTER} gate_{name} (.A1({previous}[{lane}]), "
                f".A2({previous}[{(lane + 1) % 30}]), .ZN(n_{name}));",
                f"{LIBRARY}__dffq_1 reg_{name} (.CLK(clk), .D(n_{name}), "
                f".Q({current}[{lane}]));",
            ]
        previous = current
    return "\n".join([*lines, "endmodule", ""])


@pytest.mark.skipif(
    not HAVE_OPENROAD or _REAL_GF180MCU_7T_PNR_VARIANT is None,
    reason="requires OpenROAD and a GF180 7-track PDK with Metal2 through Metal5",
)
@pytest.mark.usefixtures("real_build_identity_git")
def test_resize_from_odb_and_def(tmp_path, monkeypatch, capsys):
    root, variant = _REAL_GF180MCU_7T_PNR_VARIANT
    monkeypatch.setenv("PDK_ROOT", root)
    monkeypatch.setenv("PDK", variant)
    (tmp_path / "pipeline.v").write_text(_pipeline())
    route_request = _write_request(
        tmp_path / "route.json", {**REQUEST, "outputs": {"dir": "route"}}
    )
    route = run_place_and_route(route_request)
    # OpenROAD can skip GF180 technology LEF rules on a completed route.
    assert route["status"] in ("ok", "ok_partial"), route["warnings"]
    assert route["stage_reached"] == "route"
    assert route["route_drc_violation_count"] == 0
    assert route["congestion"]["completeness"]["unrouted_net_count"] == 0
    assert f"{OLD_MASTER} {INSTANCE} (" in Path(route["verilog_path"]).read_text()

    sources = {
        "odb": {"odb": "route/pipeline_route.odb"},
        "def": {"def": "route/pipeline.def", "guides": "route/pipeline_route.guide"},
    }
    paths = [tmp_path / name for source in sources.values() for name in source.values()]
    hashes = {path: hashlib.sha256(path.read_bytes()).digest() for path in paths}
    edits = [{"op": "resize", "instance": INSTANCE, "cell": NEW_MASTER}]
    for kind, source in sources.items():
        out = tmp_path / f"eco_{kind}"
        flow = _write_request(
            tmp_path / f"{kind}_request.json", {**REQUEST, "outputs": {"dir": str(out)}}
        )
        eco = _write_request(
            tmp_path / f"{kind}_edit.json",
            {**source, "edits": edits},
        )
        code = main(["place-and-route", flow, "--eco", eco, "--format", "json"])
        captured = capsys.readouterr()
        assert code == 0, (kind, captured.err, captured.out)
        report = json.loads(captured.out)
        assert report["status"] == "ok"
        repair = report["eco"]
        assert repair["input"]["kind"] == kind
        assert repair["edits"]["resize_count"] == 1
        assert repair["edits"]["buffer_count"] == 0
        assert f"{NEW_MASTER} {INSTANCE} (" in Path(report["verilog_path"]).read_text()
        assert repair["routing"]["design_is_routed"] is True
        assert repair["routing"]["route_drc_violation_count"] == 0
        assert repair["routing"]["unrouted_net_count"] == 0
        for path, before in hashes.items():
            assert hashlib.sha256(path.read_bytes()).digest() == before, (kind, path)

        commands = [
            line.strip()
            for log in report["engine_logs"]
            for line in (out / log["script_name"]).read_text().splitlines()
        ]
        assert [line for line in commands if line.startswith("global_route")] == [
            "global_route -start_incremental",
            "global_route -end_incremental",
        ]
        assert not any(
            line.startswith(
                ("initialize_floorplan", "global_placement", "clock_tree_synthesis")
            )
            for line in commands
        )
