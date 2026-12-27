"""The access report and openings for ``klt lef-abstract`` (issue #10902)
against what a LEF reader actually receives: point contacts, grids finer than
the LEF's four decimals, and current-density tables in the tech LEF. Split
from ``tests/test_lef_abstract_obs_access.py``, whose fabricated install and
layouts it reuses.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from test_lef_abstract_obs_access import (
    _STACKED,
    _TECH_LEF_TEXT,
    DBU_UM,
    MET1_NET,
    MET2_NET,
    MET3_NET,
    _box_um,
    _descriptor,
    _layout,
    _obs_regions,
    _opening,
    _pin,
    _pin_warnings,
    _run,
    _with,
)

_ENCLOSED_WARNING = (
    "pin 'A': PORT on met1 is open on top layer met3, but its opening does "
    "not reach the outline edge (enclosed or blocked by drawn metal)"
)


@pytest.mark.parametrize(("gap_um", "blocked"), [(0.0, True), (DBU_UM, False)])
def test_metal_meeting_at_a_point_blocks_the_slot(
    tmp_path, monkeypatch, gap_um, blocked
):
    """Two ``met3`` rectangles that meet at (1.5, 1.0) close the slot: the
    free areas below and above only touch there. One database unit of gap
    between them is a real opening."""
    report = _run(
        tmp_path,
        monkeypatch,
        obs_mode="coarse",
        layout=_layout(
            _with(
                (MET3_NET, (0.0, 0.6, 1.5, 1.0)),
                (MET3_NET, (1.5 + gap_um, 1.0, 5.0, 1.5)),
            )
        ),
    )
    assert _pin_warnings(report) == ([_ENCLOSED_WARNING] if blocked else [])


def test_slot_touching_the_outline_at_one_point_is_blocked(tmp_path, monkeypatch):
    """Two 45-degree ``met3`` shapes cover the foot of the slot, leaving a
    notch whose tip is the only thing that reaches the outline."""
    layout = _layout()
    for points in (
        [(0.0, 0.0), (1.5, 0.0), (1.0, 0.5), (0.0, 0.5)],
        [(1.5, 0.0), (5.0, 0.0), (5.0, 0.5), (2.0, 0.5)],
    ):
        polygon = kdb.DPolygon([kdb.DPoint(x, y) for x, y in points])
        layout.top_cell().shapes(layout.layer(*MET3_NET)).insert(polygon)
    report = _run(tmp_path, monkeypatch, obs_mode="coarse", layout=layout)
    assert _pin_warnings(report) == [_ENCLOSED_WARNING]


#: A grid finer than the LEF's four decimals (``DATABASE MICRONS 20000``).
_FINE_DBU_UM = 0.00005


def test_gap_closed_by_the_four_decimal_output_is_reported(tmp_path, monkeypatch):
    """The database leaves one unit between two ``met3`` strips across the
    slot; both edges are written as ``1.5001``, so a reader of the LEF finds
    the slot closed, and the report must say so."""
    report = _run(
        tmp_path,
        monkeypatch,
        obs_mode="coarse",
        layout=_layout(
            _with(
                (MET3_NET, (0.0, 0.5, 1.50005, 0.6)),
                (MET3_NET, (1.5001, 0.5, 5.0, 0.6)),
            ),
            dbu_um=_FINE_DBU_UM,
        ),
    )
    met3 = _obs_regions(report["_lef_text"], _FINE_DBU_UM)["met3"]
    strip = kdb.Box(0, 10000, 100000, 12000)  # (0, 0.5) - (5, 0.6) um
    assert (kdb.Region(strip) - met3).is_empty()
    assert _pin_warnings(report) == [_ENCLOSED_WARNING]


def test_fine_grid_margin_survives_the_four_decimal_output(tmp_path, monkeypatch):
    """A PORT off the LEF's output step: the margin between the written PORT
    and the written opening is still at least WIDTH + SPACING."""
    port_um = (1.00025, 2.00025, 2.00025, 4.00025)
    report = _run(
        tmp_path,
        monkeypatch,
        obs_mode="coarse",
        layout=_layout({**_STACKED, MET1_NET: [port_um]}, dbu_um=_FINE_DBU_UM),
    )
    port_text = report["_lef_text"].split("LAYER met1 ;")[1].split()[1:5]
    left, bottom, right, top = (round(float(v) / _FINE_DBU_UM) for v in port_text)
    outline = kdb.Region(kdb.Box(0, 0, 200000, 200000))
    regions = _obs_regions(report["_lef_text"], _FINE_DBU_UM)
    window = (outline - regions["met2"]).bbox()
    margin = 8000  # 0.4 um
    assert left - window.left >= margin
    assert bottom - window.bottom >= margin
    assert window.right - right >= margin
    assert window.top - top >= margin
    assert _pin_warnings(report) == []


@pytest.mark.parametrize("table_first", [True, False])
def test_current_density_table_does_not_size_the_window(
    tmp_path, monkeypatch, table_first
):
    """A table's ``WIDTH`` axis is not the layer's width, in either order."""
    table = (
        "  ACCURRENTDENSITY RMS\n    FREQUENCY 100 ;\n    WIDTH 0.05 ;\n"
        "    TABLEENTRIES 1.0 ;\n"
    )
    rules = "  WIDTH 0.2 ;\n  SPACING 0.2 ;\n"
    report = _run(
        tmp_path,
        monkeypatch,
        obs_mode="coarse",
        tech_lef_text=_TECH_LEF_TEXT.replace(
            rules, table + rules if table_first else rules + table
        ),
    )
    assert _opening(report["_lef_text"], "met2").bbox() == _box_um(0.6, 1.6, 2.4, 4.4)


def _add_polygon(layout: kdb.Layout, gds_pair: tuple, points_um: list) -> None:
    polygon = kdb.DPolygon([kdb.DPoint(x, y) for x, y in points_um])
    layout.top_cell().shapes(layout.layer(*gds_pair)).insert(polygon)


def test_merging_shapes_does_not_level_away_sloped_metal(tmp_path, monkeypatch):
    """On a 10 nm grid the two ``met2`` rectangles cut the sloped edge where
    both crossings round to y = 2.00, the PORT's bottom edge: a merge of the
    drawn shapes no longer holds the metal that lies over pin A."""
    sloped = [(0.0, 1.0), (0.0, 2.01), (10.0, 1.99), (10.0, 1.0)]
    drawn = {
        MET1_NET: [(3.0, 2.0, 4.0, 4.0)],
        MET2_NET: [
            (0.0, 1.0, 3.0, 2.1),
            (7.0, 1.0, 10.0, 2.1),
            (0.0, 0.0, 1.0, 1.0),
            (9.0, 9.0, 10.0, 10.0),
        ],
    }
    layout = _layout(drawn, dbu_um=0.01)
    _add_polygon(layout, MET2_NET, sloped)
    pin = {"name": "A", "layer": list(MET1_NET), "x": 3.5, "y": 3.0}
    report = _run(
        tmp_path,
        monkeypatch,
        obs_mode="coarse",
        layout=layout,
        descriptor=_descriptor([pin]),
    )
    read_dbu = 0.0005
    metal = kdb.Region(
        kdb.DPolygon([kdb.DPoint(x, y) for x, y in sloped]).to_itype(read_dbu)
    )
    obs = _obs_regions(report["_lef_text"], read_dbu)["met2"]
    assert (metal - obs).is_empty()
    assert _pin(report)["obs_covering_layers"] == ["met2"]


@pytest.mark.parametrize(
    "drawn",
    [
        pytest.param(_with((MET2_NET, (0.8, 1.0, 2.2, 2.00005))), id="inside-bbox"),
        pytest.param(
            {
                MET1_NET: [(1.0, 2.0, 2.0, 4.0)],
                MET2_NET: [(0.8, 1.0, 2.2, 2.00005)],
            },
            id="is-the-bbox",
        ),
    ],
)
def test_fine_grid_metal_is_not_rounded_inward(tmp_path, monkeypatch, drawn):
    """A rectilinear edge one database unit over the PORT is written outward,
    whether it falls inside the bounding rectangle or defines it."""
    report = _run(
        tmp_path,
        monkeypatch,
        obs_mode="coarse",
        layout=_layout(drawn, dbu_um=_FINE_DBU_UM),
    )
    strip = kdb.Region(kdb.DBox(0.8, 1.0, 2.2, 2.00005).to_itype(_FINE_DBU_UM))
    obs = _obs_regions(report["_lef_text"], _FINE_DBU_UM)["met2"]
    assert (strip - obs).is_empty()
    assert _pin(report)["obs_covering_layers"] == ["met2"]


def test_fine_grid_leaves_no_ring_around_a_lone_pin(tmp_path, monkeypatch):
    """The pin's own metal is not grown, so its layer gets no ``OBS``."""
    port_um = (1.00005, 2.00005, 2.00005, 4.00005)
    report = _run(
        tmp_path,
        monkeypatch,
        obs_mode="coarse",
        layout=_layout({MET1_NET: [port_um]}, dbu_um=_FINE_DBU_UM),
    )
    assert "met1" not in _obs_regions(report["_lef_text"], _FINE_DBU_UM)


def test_coverage_uses_the_written_coordinates(tmp_path, monkeypatch):
    """On a 1.25 nm grid the PORT bottom 2.01125 is written as ``2.0112``,
    below the sloped ``met2`` edge near the pin's right side. Snapping the
    written figures back onto the layout grid would erase that overlap."""
    dbu_um = 0.00125
    layout = _layout({MET1_NET: [(1.0, 2.01125, 2.0, 4.0)]}, dbu_um=dbu_um)
    _add_polygon(layout, MET2_NET, [(0.0, 1.0), (0.0, 2.01), (4.0, 2.0125), (4.0, 1.0)])
    report = _run(tmp_path, monkeypatch, layout=layout)
    assert _pin(report)["obs_covering_layers"] == ["met2"]
    assert _pin_warnings(report) == [
        "pin 'A': PORT on met1 is covered by OBS on higher layer(s): met2"
    ]
