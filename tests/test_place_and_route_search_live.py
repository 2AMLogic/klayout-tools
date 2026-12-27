"""Live form of issue #11291's acceptance criterion: the Sky130 GCD fixture,
searched over requested utilization against a real `openroad` and a real
sky130A install.

The full `[35, 85]` step-2 grid the issue names is a one-time documented run
(26 serial flows, ~40 minutes); `docs/cli/place-and-route.md`, "Live
verification: density-frontier search", records it. This automated form keeps
the same assertion on a three-point grid that the full run showed exercises a
failure *and* the recovery from it: a 38% baseline, then `[35, 45]` step 5,
with the same fixture, clock and corners as the documented run. Gated like
the other real-PNR integration tests and skipped, never failed, on a host
without both halves of the toolchain.
"""

from __future__ import annotations

import os

import pytest

from klayout_tools.place_and_route import run_place_and_route
from test_place_and_route import (
    _GCD_RTL,
    _REAL_SKY130_PNR_VARIANT,
    HAVE_OPENROAD,
    _base_request,
    _synth_netlist_path,
    _write,
    _write_request,
)

pytestmark = [
    pytest.mark.usefixtures("real_build_identity_git"),
    pytest.mark.skipif(
        not HAVE_OPENROAD, reason="openroad is not installed on this machine"
    ),
    pytest.mark.skipif(
        _REAL_SKY130_PNR_VARIANT is None,
        reason="no real sky130_fd_sc_hd LEF/liberty/GDS set resolves via list_pdks()",
    ),
]

_SWEEP_CORNERS = ["tt_025C_1v80", "ss_100C_1v60", "ff_n40C_1v95"]


def test_integration_real_openroad_gcd_utilization_search(tmp_path, monkeypatch):
    root, variant = _REAL_SKY130_PNR_VARIANT
    monkeypatch.setenv("PDK_ROOT", root)
    monkeypatch.setenv("PDK", variant)

    from klayout_tools.synthesize import run_synthesize

    _write(tmp_path / "gcd.v", _GCD_RTL)
    synth_report = run_synthesize(
        _write_request(
            tmp_path / "synth_request.json",
            {
                "engine": "yosys",
                "sources": ["gcd.v"],
                "hdl_toplevel": "gcd",
                "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
            },
        )
    )
    common = dict(
        netlist=_synth_netlist_path(
            str(tmp_path / "synth_request.json"), "gcd", synth_report["run_id"]
        ),
        pdk={
            "cell_library": "sky130_fd_sc_hd",
            "corner": "tt_025C_1v80",
            "sweep_corners": _SWEEP_CORNERS,
        },
        constraints={"clock_port": "clk", "clock_period_ns": 10.0},
    )

    baseline = run_place_and_route(
        _write_request(tmp_path / "baseline_request.json", _base_request(**common))
    )
    search = run_place_and_route(
        _write_request(
            tmp_path / "search_request.json",
            _base_request(
                **common,
                utilization_search={"min_pct": 35, "max_pct": 45, "step_pct": 5},
                outputs={"dir": "search_out"},
            ),
        )
    )

    assert baseline["status"] == "ok"
    assert baseline["core_area_um2"] is not None
    assert search["status"] == "ok"
    block = search["utilization_search"]
    assert block["outcome"] == "winner"
    requested = [t["requested_utilization_pct"] for t in block["trials"]]
    assert requested == [35.0, 40.0, 45.0]
    assert all(t["outcome"] == "evaluated" for t in block["trials"])
    winner = block["winner"]
    # At least two 2-point steps above the 38% baseline, on a smaller core.
    assert winner["requested_utilization_pct"] >= 42
    assert winner["core_area_um2"] < baseline["core_area_um2"]
    assert winner["next_denser_grid_point"]["status"] == "out_of_bounds"
    assert winner["at_bound"] is True
    # The winner's routed DEF, GDS and report resolve under outputs.dir.
    out = tmp_path / "search_out"
    assert search["def_path"] == str(out / "gcd.def")
    assert search["gds_path"] == str(out / "gcd.gds")
    for name in ("gcd.def", "gcd.gds", "density_search.json"):
        assert os.path.isfile(out / name)
    assert os.path.isdir(out / "trials" / winner["trial"])
