"""Live half of ``tests/test_extract_openrcx.py`` (issue #12076): real OpenRCX
on a small routed sky130A design, and the SPEFs it writes read back by
``klt sta``."""

from __future__ import annotations

import os
from pathlib import Path

from klayout_tools import post_route_sta
from klayout_tools.extract_openrcx import run_openrcx_extract
from klayout_tools.post_route_sta import run_sta
from test_post_route_sta import _LIVE_ONLY, _propagated_constraints, _write_request

_ROUTED_DEF = Path(__file__).parent / "fixtures" / "openrcx" / "routed.def"


@_LIVE_ONLY
def test_live_openrcx_spefs_annotate_every_sta_net(tmp_path):
    _liberty, _corner, pdk_info = post_route_sta._resolve_liberty(
        "sky130_fd_sc_hd", "tt_025C_1v80", variant="sky130A"
    )
    _tech_lef, cell_lef = post_route_sta._resolve_lef("sky130_fd_sc_hd", pdk_info)
    sky130 = Path(os.environ["PDK_ROOT"]) / "sky130A"
    techlef = sky130 / "libs.ref" / "sky130_fd_sc_hd" / "techlef"
    rules = sky130 / "libs.tech" / "librelane"

    report = run_openrcx_extract(
        {
            "engine": "openrcx",
            "file": str(_ROUTED_DEF),
            "lefs": [cell_lef],
            "corners": {
                corner: {
                    "tech_lef": str(techlef / f"sky130_fd_sc_hd__{corner}.tlef"),
                    "rules": str(
                        rules / f"rules.openrcx.sky130A.{corner}.spef_extractor"
                    ),
                }
                for corner in ("min", "nom", "max")
            },
            "output_dir": "spef",
        },
        str(tmp_path),
    )

    assert report["engine_version"]
    assert [entry["net_count"] for entry in report["corners"].values()] == [10] * 3
    assert report["def_net_count"] == 10
    assert report["warnings"] == []

    sta = run_sta(
        _write_request(
            tmp_path / "request.json",
            {
                "def": str(_ROUTED_DEF),
                "spef": {
                    corner: str(tmp_path / "spef" / f"routed.{corner}.spef")
                    for corner in report["corners"]
                },
                "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
                "constraints": _propagated_constraints(propagated_clock=True),
            },
        ),
        pdk_variant="sky130A",
        work_dir=str(tmp_path / "sta"),
    )

    assert [entry["interconnect_corner"] for entry in sta["corners"]] == [
        "min",
        "nom",
        "max",
    ]
    for entry in sta["corners"]:
        annotation = entry["spef_annotation"]
        assert annotation["design_nets_total"] > 0
        assert annotation["design_nets_annotated"] == annotation["design_nets_total"]
        assert annotation["design_nets_missing_sample"] == []


@_LIVE_ONLY
def test_live_openrcx_reports_the_names_openroad_reads(tmp_path):
    _liberty, _corner, pdk_info = post_route_sta._resolve_liberty(
        "sky130_fd_sc_hd", "tt_025C_1v80", variant="sky130A"
    )
    _tech_lef, cell_lef = post_route_sta._resolve_lef("sky130_fd_sc_hd", pdk_info)
    sky130 = Path(os.environ["PDK_ROOT"]) / "sky130A"
    # `;` and `#` inside an identifier are part of it; a space is a file name's.
    routed = tmp_path / "top layout.def"
    text = _ROUTED_DEF.read_text(encoding="utf-8")
    routed.write_text(
        text.replace("DESIGN top ;", "DESIGN block;#1 ;"), encoding="utf-8"
    )

    report = run_openrcx_extract(
        {
            "engine": "openrcx",
            "file": routed.name,
            "lefs": [cell_lef],
            "corners": {
                "nom": {
                    "tech_lef": str(
                        sky130
                        / "libs.ref/sky130_fd_sc_hd/techlef"
                        / "sky130_fd_sc_hd__nom.tlef"
                    ),
                    "rules": str(
                        sky130
                        / "libs.tech/librelane"
                        / "rules.openrcx.sky130A.nom.spef_extractor"
                    ),
                }
            },
            "output_dir": "spef",
        },
        str(tmp_path),
    )

    assert report["design"] == "block;#1"
    assert report["def_net_count"] == 10
    assert report["warnings"] == []
    spef = tmp_path / "spef" / "top layout.nom.spef"
    assert '*DESIGN "block;#1"' in spef.read_text(encoding="utf-8")
