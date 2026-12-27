"""The ``power.straps[]`` echo of ``klt place-and-route``'s response.

Issue #10704: each echoed strap is the whole validated record -- ``layer``,
``width_um``, ``pitch_um``, ``offset_um``, ``spacing_um``, ``followpins`` and
``extend_to_boundary`` -- in input or resolved-preset order, so a preset
run's geometry is auditable from the response alone. The unit tests pin the
echo itself; the stubbed floorplan run moved here from
``tests/test_place_and_route.py`` pins the explicit-strap record end to end
against the Tcl that was applied.
"""

from __future__ import annotations

import os

import pytest

from klayout_tools.place_and_route import _validate_power, run_place_and_route
from klayout_tools.place_and_route_power_echo import power_response_block
from klayout_tools.place_and_route_request import _validate_library
from test_place_and_route import (
    _EXPECTED_PRESET_STRAPS,
    _PRESET_CELL_LIBRARIES,
    _script_lines,
    _setup_success_env,
    _stub_openroad_success,
)

#: The library each preset's echo is built under. ASAP7 resolves its
#: per-library inputs only under the RVT names, as a real request does.
_ECHO_CELL_LIBRARIES = {
    **_PRESET_CELL_LIBRARIES,
    "asap7sc7p5t": "asap7sc7p5t_rvt",
}


@pytest.mark.parametrize("preset_name", sorted(_ECHO_CELL_LIBRARIES))
def test_preset_straps_echo_every_validated_field_in_preset_order(preset_name):
    """A preset request holds only the name; the response must still carry
    each resolved strap's width, pitch, offset, spacing and both flags, in
    the preset's own order."""
    cell_library = _ECHO_CELL_LIBRARIES[preset_name]
    library = _validate_library(None, cell_library)
    validated = _validate_power({"preset": preset_name}, cell_library, library)

    power_info, _ = power_response_block(
        validated, cell_library, library, "floorplan", []
    )

    assert power_info["preset"] == preset_name
    assert power_info["straps"] == _EXPECTED_PRESET_STRAPS[preset_name]


def test_explicit_straps_echo_every_validated_field_in_request_order():
    """Explicit straps come back in request order with the validated values:
    numbers as floats, the ``0.0`` offset and ``false`` flags when omitted,
    ``spacing_um`` numeric when given and ``None`` when not, and an opted-in
    ``extend_to_boundary`` preserved on its own strap alone."""
    validated = _validate_power(
        {
            "straps": [
                {
                    "layer": "met1",
                    "width_um": 0.48,
                    "pitch_um": 5.44,
                    "followpins": True,
                },
                {
                    "layer": "met4",
                    "width_um": 4,
                    "pitch_um": 40,
                    "offset_um": 20,
                    "spacing_um": 0.5,
                },
                {
                    "layer": "met5",
                    "width_um": 1.6,
                    "pitch_um": 27.2,
                    "extend_to_boundary": True,
                },
            ]
        }
    )

    power_info, _ = power_response_block(
        validated, "sky130_fd_sc_hd", None, "floorplan", []
    )

    assert power_info["preset"] is None
    assert power_info["straps"] == [
        {
            "layer": "met1",
            "width_um": 0.48,
            "pitch_um": 5.44,
            "offset_um": 0.0,
            "spacing_um": None,
            "followpins": True,
            "extend_to_boundary": False,
        },
        {
            "layer": "met4",
            "width_um": 4.0,
            "pitch_um": 40.0,
            "offset_um": 20.0,
            "spacing_um": 0.5,
            "followpins": False,
            "extend_to_boundary": False,
        },
        {
            "layer": "met5",
            "width_um": 1.6,
            "pitch_um": 27.2,
            "offset_um": 0.0,
            "spacing_um": None,
            "followpins": False,
            "extend_to_boundary": True,
        },
    ]


def test_echoed_straps_do_not_alias_the_validated_request():
    """The echo is a copy: a later edit to the response must not reach the
    validated block the Tcl was generated from."""
    validated = _validate_power(
        {"straps": [{"layer": "met1", "width_um": 1, "pitch_um": 5}]}
    )

    power_info, _ = power_response_block(
        validated, "sky130_fd_sc_hd", None, "floorplan", []
    )
    power_info["straps"][0]["width_um"] = 99.0

    assert validated["straps"][0]["width_um"] == 1.0


