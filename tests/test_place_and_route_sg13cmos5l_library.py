"""`sg13cmos5l_stdcell` (IHP SG13CMOS5L) reaches `route` on built-in defaults
and ships a `"sg13cmos5l"` PDN preset (issue #11310).

Split out of ``tests/test_place_and_route.py`` to keep that file under its
per-file size-ratchet ceiling; the fabricated-install / stubbed-OpenROAD
helpers are imported from it. Every value asserted here was read from
IHP-Open-PDK v.0.4.0 (release ``266cbed6``, the first release carrying
``ihp-sg13cmos5l/``): ``ihp-sg13cmos5l/libs.tech/librelane/config.tcl``,
``.../librelane/sg13cmos5l_stdcell/config.tcl`` and
``.../libs.ref/sg13cmos5l_stdcell/lef/{sg13cmos5l_stdcell,sg13cmos5l_tech}.lef``.
"""

from __future__ import annotations

import pytest

from helpers.pdk_install_fixtures import isolate_pdk_search_space as _isolate_pdk
from klayout_tools import place_and_route
from klayout_tools.place_and_route import PlaceAndRouteError
from klayout_tools.place_and_route_pdn_fit import strap_min_core_um
from klayout_tools.place_and_route_pin_access import (
    pin_access_risk,
    pin_access_warnings,
)
from klayout_tools.place_and_route_request import _validate_library
from test_place_and_route import (
    _EXPECTED_PRESET_CONNECTS,
    _EXPECTED_PRESET_STRAPS,
    _base_request,
    _make_pdk_install,
    _script_lines,
    _stage_script,
    _stub_merge_def_to_gds,
    _stub_openroad_success,
    _write,
    _write_request,
    run_place_and_route,
)
from test_place_and_route_library import _stage_lines
from test_place_and_route_pin_access import _buf, _lef, _pin

_CELL_LIBRARY = "sg13cmos5l_stdcell"
_CORNER = "typ_1p20V_25C"
_PRESET = "sg13cmos5l"
#: IHP's own LibreLane `config.tcl`: `DEFAULT_CORNER "nom_typ_1p20V_25C"`,
#: `PLACE_SITE "CoreSite"`, `FP_IO_HLAYER "Metal3"` / `FP_IO_VLAYER "Metal2"`.
_IO = {"layer_h": "Metal3", "layer_v": "Metal2"}
#: `DECAP_CELLS` (glob expanded against the LEF) then `FILL_CELLS`.
_FILLERS = (
    "sg13cmos5l_decap_4",
    "sg13cmos5l_decap_8",
    "sg13cmos5l_fill_1",
    "sg13cmos5l_fill_2",
)


def _setup_env(tmp_path, monkeypatch, **request_overrides) -> str:
    """A fabricated IHP-shaped `ihp-sg13cmos5l` install (single-underscore
    liberty name, process-named tech LEF beside the cell LEF, no
    `techlef/`) plus a request on IHP's own site and IO layers."""
    _isolate_pdk(monkeypatch, tmp_path)
    install_root = tmp_path / "install"
    _make_pdk_install(
        install_root,
        "ihp-sg13cmos5l",
        cell_library=_CELL_LIBRARY,
        corner=_CORNER,
        single_underscore_naming=True,
        ihp_style_lef=True,
        tech_lef_filename="sg13cmos5l_tech.lef",
    )
    monkeypatch.setenv("PDK_ROOT", str(install_root))
    _write(tmp_path / "gcd_synth.v", "// fake mapped netlist\n")
    request = _base_request(
        pdk={"cell_library": _CELL_LIBRARY, "corner": _CORNER},
        **{"io": _IO, **request_overrides},
    )
    request["floorplan"]["site"] = "CoreSite"
    return _write_request(tmp_path / "request.json", request)


