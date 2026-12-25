"""Same-layer stubs against the real engine (issue #11122).

A 20 x 20 um block whose supply pins are met2 shapes on its left and right
edges, obstructed on li1, met1, met3 and met4. Without ``pg_pin_stubs`` no
wiring reaches them (and a ``halo`` fails with ``PDN-0006``); with it both are
connected, the route is clean and the two supplies share no metal. Gated by
``_LIVE_ONLY`` (``post-route-sta-live`` CI lane, ``-m live_openroad``),
measured on OpenROAD 26Q3-1510-g6cb3f2b704 with sky130A.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import place_and_route_macro_pg_contact as contact
from klayout_tools.pdk import lef_files
from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from test_post_route_sta import _LIVE_ONLY

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_NETLIST = """module top (a, y);
  input a;
  output y;
  wire n1;
  sky130_fd_sc_hd__inv_1 u0 (.A(a), .Y(n1));
  pgblk u_blk (.A(n1), .Y(y));
endmodule
"""


def _pin(name: str, use: str, rect: str) -> str:
    return f"""  PIN {name}
    DIRECTION INOUT ;
    USE {use} ;
    PORT
      LAYER met2 ;
        RECT {rect} ;
    END
  END {name}
"""


def _macro_lef(vdd_y: int) -> str:
    """``vdd_y`` places the left-edge VDD pin; VSS stays on the right edge."""
    pins = (
        _pin("VDD", "POWER", f"0.0 {vdd_y}.0 0.6 {vdd_y + 1}.0")
        + _pin("VSS", "GROUND", "19.4 9.0 20.0 10.0")
        + _pin("A", "SIGNAL", "10.0 0.0 10.3 0.6")
        + _pin("Y", "SIGNAL", "10.0 19.4 10.3 20.0")
    )
    obs = "".join(
        f"    LAYER {layer} ;\n      RECT {box} ;\n"
        for layer, box in (
            ("li1", "0 0 20 20"),
            ("met1", "0 0 20 20"),
            ("met2", "1 1 19 19"),
            ("met3", "0 0 20 20"),
            ("met4", "0 0 20 20"),
        )
    )
    return f"""VERSION 5.8 ;
MACRO pgblk
  CLASS BLOCK ;
  ORIGIN 0 0 ;
  SIZE 20 BY 20 ;
  SYMMETRY X Y R90 ;
{pins}  OBS
{obs}  END
END pgblk
END LIBRARY
"""


#: The met2 straps the stubs start from: VSS at x 15.06 + 30k um, VDD 15 right.
_STRAPS = {"offset_um": 10}


def _request(
    tmp_path: Path,
    *,
    macro: dict | None = None,
    vdd_y: int = 9,
    straps: dict = _STRAPS,
) -> str:
    (tmp_path / "top.v").write_text(_NETLIST, encoding="utf-8")
    (tmp_path / "pgblk.lef").write_text(_macro_lef(vdd_y), encoding="utf-8")
    request = {
        "netlist": "top.v",
        "hdl_toplevel": "top",
        "seed": 1,
        "pdk": {
            "name": "sky130A",
            "cell_library": "sky130_fd_sc_hd",
            "corner": "tt_025C_1v80",
        },
        "floorplan": {
            "method": "explicit",
            "die_area_um": [0, 0, 100.28, 100.64],
            "core_area_um": [5.06, 5.44, 95.22, 95.2],
            "site": "unithd",
        },
        "io": {"layer_h": "met3", "layer_v": "met2"},
        "macros": [
            {
                "instance": "u_blk",
                "lef": "pgblk.lef",
                "x_um": 40.48,
                "y_um": 40.8,
                **(macro or {}),
            }
        ],
        "power": {
            "power_net": "VDD",
            "ground_net": "VSS",
            "straps": [
                {
                    "layer": "met1",
                    "width_um": 0.48,
                    "pitch_um": 5.44,
                    "followpins": True,
                },
                # The same-layer source of the stubs.
                {"layer": "met2", "width_um": 0.48, "pitch_um": 30, **straps},
                {"layer": "met5", "width_um": 1.6, "pitch_um": 30, "offset_um": 10},
            ],
        },
    }
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request), encoding="utf-8")
    return str(path)


def _supply_overlaps(report: dict, tmp_path: Path) -> list[str]:
    """Layers on which VDD and VSS wiring overlap, from the routed DEF."""
    tech_lef = lef_files("sky130_fd_sc_hd", variant="sky130A")["tech_lef"]
    lefs = [tech_lef, str(tmp_path / "pgblk.lef")]
    design = contact._Def(Path(report["def_path"]).read_text(), {"u_blk"})
    metal = [
        contact._metal(contact._read(design.reduced(net), lefs, design.dbu_um))
        for net in ("VDD", "VSS")
    ]
    return [
        layer
        for layer in sorted(set(metal[0]) & set(metal[1]))
        if not (metal[0][layer] & metal[1][layer]).is_empty()
    ]


@_LIVE_ONLY
def test_live_an_obstructed_boundary_pin_is_reported_untouched(tmp_path, monkeypatch):
    monkeypatch.setenv("PDK", "sky130A")

    report = run_place_and_route(_request(tmp_path), pdk_variant="sky130A")

    block = report["power"]["macro_pg_pins"]
    assert (block["status"], block["stubs"]) == ("measured", [])
    assert [(entry["pin"], entry["net"]) for entry in block["untouched"]] == [
        ("VDD", "VDD"),
        ("VSS", "VSS"),
    ]
    assert any("no wiring of its net touches" in w for w in report["warnings"])


@_LIVE_ONLY
def test_live_a_halo_over_the_obstructions_fails_pdngen(tmp_path, monkeypatch):
    """The issue's first workaround: the macro grid can only drop vias."""
    monkeypatch.setenv("PDK", "sky130A")
    request = _request(tmp_path, macro={"halo": {"left": 2, "right": 2}})

    with pytest.raises(PlaceAndRouteError, match="PDN-0006"):
        run_place_and_route(request, pdk_variant="sky130A")


@_LIVE_ONLY
@pytest.mark.parametrize(
    "changes",
    [
        {},
        {"macro": {"halo": {"left": 2, "right": 2}}},
        {"macro": {"orientation": "MX"}},
        # Rotated, the pins face the die's bottom and top edges, so each
        # needs a strap in line with it: VSS at x 50.98 and VDD at 54.98.
        {
            "macro": {"orientation": "R90"},
            "vdd_y": 5,
            "straps": {"offset_um": 15.92, "spacing_um": 3.52},
        },
    ],
    ids=["plain", "halo", "flipped", "rotated"],
)
def test_live_stubs_connect_both_pins_without_shorts(tmp_path, monkeypatch, changes):
    monkeypatch.setenv("PDK", "sky130A")
    macro = {"pg_pin_stubs": True, **changes.get("macro", {})}

    report = run_place_and_route(
        _request(tmp_path, **{**changes, "macro": macro}), pdk_variant="sky130A"
    )

    block = report["power"]["macro_pg_pins"]
    assert [(e["pin"], e["outcome"], e["layer"]) for e in block["stubs"]] == [
        ("VDD", "drawn", "met2"),
        ("VSS", "drawn", "met2"),
    ]
    assert (block["status"], block["untouched"]) == ("measured", [])
    assert not any("macro P/G pin" in w for w in report["warnings"])
    assert report["stages"][-1]["route_drc_violation_count"] == 0
    assert _supply_overlaps(report, tmp_path) == []
