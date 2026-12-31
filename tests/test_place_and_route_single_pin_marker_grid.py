"""Single-pin net markers land on the manufacturing grid (issue #12379).

The marker was sized in database units, so a gf180mcu merge wrote a 1 or 2 nm
Metal1 box off the 0.005 um grid: covered by the pin's own metal, so
``klt drc`` read the stream clean, and ``klt precheck``'s per-shape
``offgrid`` check failed on it.

Both fixtures are the issue's reproducer on the gf180mcu-shaped install: LEF
and DEF at 1000 units/um (the merge writes its own dbu) or 2000 (it coarsens
to the required 0.001), one unrouted net on a 0.4 um Metal1 pin.
"""

from __future__ import annotations

import json
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools import place_and_route
from klayout_tools import place_and_route_single_pin_nets as single_pin_nets
from klayout_tools.cli import main
from klayout_tools.extract_abstract import DEF_NET_NAME_PROPERTY_ID
from test_place_and_route import _stub_openroad_success, run_place_and_route
from test_place_and_route_output_dbu import (
    _CELL,
    _GF180MCU_CELL_LIBRARY,
    _METAL1,
    _build_gf180mcu_fixture,
    _build_gf180mcu_from_def_env,
    _from_def_report,
    _gf180mcu_full_flow_env,
    _read,
)

_ROUTE = "\n  + ROUTED Metal1 ( 1000 1000 ) Via1_HH"

#: ``units -> the marker`` at the written 0.001 um dbu: the manufacturing grid
#: cell at the pin centre, kept on even source-dbu edges (issue #9197).
_ON_GRID_MARKER = {
    1000: kdb.Box(200, 200, 210, 210),
    2000: kdb.Box(200, 200, 205, 205),
}
#: A 4 nm pin holds no 5 nm square, so only an off-grid marker can name it.
_SLIVER_MARKER_UM = {
    1000: [0.002, 0.002, 0.004, 0.004],
    2000: [0.002, 0.002, 0.003, 0.003],
}
_UNITS = pytest.mark.parametrize("units", [1000, 2000], ids=["native", "coarsened"])


def _make_variant(
    *,
    lefs: list[Path],
    cell_gds: Path,
    def_path: Path,
    units: int,
    routed: bool = False,
    pin_dbu: int = 400,
) -> None:
    """Rewrite the shared gf180mcu fixture in place as one variant."""
    for path in (*lefs, def_path):
        text = path.read_text(encoding="utf-8")
        text = text.replace("MICRONS 2000", f"MICRONS {units}")
        side = f"{pin_dbu / 1000:g}"
        text = text.replace("RECT 0 0 0.1 0.1", f"RECT 0 0 {side} {side}")
        # The shared DEF's route is a bare via, which draws no top-cell wire:
        # the unrouted variants drop it, the control draws a 0.2..0.6 um one.
        start, end = units // 5, 3 * units // 5
        wire = f"\n  + ROUTED Metal1 ( {start} {start} ) ( {end} * )"
        text = text.replace(_ROUTE, wire if routed else "")
        path.write_text(text, encoding="utf-8")
    layout = kdb.Layout()
    layout.dbu = 0.001
    layout.create_cell(_CELL).shapes(layout.layer(*_METAL1)).insert(
        kdb.Box(0, 0, pin_dbu, pin_dbu)
    )
    layout.write(str(cell_gds))


def _merge(tmp_path: Path, units: int, **variant) -> tuple[dict, str]:
    """The variant through the shared DEF-to-GDS merge."""
    kwargs = _build_gf180mcu_fixture(tmp_path, "merge")
    _make_variant(
        lefs=[Path(kwargs["tech_lef"]), Path(kwargs["cell_lef"])],
        cell_gds=next(tmp_path.rglob(f"{_GF180MCU_CELL_LIBRARY}.gds")),
        def_path=Path(kwargs["def_path"]),
        units=units,
        **variant,
    )
    info = place_and_route._merge_def_to_gds(**kwargs)
    return info, str(kwargs["out_path"])


def _install_views(root: Path) -> tuple[list[Path], Path]:
    lefs = sorted(root.rglob(f"{_GF180MCU_CELL_LIBRARY}*lef"))
    assert len(lefs) == 2
    return lefs, next(root.rglob(f"{_GF180MCU_CELL_LIBRARY}.gds"))