def test_builtin_tables_carry_verified_reference_data():
    """Each per-library table names the `sg13cmos5l_stdcell` masters IHP's
    own LibreLane config pins, never sg13g2's under a cmos5l name."""
    assert place_and_route._CTS_BUFFER_CELLS[_CELL_LIBRARY] == "sg13cmos5l_buf_16"
    assert place_and_route._ANTENNA_DIODE_CELLS[_CELL_LIBRARY] == (
        "sg13cmos5l_antennanp",
        "A",
    )
    assert place_and_route._FILLER_CELLS[_CELL_LIBRARY] == (
        "sg13cmos5l_decap_4",
        "sg13cmos5l_decap_8",
        "sg13cmos5l_fill_1",
        "sg13cmos5l_fill_2",
    )
    assert place_and_route._POWER_PIN_PATTERNS[_CELL_LIBRARY] == (
        ("power", "^VDD$", True),
        ("ground", "^VSS$", True),
    )
    # "There are no endcap and welltie cells in ihp-sg13cmos5l".
    assert _CELL_LIBRARY not in place_and_route._TAPCELL_CELLS
    assert _CELL_LIBRARY in place_and_route._NO_TAPCELL_LIBRARIES
    assert place_and_route._tapcell_masters(_CELL_LIBRARY) == (None, None, None)
    # RT_MIN_LAYER "Metal2" / RT_MAX_LAYER "TopMetal1" over the 5-metal stack.
    assert place_and_route._ROUTING_LAYER_RANGE[_CELL_LIBRARY] == "Metal2-TopMetal1"
    assert place_and_route._ROUTING_LAYER_STACK[_CELL_LIBRARY] == (
        "Metal1",
        "Metal2",
        "Metal3",
        "Metal4",
        "TopMetal1",
    )
    assert place_and_route._signal_routing_layers(_CELL_LIBRARY) == (
        "Metal2",
        "Metal3",
        "Metal4",
        "TopMetal1",
    )
    # Metal1 carries the row rail, so no issue #1442 row-rail fallback entry.
    assert _CELL_LIBRARY not in place_and_route._ROW_RAIL_STRAP


def test_preset_resolves_to_ihp_librelane_geometry():
    validated = place_and_route._validate_power({"preset": _PRESET}, _CELL_LIBRARY)
    assert validated["preset"] == _PRESET
    assert validated["straps"] == _EXPECTED_PRESET_STRAPS[_PRESET]
    assert validated["connects"] == _EXPECTED_PRESET_CONNECTS[_PRESET]
    assert (validated["power_net"], validated["ground_net"]) == ("VDD", "VSS")
    # `offset + 2 x width + spacing`, the fit check's own minimum core size.
    rail, metal4, topmetal1 = validated["straps"]
    assert strap_min_core_um(metal4) == pytest.approx(14.0)
    assert strap_min_core_um(topmetal1) == pytest.approx(18.0)
    assert rail["followpins"] is True
    # No strap names a layer this 5-metal stack does not have.
    stack = place_and_route._ROUTING_LAYER_STACK[_CELL_LIBRARY]
    assert {s["layer"] for s in validated["straps"]} <= set(stack)


def test_preset_source_flags_its_one_derived_value():
    """The `Metal1` rail pitch is not in the cited config, so the citation
    must say so, exactly as `"sg13g2"`'s does."""
    source = place_and_route._PDN_PRESETS[_PRESET]["source"]
    assert source.startswith("IHP-Open-PDK@v.0.4.0:libs.tech/librelane/config.tcl")
    assert "sg13cmos5l_stdcell/config.tcl" in source
    for token in ("7.56", "NOT", "3.78", "CoreSite"):
        assert token in source


@pytest.mark.parametrize(
    "other", ["sg13g2_stdcell", "sky130_fd_sc_hd", "gf180mcu_fd_sc_mcu9t5v0"]
)
def test_preset_is_rejected_for_any_other_cell_library(other):
    with pytest.raises(
        PlaceAndRouteError,
        match=rf"request\.power\.preset 'sg13cmos5l' is a "
        rf"'sg13cmos5l_stdcell' recipe .*cell_library is '{other}'",
    ):
        place_and_route._validate_power({"preset": _PRESET}, other)


def test_preset_and_post_route_spef_compose():
    assert (
        place_and_route._require_extract_deck_for_cell_library(_CELL_LIBRARY)
        == "sg13cmos5l"
    )


