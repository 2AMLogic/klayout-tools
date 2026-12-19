"""Request, Tcl, and routed geometry checks for boundary-reaching PDN straps."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from klayout_tools import place_and_route
from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from test_place_and_route import (
    _BASE_STRAPS,
    _GCD_RTL,
    _REAL_SG13G2_PNR_VARIANT,
    _SG13G2_CELL_LIBRARY,
    _SG13G2_STRAPS,
    HAVE_OPENROAD,
    _base_request,
    _script_lines,
    _setup_sg13g2_success_env,
    _stage_script,
    _stub_openroad_success,
    _synth_netlist_path,
    _write_request,
)


def test_power_normalizes_strap_numbers_and_defaults():
    validated = place_and_route._validate_power(
        {"straps": [{"layer": "met1", "width_um": 1, "pitch_um": 5}]}
    )
    strap = validated["straps"][0]
    assert strap == {
        "layer": "met1",
        "width_um": 1.0,
        "pitch_um": 5.0,
        "offset_um": 0.0,
        "spacing_um": None,
        "followpins": False,
        "extend_to_boundary": False,
    }
    assert validated["connects"] == []


@pytest.mark.parametrize("value", ["yes", "true", 1, 0, None, [True]])
def test_power_strap_extend_to_boundary_must_be_a_boolean_when_given(value):
    """Issue #9946: the opt-in is a JSON boolean only -- a truthy string or an
    integer must be refused by the indexed field name, never coerced."""
    with pytest.raises(
        PlaceAndRouteError,
        match=r"request\.power\.straps\[1\]\.extend_to_boundary must be a boolean",
    ):
        place_and_route._validate_power(
            {
                "straps": [
                    _BASE_STRAPS[0],
                    {**_BASE_STRAPS[1], "extend_to_boundary": value},
                ]
            }
        )


def test_power_strap_extend_to_boundary_omitted_defaults_to_false():
    validated = place_and_route._validate_power({"straps": _BASE_STRAPS})
    assert [strap["extend_to_boundary"] for strap in validated["straps"]] == [
        False,
        False,
        False,
    ]


def test_power_strap_extend_to_boundary_true_is_preserved_per_strap():
    """The flag is per strap: only the two entries that asked for it carry
    it, and the followpin rail left alone stays `False`."""
    straps = [dict(strap) for strap in _BASE_STRAPS]
    straps[1]["extend_to_boundary"] = True
    straps[2]["extend_to_boundary"] = True
    validated = place_and_route._validate_power({"straps": straps})
    assert [strap["extend_to_boundary"] for strap in validated["straps"]] == [
        False,
        True,
        True,
    ]


def _sg13g2_abutment_straps(extend: bool) -> list[dict[str, object]]:
    """The documented `sg13g2` recipe as explicit straps with the boundary
    opt-in (issue #9946) on the two top metals and left off the rail."""
    straps = [dict(strap) for strap in _SG13G2_STRAPS]
    for strap in straps[1:]:
        strap["extend_to_boundary"] = extend
    return straps


@pytest.mark.parametrize("extend", [True, False])
def test_sg13g2_strap_extend_to_boundary_reaches_only_the_flagged_stripes(
    tmp_path, monkeypatch, extend
):
    """Issue #9946: `straps[].extend_to_boundary` -> `add_pdn_stripe
    -extend_to_boundary`, appended to that strap's own call and nothing
    else. The flag is the last token so every call's existing prefix is
    byte-identical; the `Metal1` rail that did not ask for it is unchanged,
    and so are `define_pdn_grid`/`add_pdn_connect`/`pdngen`. An explicit
    `false` produces the same Tcl as an omitted key."""
    request_path = _setup_sg13g2_success_env(
        tmp_path,
        monkeypatch,
        target_stage="floorplan",
        power={"straps": _sg13g2_abutment_straps(extend)},
    )
    _stub_openroad_success(monkeypatch, stages=("floorplan",))

    report = run_place_and_route(request_path)

    assert report["status"] == "ok"
    floorplan_lines = _script_lines(_stage_script(request_path, "floorplan"))
    stripes = [line for line in floorplan_lines if line.startswith("add_pdn_stripe")]
    assert len(stripes) == 3
    assert stripes[0] == (
        "add_pdn_stripe -grid {grid} -layer {Metal1} -width {0.44} "
        "-pitch {7.56} -offset {0.0} -followpins"
    )
    suffix = " -extend_to_boundary" if extend else ""
    assert stripes[1] == (
        "add_pdn_stripe -grid {grid} -layer {TopMetal1} -width {2.2} "
        f"-spacing {{4.0}} -pitch {{75.6}} -offset {{13.6}}{suffix}"
    )
    assert stripes[2] == (
        "add_pdn_stripe -grid {grid} -layer {TopMetal2} -width {2.2} "
        f"-spacing {{4.0}} -pitch {{75.6}} -offset {{13.6}}{suffix}"
    )
    flagged = [line for line in floorplan_lines if "-extend_to_boundary" in line]
    assert flagged == (stripes[1:] if extend else [])
    assert (
        "define_pdn_grid -name {grid} -voltage_domains {CORE} -pins {TopMetal2}"
        in floorplan_lines
    )
    assert "add_pdn_connect -grid {grid} -layers {Metal1 TopMetal1}" in floorplan_lines
    assert (
        "add_pdn_connect -grid {grid} -layers {TopMetal1 TopMetal2}" in floorplan_lines
    )
    assert floorplan_lines.count("pdngen") == 1


#: The `sg13g2` tile's port-to-edge assignment for the issue #9946 runs:
#: every signal port an edge pin on two adjacent die edges, so identical
#: copies abut in both axes with no facing signal pins across a seam.
_SG13G2_TILE_PIN_CONSTRAINTS = [
    {"pins": ["clk", "rst_n", "start", "a_in[*]", "b_in[*]"], "edge": "west"},
    {"pins": ["done", "result[*]"], "edge": "south"},
]

_STRIPE_WIRE_RE = re.compile(
    r"^\s*(?:\+\s+ROUTED|NEW)\s+(\S+)\s+\d+\s+\+\s+SHAPE\s+STRIPE\s+"
    r"\(\s*(-?\d+)\s+(-?\d+)\s*\)\s+\(\s*(-?\d+)\s+(-?\d+)\s*\)"
)


def _def_stripe_spans(def_path: str):
    """``(die, spans)`` from a routed DEF, in DEF units: ``die`` is the
    four-coordinate ``DIEAREA``, and ``spans[net][layer]`` lists every
    ``SHAPE STRIPE`` wire's two centreline endpoints ``(x1, y1, x2, y2)``
    -- a via statement carries one point and is skipped."""
    text = Path(def_path).read_text(encoding="utf-8")
    die = tuple(
        int(value)
        for value in re.search(
            r"^DIEAREA \( (-?\d+) (-?\d+) \) \( (-?\d+) (-?\d+) \) ;",
            text,
            re.M,
        ).groups()
    )
    spans: dict[str, dict[str, list[tuple[int, int, int, int]]]] = {}
    net = None
    in_special_nets = False
    for line in text.splitlines():
        if line.startswith("SPECIALNETS"):
            in_special_nets = True
        elif line.startswith("END SPECIALNETS"):
            break
        elif in_special_nets and line.lstrip().startswith("- "):
            net = line.split()[1]
        elif in_special_nets and net is not None:
            match = _STRIPE_WIRE_RE.match(line)
            if match:
                layer, *points = match.groups()
                spans.setdefault(net, {}).setdefault(layer, []).append(
                    tuple(int(point) for point in points)
                )
    return die, spans


@pytest.mark.skipif(
    not HAVE_OPENROAD, reason="openroad is not installed on this machine"
)
@pytest.mark.skipif(
    _REAL_SG13G2_PNR_VARIANT is None,
    reason=(
        "no real sg13g2_stdcell LEF/liberty/GDS set resolves via "
        "_find_real_ihp_pnr_variant()"
    ),
)
@pytest.mark.parametrize("extend", [True, False])
def test_integration_real_openroad_pdn_extend_to_boundary_sg13g2(
    tmp_path, monkeypatch, extend
):
    """Issue #9946: `straps[].extend_to_boundary` carries the top-metal
    straps out to the *die* bounds on a real `openroad` + real
    IHP-Open-PDK install, and omitting it leaves them inside the core.

    The tile is the GCD worked example with every signal port an edge pin
    (`io.pin_constraints`, so the die margin is occupied -- a zero core
    margin is not available, issue #9946) and the documented `sg13g2` recipe
    as explicit straps, the opt-in on `TopMetal1`/`TopMetal2` only. The
    routed DEF's own `SPECIALNETS` is the measurement: with the opt-in each
    `TopMetal2` stripe's centreline runs from the die's west bound to its
    east bound and each `TopMetal1` stripe's from south to north, for `VDD`
    and `VSS` alike -- the vertical, non-pin layer included, i.e. `pdngen`'s
    default trim pass did not pull it back. Without the opt-in the same
    stripes stay strictly inside the die (the `TopMetal2` pair span the
    core's x-range and the `TopMetal1` pair end at their last rail
    connection), which is the supply island the issue reports.

    Verified live 2026-12-16 on `openroad 26Q3-1510-g6cb3f2b704` +
    IHP-Open-PDK v0.3.0: die `( 0 0 ) ( 127725 127725 )` at 1000 DBU/um,
    `TopMetal2` wires `( 0 102960 ) ( 127725 102960 )` and `TopMetal1`
    wires `( 99720 0 ) ( 99720 127725 )`, `route_drc_violation_count: 0`,
    and `klt drc --deck sg13g2` clean over the merged GDS. A 2x2 assembly
    of the routed tiles, abutted with no stitching, grades
    `power_connectivity.status: "match"` under `klt lvs`; see
    `docs/cli/place-and-route.md`, "Reaching the die boundary".
    """
    root, variant = _REAL_SG13G2_PNR_VARIANT
    monkeypatch.setenv("PDK_ROOT", root)
    monkeypatch.setenv("PDK", variant)

    from klayout_tools.synthesize import run_synthesize

    rtl_path = tmp_path / "gcd.v"
    rtl_path.write_text(_GCD_RTL, encoding="utf-8")
    synth_request = _write_request(
        tmp_path / "synth_request.json",
        {
            "engine": "yosys",
            "sources": ["gcd.v"],
            "hdl_toplevel": "gcd",
            "pdk": {"cell_library": _SG13G2_CELL_LIBRARY},
        },
    )
    synth_report = run_synthesize(synth_request)

    request_path = _write_request(
        tmp_path / "pnr_request.json",
        _base_request(
            netlist=_synth_netlist_path(synth_request, "gcd", synth_report["run_id"]),
            pdk={"cell_library": _SG13G2_CELL_LIBRARY},
            floorplan={
                "method": "utilization",
                "utilization_pct": 38,
                "aspect_ratio": 1.0,
                "core_margin_um": 4.0,
                "site": "CoreSite",
            },
            io={
                "layer_h": "Metal3",
                "layer_v": "Metal2",
                "pin_constraints": _SG13G2_TILE_PIN_CONSTRAINTS,
            },
            constraints={"clock_port": "clk", "clock_period_ns": 10.0},
            power={"straps": _sg13g2_abutment_straps(extend)},
        ),
    )

    report = run_place_and_route(request_path)

    assert report["status"] == "ok"
    assert report["stage_reached"] == "route"
    assert report["route_drc_violation_count"] == 0
    assert report["antenna_violation_count"] == 0
    signal_pins = [pin for pin in report["pins"] if pin["name"] not in ("VDD", "VSS")]
    assert len(signal_pins) == 52
    assert {pin["edge"] for pin in signal_pins} == {"west", "south"}

    die, spans = _def_stripe_spans(report["def_path"])
    for net in ("VDD", "VSS"):
        horizontal = spans[net]["TopMetal2"]
        vertical = spans[net]["TopMetal1"]
        assert len(horizontal) == 2
        assert len(vertical) == 2
        for x1, _y1, x2, _y2 in horizontal:
            x_span = (min(x1, x2), max(x1, x2))
            if extend:
                assert x_span == (die[0], die[2])
            else:
                assert die[0] < x_span[0] and x_span[1] < die[2]
        for _x1, y1, _x2, y2 in vertical:
            y_span = (min(y1, y2), max(y1, y2))
            if extend:
                assert y_span == (die[1], die[3])
            else:
                assert die[1] < y_span[0] and y_span[1] < die[3]