def _from_def(tmp_path, monkeypatch, capsys, units: int, **variant) -> dict:
    def_path = _build_gf180mcu_from_def_env(tmp_path, monkeypatch)
    lefs, cell_gds = _install_views(tmp_path / "install")
    _make_variant(
        lefs=lefs, cell_gds=cell_gds, def_path=def_path, units=units, **variant
    )
    return _from_def_report(capsys, tmp_path, def_path, "from_def")


def _route_stage(tmp_path, monkeypatch, units: int, **variant) -> dict:
    """The full flow with OpenROAD stubbed to "route" the variant's DEF."""
    request_path = _gf180mcu_full_flow_env(tmp_path, monkeypatch)
    lefs, cell_gds = _install_views(tmp_path / "install")
    routed_def = tmp_path / "routed.def"
    _make_variant(
        lefs=lefs, cell_gds=cell_gds, def_path=routed_def, units=units, **variant
    )
    _stub_openroad_success(monkeypatch, def_text=routed_def.read_text("utf-8"))
    report = run_place_and_route(request_path)
    assert report["stage_reached"] == "route"
    return report


def _klt(capsys, *args: str) -> dict:
    capsys.readouterr()
    assert main([*args, "--format", "json"]) == 0
    return json.loads(capsys.readouterr().out)


def _named_boxes(gds_path: str) -> list[kdb.Box]:
    """The top cell's Metal1 shapes carrying the DEF net name ``net1``."""
    layout = _read(gds_path)
    shapes = layout.cell("top").shapes(layout.find_layer(*_METAL1)).each()
    return [
        shape.bbox()
        for shape in shapes
        if shape.property(DEF_NET_NAME_PROPERTY_ID) == "net1"
    ]


def _assert_on_grid_output(capsys, gds_path: str, units: int) -> None:
    layout = _read(gds_path)
    assert layout.dbu == pytest.approx(0.001)
    assert _named_boxes(gds_path) == [_ON_GRID_MARKER[units]]

    index = layout.find_layer(*_METAL1)
    metal = kdb.Region(layout.cell("top").begin_shapes_rec(index))
    assert (metal ^ kdb.Region(kdb.Box(0, 0, 400, 400))).is_empty()

    precheck = _klt(
        capsys, "precheck", gds_path, "--grid-um", "0.005", "--deck", "gf180mcu"
    )
    offgrid = [check for check in precheck["checks"] if check["name"] == "offgrid"]
    assert [check["status"] for check in offgrid] == ["pass"]
    assert _klt(capsys, "drc", gds_path, "--deck", "gf180mcu")["status"] == "clean"
    extracted = _klt(
        capsys, "extract", gds_path, "--deck", "gf180mcu", "--def-net-names"
    )
    assert [net["name"] for net in extracted["nets"]] == ["net1"]


@_UNITS
def test_merge_marker_passes_the_offgrid_precheck(tmp_path, capsys, units):
    info, gds_path = _merge(tmp_path, units)

    assert info["def_net_names"] == {
        "single_pin_markers": 1,
        "unresolved_single_pin_nets": [],
    }
    _assert_on_grid_output(capsys, gds_path, units)


@_UNITS
def test_from_def_output_is_on_grid(tmp_path, monkeypatch, capsys, units):
    report = _from_def(tmp_path, monkeypatch, capsys, units)

    assert "off_grid_markers" not in report["def_net_names"]
    assert not [w for w in report["warnings"] if "manufacturing grid" in w]
    _assert_on_grid_output(capsys, report["gds_path"], units)


@pytest.mark.usefixtures("real_build_identity_git")
@_UNITS
def test_route_stage_output_is_on_grid(tmp_path, monkeypatch, capsys, units):
    report = _route_stage(tmp_path, monkeypatch, units)

    assert "off_grid_markers" not in report["def_net_names"]
    assert not [w for w in report["warnings"] if "manufacturing grid" in w]
    _assert_on_grid_output(capsys, report["gds_path"], units)


@_UNITS
def test_routed_control_has_no_marker_grid_finding(tmp_path, capsys, units):
    """On-grid routed metal names its own net: no marker, nothing to report."""
    info, gds_path = _merge(tmp_path, units, routed=True)

    assert info["def_net_names"] == {
        "single_pin_markers": 0,
        "unresolved_single_pin_nets": [],
    }
    assert single_pin_nets.off_grid_marker_warnings(info["def_net_names"]) == []
    # The one shape carrying the name is the routed wire itself.
    assert [box.width() > 400 for box in _named_boxes(gds_path)] == [True]
    precheck = _klt(
        capsys, "precheck", gds_path, "--grid-um", "0.005", "--deck", "gf180mcu"
    )
    offgrid = [check for check in precheck["checks"] if check["name"] == "offgrid"]
    assert [check["status"] for check in offgrid] == ["pass"]