def test_stubbed_floorplan_with_spacing_and_connect_tuning_reproduces_platform_pdn(
    tmp_path, monkeypatch
):
    """Issue #1133: `straps[].spacing_um` -> `add_pdn_stripe -spacing`, and
    `power.connects[]` -> `add_pdn_connect -max_columns`/`-ongrid`/
    `-split_cuts` -- reproducing gf180's own
    `flow/platforms/gf180/openROAD/pdn/pdn_grid_strategy_9t_6M.cfg` (cited
    verbatim in the issue):

        add_pdn_stripe  -grid {block} -layer {Metal4} -width {4.480}
            -spacing {0.56} -pitch {44.8} -offset {22.4}
        add_pdn_connect -grid {block} -layers {Metal1 Metal4}
            -max_columns {5} -ongrid {Metal2 Metal3 Metal4}
            -split_cuts {Metal3 0.128}
        add_pdn_connect -grid {block} -layers {Metal4 Metal5}

    The `met5` strap, which no cited line names, opts into
    `-extend_to_boundary` (issue #9946) so the response carries a `true`
    flag beside the rail's `followpins` (issue #10704).
    """
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        target_stage="floorplan",
        power={
            "power_net": "VDD",
            "ground_net": "VSS",
            "straps": [
                {
                    "layer": "met1",
                    "width_um": 0.48,
                    "pitch_um": 5.44,
                    "followpins": True,
                },
                {
                    "layer": "met4",
                    "width_um": 4.480,
                    "pitch_um": 44.8,
                    "offset_um": 22.4,
                    "spacing_um": 0.56,
                },
                {
                    "layer": "met5",
                    "width_um": 1.6,
                    "pitch_um": 27.2,
                    "offset_um": 13.6,
                    "extend_to_boundary": True,
                },
            ],
            "connects": [
                {
                    "layers": ["met1", "met4"],
                    "max_columns": 5,
                    "ongrid": ["met2", "met3", "met4"],
                    "split_cuts": {"layer": "met3", "width_um": 0.128},
                }
                # `met4`/`met5` deliberately left untuned -- must fall back
                # to a plain `add_pdn_connect`, matching the platform
                # config's own `add_pdn_connect -grid {block} -layers
                # {Metal4 Metal5}` line (no via-stack flags).
            ],
        },
    )
    _stub_openroad_success(monkeypatch, stages=("floorplan",))

    report = run_place_and_route(request_path)

    assert report["status"] == "ok"
    # Issue #10704: every validated strap field is echoed, in request order
    # -- the given `spacing_um`, the `0.0` offset default, and both flags as
    # applied.
    assert report["power"]["straps"] == [
        {
            "layer": "met1",
            "width_um": 0.48,
            "pitch_um": 5.44,
            "offset_um": 0.0,
            "spacing_um": None,
            "followpins": True,
            "extend_to_boundary": False,
        },
        {
            "layer": "met4",
            "width_um": 4.48,
            "pitch_um": 44.8,
            "offset_um": 22.4,
            "spacing_um": 0.56,
            "followpins": False,
            "extend_to_boundary": False,
        },
        {
            "layer": "met5",
            "width_um": 1.6,
            "pitch_um": 27.2,
            "offset_um": 13.6,
            "spacing_um": None,
            "followpins": False,
            "extend_to_boundary": True,
        },
    ]
    assert report["power"]["connects"] == [
        {
            "layers": ["met1", "met4"],
            "max_columns": 5,
            "ongrid": ["met2", "met3", "met4"],
            "split_cuts": {"layer": "met3", "width_um": 0.128},
        },
        {
            "layers": ["met4", "met5"],
            "max_columns": None,
            "ongrid": None,
            "split_cuts": None,
        },
    ]

    floorplan_script = os.path.join(
        os.path.dirname(request_path),
        ".klt",
        "place-and-route",
        "pnr_gcd_floorplan.tcl",
    )
    floorplan_lines = _script_lines(floorplan_script)
    assert (
        "add_pdn_stripe -grid {grid} -layer {met4} -width {4.48} "
        "-spacing {0.56} -pitch {44.8} -offset {22.4}" in floorplan_lines
    )
    assert (
        "add_pdn_connect -grid {grid} -layers {met1 met4} -max_columns {5} "
        "-ongrid {met2 met3 met4} -split_cuts {met3 0.128}" in floorplan_lines
    )
    # No tuning given for met4/met5 -- falls back to the plain call, matching
    # the place_and_route module's prior (and the platform config's own)
    # untuned pair.
    assert "add_pdn_connect -grid {grid} -layers {met4 met5}" in floorplan_lines
    # ...and the echoed `extend_to_boundary: true` is the flag the Tcl applied.
    assert (
        "add_pdn_stripe -grid {grid} -layer {met5} -width {1.6} -pitch {27.2} "
        "-offset {13.6} -extend_to_boundary" in floorplan_lines
    )


def test_global_connections_echo_the_applied_rules_in_request_order():
    """Issue #10923: the caller's additive rules come back validated, in
    request order, each with the instance pattern that was applied -- the
    default when none was given."""
    validated = _validate_power(
        {
            "preset": "sky130hd",
            "global_connections": [
                {"net_role": "power", "pin_pattern": "^VDDMAC$"},
                {
                    "net_role": "ground",
                    "pin_pattern": "^VSSMAC$",
                    "inst_pattern": "^u_sram_.*$",
                },
            ],
        },
        "sky130_fd_sc_hd",
        None,
    )

    power_info, _ = power_response_block(
        validated, "sky130_fd_sc_hd", None, "floorplan", []
    )

    assert power_info["preset"] == "sky130hd"
    assert power_info["global_connections"] == [
        {"net_role": "power", "pin_pattern": "^VDDMAC$", "inst_pattern": ".*"},
        {
            "net_role": "ground",
            "pin_pattern": "^VSSMAC$",
            "inst_pattern": "^u_sram_.*$",
        },
    ]


def test_global_connections_echo_empty_without_rules_or_request_power():
    """No rules, no ``request.power``: ``[]``, and no supply count to
    restate -- ``null``, never a fabricated ``0``."""
    for power in (None, _validate_power({"preset": "sky130hd"})):
        power_info, _ = power_response_block(
            power, "sky130_fd_sc_hd", None, "floorplan", []
        )

        assert power_info["global_connections"] == []
        assert power_info["unconnected_supplies"] is None
        assert power_info["crossed_supplies"] is None
