"""`request.macros[].keepout` (issue #5313): a placement-only macro keep-out
that is independent of the PDN halo."""

from __future__ import annotations

from pathlib import Path

import pytest

from klayout_tools import place_and_route
from klayout_tools.place_and_route_macro_halo import _filler_blockage_lines
from klayout_tools.place_and_route_request import PlaceAndRouteError
from klayout_tools.place_and_route_script import (
    _macro_blockage_lines,
    _macro_pdn_grid_lines,
)


def _lef(path: Path, size: str = "  SIZE 5.0 BY 3.0 ;\n") -> None:
    path.write_text(
        "VERSION 5.7 ;\nMACRO blk\n  CLASS BLOCK ;\n"
        + size
        + "  PIN VOUT\n    DIRECTION OUTPUT ;\n    USE ANALOG ;\n  END VOUT\n"
        "END blk\nEND LIBRARY\n",
        encoding="utf-8",
    )


def _macros(tmp_path: Path, **extra) -> list[dict]:
    _lef(tmp_path / "m.lef")
    entry = {"instance": "u1", "lef": "m.lef", "x_um": 10, "y_um": 20, **extra}
    return place_and_route._validate_macros([entry], str(tmp_path))


def test_keepout_absent_is_none_and_emits_nothing(tmp_path):
    macros = _macros(tmp_path)
    assert macros[0]["keepout"] is None
    assert _macro_blockage_lines(macros) == []


def test_keepout_only_emits_one_blockage_and_no_pdn(tmp_path):
    macros = _macros(tmp_path, keepout=4)
    assert _macro_blockage_lines(macros) == [
        "create_blockage -region {6.0 16.0 19.0 27.0}"
    ]
    assert macros[0]["halo"] is None
    assert _macro_pdn_grid_lines(macros, {"straps": []}) == []


def test_halo_only_is_unchanged(tmp_path):
    macros = _macros(tmp_path, halo=1)
    assert _macro_blockage_lines(macros) == [
        "create_blockage -region {9.0 19.0 16.0 24.0}"
    ]


def test_both_use_per_side_max_and_pdn_halo_stays_halo(tmp_path):
    macros = _macros(
        tmp_path, halo={"left": 1, "right": 6}, keepout={"left": 3, "top": 2}
    )
    assert _macro_blockage_lines(macros) == [
        "create_blockage -region {7.0 20.0 21.0 25.0}"
    ]
    assert macros[0]["halo"] == {"left": 1.0, "bottom": 0.0, "right": 6.0, "top": 0.0}


def test_rotated_macro_swaps_footprint(tmp_path):
    macros = _macros(tmp_path, keepout=1, orientation="R90")
    assert _macro_blockage_lines(macros) == [
        "create_blockage -region {9.0 19.0 14.0 26.0}"
    ]


def test_missing_lef_size_is_named_error(tmp_path):
    _lef(tmp_path / "m.lef", size="")
    macros = place_and_route._validate_macros(
        [{"instance": "u1", "lef": "m.lef", "x_um": 0, "y_um": 0, "keepout": 2}],
        str(tmp_path),
    )
    with pytest.raises(PlaceAndRouteError, match=r"keepout for instance 'u1'"):
        _macro_blockage_lines(macros)


@pytest.mark.parametrize(
    ("value", "message"),
    [
        (-1, r"keepout must not be negative"),
        ({"left": -1}, r"keepout\.left must not be negative"),
        ({}, r"keepout must name at least one of"),
        ({"sideways": 1}, r"keepout has unknown side"),
        (True, r"keepout must be a number or an object"),
        ("3", r"keepout must be a number"),
    ],
)
def test_keepout_validation_errors(tmp_path, value, message):
    with pytest.raises(PlaceAndRouteError, match=message):
        _macros(tmp_path, keepout=value)


# -- the route stage's filler pass (issue #10894) --------------------------- #


def test_filler_blockage_lines_are_empty_without_a_margin(tmp_path):
    """No blockage, nothing to drop: the route Tcl stays byte-identical."""
    assert _filler_blockage_lines(_macros(tmp_path)) == []