def test_io_on_the_rail_layer_is_rejected_and_the_stack_ends_at_topmetal1():
    """`Metal1` is in the stack but reserved for the row rail and pin access,
    so a top-level pin there is refused with the routable set spelled out --
    which ends at `TopMetal1`: no `Metal5`/`TopMetal2` exists in this stack."""
    for field in ("layer_h", "layer_v"):
        io = {"layer_h": "Metal3", "layer_v": "Metal2", field: "Metal1"}
        with pytest.raises(
            PlaceAndRouteError,
            match=rf"request\.io\.{field} 'Metal1' is outside the signal routing "
            rf"range for cell_library 'sg13cmos5l_stdcell' "
            rf"\(Metal2-TopMetal1\).*Use one of: Metal2, Metal3, Metal4, TopMetal1$",
        ):
            place_and_route._validate_io(io, _CELL_LIBRARY, None)
    assert place_and_route._validate_io(_IO, _CELL_LIBRARY, None) == _IO


def test_default_range_stays_silent_for_metal1_pins(tmp_path):
    """Cells pin out on Metal1 and the range starts at Metal2: single-via
    access, so no issue #10010 pin-access warning."""
    lef = _lef(tmp_path, _buf(_pin("A", ["Metal1"]) + _pin("X", ["Metal1"])))
    assert pin_access_risk(_CELL_LIBRARY, None, lef) is None
    assert pin_access_warnings(_CELL_LIBRARY, None, lef) == []


def test_preset_reaches_route_with_no_request_library(tmp_path, monkeypatch):
    """Acceptance criterion 1: `power.preset` plus no `request.library`
    block reaches `route` with no missing-library-input error."""
    request_path = _setup_env(tmp_path, monkeypatch, power={"preset": _PRESET})
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)

    assert report["status"] == "ok"
    assert report["stage_reached"] == "route"
    assert report["gds_path"] is not None
    assert report["provenance"]["pdk"]["name"] == "ihp-sg13cmos5l"
    assert report["provenance"]["deck"]["name"] == f"{_CELL_LIBRARY}__{_CORNER}"
    power = report["power"]
    assert power["preset"] == _PRESET
    assert power["pdn"] is True
    assert power["global_connect"] is True
    assert power["tapcell_master"] is None
    assert power["endcap_master"] is None
    assert power["tapless"] is True
    assert power["filler_masters"] == list(_FILLERS)
    assert power["straps"] == _EXPECTED_PRESET_STRAPS[_PRESET]
    assert [connect["layers"] for connect in power["connects"]] == [
        ["Metal1", "Metal4"],
        ["Metal4", "TopMetal1"],
    ]
    assert power["row_rail"]["emitted"] is False


def test_preset_scripts_carry_the_ihp_recipe(tmp_path, monkeypatch):
    request_path = _setup_env(tmp_path, monkeypatch, power={"preset": _PRESET})
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    run_place_and_route(request_path)

    floorplan = _script_lines(_stage_script(request_path, "floorplan"))
    assert not any(line.startswith("tapcell") for line in floorplan)
    assert (
        "add_global_connection -net {VDD} -inst_pattern {.*} "
        "-pin_pattern {^VDD$} -power" in floorplan
    )
    assert (
        "add_global_connection -net {VSS} -inst_pattern {.*} "
        "-pin_pattern {^VSS$} -ground" in floorplan
    )
    assert (
        "define_pdn_grid -name {grid} -voltage_domains {CORE} -pins {TopMetal1}"
        in floorplan
    )
    assert (
        "add_pdn_stripe -grid {grid} -layer {Metal1} -width {0.44} "
        "-pitch {7.56} -offset {0.0} -followpins" in floorplan
    )
    assert (
        "add_pdn_stripe -grid {grid} -layer {Metal4} -width {1.0} "
        "-spacing {2.0} -pitch {50.0} -offset {10.0}" in floorplan
    )
    assert (
        "add_pdn_stripe -grid {grid} -layer {TopMetal1} -width {2.0} "
        "-spacing {4.0} -pitch {50.0} -offset {10.0}" in floorplan
    )
    assert "add_pdn_connect -grid {grid} -layers {Metal1 Metal4}" in floorplan
    assert "add_pdn_connect -grid {grid} -layers {Metal4 TopMetal1}" in floorplan
    assert "pdngen" in floorplan
    assert not any("TopMetal2" in line or "Metal5" in line for line in floorplan)

    cts = _script_lines(_stage_script(request_path, "cts"))
    assert (
        "clock_tree_synthesis -root_buf sg13cmos5l_buf_16 "
        "-buf_list sg13cmos5l_buf_16 "
        "-sink_clustering_enable -obstruction_aware"
    ) in cts
    assert not any("sg13g2_buf" in line for line in cts)

    route = _script_lines(_stage_script(request_path, "route"))
    assert "set_routing_layers -signal Metal2-TopMetal1" in route
    assert "repair_antennas sg13cmos5l_antennanp" in route
    fillers = "{" + " ".join(_FILLERS) + "}"
    assert f"filler_placement {fillers}" in route
    assert any(
        line.startswith("write_verilog ") and line.endswith(f"-remove_cells {fillers}")
        for line in route
    )
    assert not any("sg13g2_" in line for line in route)