def _assert_off_grid_finding(report: dict, units: int) -> None:
    """A marker that had to stay off grid is kept, and the report says where."""
    assert report["def_net_names"] == {
        "single_pin_markers": 1,
        "unresolved_single_pin_nets": [],
        "off_grid_markers": [
            {
                "net": "net1",
                "layer": "34/0",
                "bbox_um": _SLIVER_MARKER_UM[units],
                "grid_um": 0.005,
            }
        ],
    }
    [warning] = [w for w in report["warnings"] if "manufacturing grid" in w]
    for part in ("'net1'", "34/0", str(_SLIVER_MARKER_UM[units]), "0.005 um"):
        assert part in warning
    assert len(_named_boxes(report["gds_path"])) == 1


@_UNITS
def test_from_def_reports_an_off_grid_marker(tmp_path, monkeypatch, capsys, units):
    report = _from_def(tmp_path, monkeypatch, capsys, units, pin_dbu=4)

    _assert_off_grid_finding(report, units)


@pytest.mark.usefixtures("real_build_identity_git")
@_UNITS
def test_route_stage_reports_an_off_grid_marker(tmp_path, monkeypatch, units):
    report = _route_stage(tmp_path, monkeypatch, units, pin_dbu=4)

    _assert_off_grid_finding(report, units)


@pytest.mark.parametrize(
    ("grid_um", "dbu", "step"),
    [
        (0.005, 0.0005, 10),
        (0.005, 0.0005000000000000001, 10),  # a dbu read back from a stream
        (0.005, 0.001, 5),
        (0.005, 0.002, 5),  # 2.5 dbu per grid step: every second line
        (0.0005, 0.001, 1),
        (None, 0.001, None),
        (0.0, 0.001, None),
    ],
)
def test_grid_step(grid_um, dbu, step):
    assert single_pin_nets._grid_step(grid_um, dbu) == step


@pytest.mark.parametrize(
    ("coarsen_grid", "lef_step", "grid_step"),
    [(None, 1, None), (None, 1, 1), (None, 4, 4), (10, 1, 10)],
)
def test_candidates_are_unchanged_when_already_on_grid(
    coarsen_grid, lef_step, grid_step
):
    point = kdb.Point(1800, 500)
    assert single_pin_nets._marker_boxes(
        kdb, point, coarsen_grid, lef_step, grid_step
    ) == single_pin_nets._marker_boxes(kdb, point, coarsen_grid, lef_step)


def test_grid_cell_is_tried_past_an_odd_grid_line_conductor_edge():
    """Conductor ending at x = 205 dbu (on the 5 nm grid) cannot hold the
    even-edged 10 nm square around x = 202; the 5 nm grid cell fits."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top_cell = layout.create_cell("top")
    top_cell.shapes(layout.layer(*_METAL1)).insert(kdb.Box(0, 0, 205, 400))
    marker = single_pin_nets._covered_marker(
        kdb,
        layout,
        top_cell,
        kdb.Trans(),
        [{"layer": "Metal1", "bbox_um": [0.102, 0.1, 0.302, 0.3]}],
        {"Metal1": _METAL1},
        accepted=single_pin_nets._AcceptedMarkers(None),
        grid_step=5,
    )
    assert marker is not None
    assert marker[1] == kdb.Box(200, 200, 205, 205)


def test_prior_marker_lookup_finds_markers_of_mixed_sizes():
    """On-grid and fallback markers differ in size; the index must still
    return what KLayout's own touching query would."""
    accepted = single_pin_nets._AcceptedMarkers(None)
    shapes = kdb.Shapes()
    for i, x in enumerate(range(-150, 151, 7)):
        side = (2, 10)[i % 2]
        for y in (-64, -10, 0, 60):
            box = kdb.Box(x, y, x + side, y + side)
            shapes.insert(box)
            accepted.add(0, box, f"n{i}_{y}")

    for x in range(-160, 161, 3):
        for side in (2, 10):
            candidate = kdb.Box(x, -2, x + side, -2 + side)
            expected = {shape.box for shape in shapes.each_touching(candidate)}
            assert set(accepted.touching(0, candidate)) == expected