def test_filler_blockage_lines_drop_exactly_the_blockage_regions(tmp_path):
    """The Tcl names the blockage `_macro_blockage_lines` writes -- here the
    keep-out-only rectangle of `test_keepout_only_emits_one_blockage_and_no_pdn`
    -- and converts each micron with the block's own `micronsToDbu`, the
    rounding `create_blockage` applies, so the match is on integers."""
    macros = _macros(tmp_path, keepout=4)
    (region,) = _macro_blockage_lines(macros)
    rect = region.split(" -region ", 1)[1]
    assert _filler_blockage_lines(macros) == [
        "set klt_block [ord::get_db_block]",
        "set klt_dropped {}",
        f"foreach klt_rect {{{rect}}} {{",
        "  set klt_dbu {}",
        "  foreach klt_v $klt_rect { lappend klt_dbu "
        "[$klt_block micronsToDbu $klt_v] }",
        "  lappend klt_dropped $klt_dbu",
        "}",
        "foreach klt_blk [$klt_block getBlockages] {",
        "  set klt_bb [odb::dbBlockage_getBBox $klt_blk]",
        "  set klt_rect [list [$klt_bb xMin] [$klt_bb yMin] "
        "[$klt_bb xMax] [$klt_bb yMax]]",
        "  if {[lsearch -exact $klt_dropped $klt_rect] < 0} continue",
        "  if {[odb::dbBlockage_isSoft $klt_blk]} continue",
        "  if {[odb::dbBlockage_getMaxDensity $klt_blk] != 0} continue",
        '  if {[odb::dbBlockage_getInstance $klt_blk] ne "NULL"} continue',
        "  odb::dbBlockage_destroy $klt_blk",
        "}",
    ]


def test_filler_blockage_lines_list_every_margined_macro(tmp_path):
    """One region per margined macro, a macro without one left out, and the
    list is the same one `_macro_blockage_lines` emits in the same order."""
    _lef(tmp_path / "m.lef")
    macros = place_and_route._validate_macros(
        [
            {"instance": "u1", "lef": "m.lef", "x_um": 10, "y_um": 20, "keepout": 4},
            {"instance": "u2", "lef": "m.lef", "x_um": 40, "y_um": 20},
            {
                "instance": "u3",
                "lef": "m.lef",
                "x_um": 10,
                "y_um": 50,
                "halo": {"left": 1, "right": 6},
            },
        ],
        str(tmp_path),
    )
    regions = [line.split(" -region ", 1)[1] for line in _macro_blockage_lines(macros)]
    assert regions == ["{6.0 16.0 19.0 27.0}", "{9.0 50.0 21.0 53.0}"]
    loop = _filler_blockage_lines(macros)[2]
    assert loop == "foreach klt_rect {{6.0 16.0 19.0 27.0} {9.0 50.0 21.0 53.0}} {"


def _route_lines(tmp_path, monkeypatch, **macro_fields) -> tuple[list[str], list[str]]:
    """Run the stubbed flow to `"route"` with one macro and return the
    floorplan- and route-stage scripts."""
    from test_place_and_route import (
        _script_lines,
        _setup_success_env,
        _stub_merge_def_to_gds,
        _stub_openroad_success,
    )

    _lef(tmp_path / "m.lef")
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        power={"preset": "sky130hd", "power_net": "VPWR", "ground_net": "VGND"},
        macros=[
            {
                "instance": "u1",
                "lef": "m.lef",
                "x_um": 10,
                "y_um": 20,
                **macro_fields,
            }
        ],
    )
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    place_and_route.run_place_and_route(request_path)
    scripts = Path(request_path).parent / ".klt" / "place-and-route"
    return (
        _script_lines(str(scripts / "pnr_gcd_floorplan.tcl")),
        _script_lines(str(scripts / "pnr_gcd_route.tcl")),
    )


def test_stubbed_route_drops_the_blockage_around_filler_placement(
    tmp_path, monkeypatch
):
    """Issue #10894: by the filler pass nothing movable is placed any more,
    so the route stage destroys the macro blockage right before
    `filler_placement` and re-creates it -- the identical `create_blockage`
    line the floorplan stage emitted -- right after `global_connect`, so
    the checkpoint and the DEF keep it."""
    floorplan, route = _route_lines(tmp_path, monkeypatch, keepout=4)
    blockage = "create_blockage -region {6.0 16.0 19.0 27.0}"
    assert floorplan.count(blockage) == 1
    drop_block = _filler_blockage_lines(_macros(tmp_path, keepout=4))
    # `set klt_block` also opens the routing-completeness block earlier in
    # the script; `set klt_dropped` is this block's own first unique line.
    assert blockage in route
    start = route.index("set klt_dropped {}") - 1
    assert route[start] == drop_block[0]
    filler = next(
        i for i, line in enumerate(route) if line.startswith("filler_placement")
    )
    assert filler == start + len(drop_block)
    assert route[start:filler] == drop_block
    assert route[filler + 1 : filler + 3] == ["global_connect", blockage]
    assert route.count(blockage) == 1
    assert sum("odb::dbBlockage_destroy" in line for line in route) == 1


def test_stubbed_route_without_a_macro_margin_touches_no_blockage(
    tmp_path, monkeypatch
):
    """The drop is scoped to the blockages this flow writes: a macro with
    neither `halo` nor `keepout` leaves the route Tcl exactly as it was."""
    floorplan, route = _route_lines(tmp_path, monkeypatch)
    assert not any("create_blockage" in line for line in floorplan)
    assert not any("lockage" in line or "klt_dropped" in line for line in route)
    assert any(line.startswith("filler_placement") for line in route)