def test_route_without_power_reaches_route(tmp_path, monkeypatch):
    """`request.power` omitted stays supported, as for every other library."""
    request_path = _setup_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)

    assert report["status"] == "ok"
    assert report["stage_reached"] == "route"
    assert report["power"]["pdn"] is False
    assert report["power"]["row_rail"]["emitted"] is False


def test_explicit_library_keys_override_the_builtins(tmp_path, monkeypatch):
    """Acceptance criterion 2: an explicit `request.library.*` key still wins
    over every built-in `sg13cmos5l_stdcell` default, key by key."""
    library = {
        "cts_buffer": "probe_buf_8",
        "antenna_diode": {"cell": "probe_diode", "pin": "DIODE"},
        "filler": ["probe_fill_1"],
        "route_layers": {"low": "Metal3", "high": "TopMetal1"},
        "power_pins": [
            {"net_role": "power", "pattern": "VDD", "primary": True},
            {"net_role": "ground", "pattern": "VSS", "primary": True},
        ],
        "tapcell": {"master": "probe_tap", "distance_um": 12},
    }
    request_path = _setup_env(
        tmp_path,
        monkeypatch,
        power={"preset": _PRESET},
        library=library,
        # IO layers must sit inside the overridden signal range.
        io={"layer_h": "Metal3", "layer_v": "Metal4"},
    )
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)

    assert report["status"] == "ok"
    assert report["stage_reached"] == "route"
    power = report["power"]
    assert power["preset"] == _PRESET
    assert power["tapcell_master"] == "probe_tap"
    assert power["tapless"] is False
    assert power["filler_masters"] == ["probe_fill_1"]
    # The preset geometry itself is untouched by the library overrides.
    assert power["straps"] == _EXPECTED_PRESET_STRAPS[_PRESET]

    floorplan = _script_lines(_stage_script(request_path, "floorplan"))
    assert any(
        line.startswith("tapcell ") and "probe_tap" in line for line in floorplan
    )
    assert any("-pin_pattern {VDD} -power" in line for line in floorplan)
    assert not any("^VDD$" in line for line in floorplan)

    cts = _script_lines(_stage_script(request_path, "cts"))
    assert (
        "clock_tree_synthesis -root_buf probe_buf_8 "
        "-buf_list probe_buf_8 "
        "-sink_clustering_enable -obstruction_aware"
    ) in cts
    assert not any("sg13cmos5l_buf_16" in line for line in cts)

    route = _script_lines(_stage_script(request_path, "route"))
    assert "set_routing_layers -signal Metal3-TopMetal1" in route
    assert "repair_antennas probe_diode" in route
    assert "filler_placement {probe_fill_1}" in route


def test_partial_override_keeps_the_other_builtins():
    """Only the overridden key changes; the generated Tcl still resolves
    every other input to the built-in entry (a caller overriding `filler`
    alone keeps IHP's CTS buffer, diode and routing range)."""
    library = _validate_library({"filler": ["probe_fill_1"]}, _CELL_LIBRARY)
    assert library == {"filler": ("probe_fill_1",)}
    assert (
        "clock_tree_synthesis -root_buf sg13cmos5l_buf_16 "
        "-buf_list sg13cmos5l_buf_16 "
        "-sink_clustering_enable -obstruction_aware"
    ) in _stage_lines(_CELL_LIBRARY, "cts", library=library)
    power = place_and_route._validate_power({"preset": _PRESET}, _CELL_LIBRARY)
    route = "\n".join(
        _stage_lines(_CELL_LIBRARY, "route", library=library, power=power)
    )
    assert "set_routing_layers -signal Metal2-TopMetal1" in route
    assert "repair_antennas sg13cmos5l_antennanp" in route
    assert "filler_placement {probe_fill_1}" in route
