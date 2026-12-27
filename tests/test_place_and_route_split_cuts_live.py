"""Live (real OpenROAD + real gf180mcu) check of ``power.split_cuts_drc``.

Issue #9239's own reproduction: the ``gf180mcu_9t_6M`` preset with its
``connects`` overridden to the ORFS ``-split_cuts {Metal3 0.128}`` tuning
routes to ``status: "ok"`` with ``route_drc_violation_count: 0`` while the
curated deck rejects the PDN. The response must say so from a measurement,
and that measurement must equal a standalone ``klt drc`` over the same
selectors. Gated like the other real-toolchain tests in
``test_place_and_route.py`` (skipped, never failed, without both halves).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from helpers.lef_rule_skips import GF180MCU_SKIPPED_LEF_RULES, assert_lef_rule_skips
from klayout_tools import drc
from klayout_tools.place_and_route import run_place_and_route
from klayout_tools.place_and_route_deck_warnings import (
    split_cuts_deck_warning,
    split_cuts_warning,
)
from test_place_and_route import (
    _GCD_RTL,
    _GF180MCU_CELL_LIBRARY,
    _REAL_GF180MCU_PNR_VARIANT,
    _base_request,
    _synth_netlist_path,
    _write_request,
)
from test_place_and_route import HAVE_OPENROAD as _HAVE_OPENROAD
from test_place_and_route_split_cuts_drc import _M1_M4, _ORFS_CONNECT, _RULES

pytestmark = [
    pytest.mark.skipif(
        not _HAVE_OPENROAD, reason="openroad is not installed on this machine"
    ),
    pytest.mark.skipif(
        _REAL_GF180MCU_PNR_VARIANT is None,
        reason="no real 5LM gf180mcu_fd_sc_mcu9t5v0 install resolves",
    ),
    pytest.mark.usefixtures("real_build_identity_git"),
]


def test_integration_real_openroad_split_cuts_are_measured_against_the_deck(
    tmp_path, monkeypatch
):
    """One tuned route: the DEF carries the single-cut ``-264``-spacing vias
    the issue reports, and the response's counts are the deck's own."""
    root, variant = _REAL_GF180MCU_PNR_VARIANT
    monkeypatch.setenv("PDK_ROOT", root)
    monkeypatch.setenv("PDK", variant)

    from klayout_tools.synthesize import run_synthesize

    (tmp_path / "gcd.v").write_text(_GCD_RTL, encoding="utf-8")
    synth_request = _write_request(
        tmp_path / "synth_request.json",
        {
            "engine": "yosys",
            "sources": ["gcd.v"],
            "hdl_toplevel": "gcd",
            "pdk": {"cell_library": _GF180MCU_CELL_LIBRARY},
        },
    )
    synth_report = run_synthesize(synth_request)
    request_path = _write_request(
        tmp_path / "pnr_request.json",
        _base_request(
            netlist=_synth_netlist_path(synth_request, "gcd", synth_report["run_id"]),
            pdk={"cell_library": _GF180MCU_CELL_LIBRARY},
            floorplan={
                "method": "utilization",
                "utilization_pct": 38,
                "aspect_ratio": 1.0,
                "core_margin_um": 2.0,
                "site": "GF018hv5v_green_sc9",
            },
            io={"layer_h": "Metal3", "layer_v": "Metal4"},
            constraints={"clock_port": "clk", "clock_period_ns": 10.0},
            power={"preset": "gf180mcu_9t_6M", "connects": [_ORFS_CONNECT]},
        ),
    )

    report = run_place_and_route(request_path)

    assert_lef_rule_skips(report, GF180MCU_SKIPPED_LEF_RULES, check_warnings=False)
    assert report["stage_reached"] == "route"
    assert report["route_drc_violation_count"] == 0
    # The geometry the issue reports: the two stacks adjacent to Metal3 are
    # single-cut vias on a 256 DBU (0.128 um) pitch with negative spacing.
    def_text = Path(report["def_path"]).read_text(encoding="utf-8", errors="replace")
    assert "+ CUTSIZE 520 520" in def_text
    assert def_text.count("+ CUTSPACING -264 -264") == 2
    assert "_1_1_256_256 + VIARULE Via2_GEN_HH" in def_text
    assert "_1_1_256_256 + VIARULE Via3_GEN_HH" in def_text

    block = report["power"]["split_cuts_drc"]
    standalone = drc.run_drc(
        report["gds_path"], "gf180mcu", top="gcd", rules=_RULES, max_violations=0
    )
    assert block["status"] == "violations"
    assert block["rules_checked"] == _RULES
    assert block["violation_count"] == standalone["violation_count"] > 0
    assert block["rule_counts"] == {
        **dict.fromkeys(_RULES, 0),
        **standalone["rule_counts"],
    }
    for rule in ("via2.width.1", "via3.width.1", "via2.ongrid.1", "via3.ongrid.1"):
        assert block["rule_counts"][rule] > 0

    warnings = report["warnings"]
    assert split_cuts_warning("Metal3", 0.128, *_M1_M4) not in warnings
    assert split_cuts_deck_warning(block) in warnings
    pitch = [w for w in warnings if w.startswith("split_cuts pitch warning")]
    assert len(pitch) == 2
    assert "Metal2-Metal3: 0.26 x 0.26 um cut" in pitch[0]
    assert "Metal3-Metal4: 0.26 x 0.26 um cut" in pitch[0]
    assert "MANUFACTURINGGRID 0.005 um" in pitch[1]
