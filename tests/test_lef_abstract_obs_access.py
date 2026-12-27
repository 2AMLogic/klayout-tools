"""Pin access through the obstruction for ``klt lef-abstract`` (issue
#10902), end to end through ``run_lef_abstract``: the openings ``coarse``
mode cuts over lower-layer pins, and the per-pin ``obs_covering_layers``
report, in both ``--obs-mode`` values. The helpers are unit-tested in
``tests/test_lef_abstract_obs_access_unit.py``.

The fabricated install mirrors ``tests/test_lef_abstract_resource.py``'s;
layouts are built with ``klayout.db``. The tech LEF declares three routing
layers, each with a plain ``WIDTH`` and ``SPACING``. The default layout is the
issue's macro in miniature -- a ``met1`` bar carrying one pin, and
``met2``/``met3`` shapes in opposite corners whose coarse bounding rectangles
cover the bar::

    pin A   met1  (1.0, 2.0) - (2.0, 4.0)                 PORT
            met2  (0, 0) - (1, 1),   (9, 9) - (10, 10)   bbox = the outline
            met3  (0, 9) - (1, 10),  (9, 0) - (10, 1)    bbox = the outline

so the windows are PORT + (0.20 + 0.20) on ``met2`` and PORT + (0.30 + 0.30)
on ``met3``, the top layer, where a slot runs from the window to the nearer
bottom edge (``met3`` is VERTICAL). OBS geometry is read back from the
written LEF, so every figure below is what the abstract actually carries.
"""

from __future__ import annotations

import json
from pathlib import Path

import klayout.db as kdb
import pytest

import test_lef_abstract_resource as base
from klayout_tools.lef_abstract import run_lef_abstract
from klayout_tools.lef_header import parse_lef_header

DBU_UM = 0.001
OUTLINE_UM = 10.0
MET1_NET = (68, 20)
MET2_NET = (69, 20)
MET3_NET = (70, 20)
ZETA_NET = (67, 20)
ALPHA_NET = (71, 20)


def _layer_text(name, direction, width, spacing, pitch, offset) -> str:
    return (
        f"LAYER {name}\n  TYPE ROUTING ;\n  DIRECTION {direction} ;\n"
        f"  PITCH {pitch} ;\n  OFFSET {offset} ;\n"
        f"  WIDTH {width} ;\n  SPACING {spacing} ;\nEND {name}\n"
    )


_TECH_LEF_TEXT = (
    "VERSION 5.7 ;\nUNITS\n  DATABASE MICRONS 1000 ;\nEND UNITS\n"
    "MANUFACTURINGGRID 0.005 ;\n\n"
    + _layer_text("met1", "HORIZONTAL", 0.14, 0.14, 0.34, 0.17)
    + "\n"
    + _layer_text("met2", "VERTICAL", 0.2, 0.2, 0.5, 0.25)
    + "\n"
    + _layer_text("met3", "VERTICAL", 0.3, 0.3, 0.7, 0.35)
)
_MAP_FILE_TEXT = (
    "met1    NET,SPNET,PIN           68  20\n"
    "met2    NET,SPNET,PIN           69  20\n"
    "met3    NET,SPNET,PIN           70  20\n"
)
#: The routing layers as the header reader returns them (declaration order).
_STACK_LAYERS = {
    layer["name"]: layer
    for layer in parse_lef_header(_TECH_LEF_TEXT, sort_layers=False)["layers"]
}
#: The default layout's drawn shapes: GDS (layer, datatype) -> um boxes.
_STACKED = {
    MET1_NET: [(1.0, 2.0, 2.0, 4.0)],
    MET2_NET: [(0.0, 0.0, 1.0, 1.0), (9.0, 9.0, 10.0, 10.0)],
    MET3_NET: [(0.0, 9.0, 1.0, 10.0), (9.0, 0.0, 10.0, 1.0)],
}


def _box_um(x0: float, y0: float, x1: float, y1: float) -> kdb.Box:
    return kdb.Box(
        round(x0 / DBU_UM), round(y0 / DBU_UM), round(x1 / DBU_UM), round(y1 / DBU_UM)
    )


def _layout(drawn: dict = _STACKED, *, dbu_um: float = DBU_UM) -> kdb.Layout:
    layout = kdb.Layout()
    layout.dbu = dbu_um
    top = layout.create_cell("ANALOG_BLOCK")
    for gds_pair, boxes in drawn.items():
        for box in boxes:
            top.shapes(layout.layer(*gds_pair)).insert(kdb.DBox(*box).to_itype(dbu_um))
    return layout


def _with(*extra: tuple) -> dict:
    """The default layout plus further ``(gds_pair, (x0, y0, x1, y1))`` shapes."""
    drawn = {gds_pair: list(boxes) for gds_pair, boxes in _STACKED.items()}
    for gds_pair, box in extra:
        drawn.setdefault(gds_pair, []).append(box)
    return drawn


def _descriptor(pins=None) -> dict:
    return {
        "schema": "klt.socket/1",
        "name": "analog_block",
        "outline": {"x0": 0.0, "y0": 0.0, "x1": OUTLINE_UM, "y1": OUTLINE_UM},
        "pins": pins
        if pins is not None
        else [{"name": "A", "layer": list(MET1_NET), "x": 1.5, "y": 3.0}],
        "reserved_layers": [],
        "budgets": [],
    }


def _run(tmp_path: Path, monkeypatch, **kwargs) -> dict:
    """``run_lef_abstract`` over the fabricated install; the report also
    carries the written LEF as ``_lef_text``."""
    base._isolate_pdk(monkeypatch, tmp_path)
    install_root = tmp_path / "install"
    base._make_pdk_install(
        install_root,
        "sky130A",
        tech_lef_text=kwargs.pop("tech_lef_text", _TECH_LEF_TEXT),
        map_text=kwargs.pop("map_text", _MAP_FILE_TEXT),
    )
    monkeypatch.setenv("PDK_ROOT", str(install_root))
    (kwargs.pop("layout", None) or _layout()).write(str(tmp_path / "block.gds"))
    socket_path = tmp_path / "socket.json"
    socket_path.write_text(json.dumps(kwargs.pop("descriptor", None) or _descriptor()))
    report = run_lef_abstract(
        str(tmp_path / "block.gds"),
        str(socket_path),
        macro_name="analog_block",
        cell_library="sky130_fd_sc_hd",
        output_path=str(tmp_path / "out.lef"),
        **kwargs,
    )
    report["_lef_text"] = (tmp_path / "out.lef").read_text(encoding="utf-8")
    return report


def _same(left: kdb.Region, right: kdb.Region) -> bool:
    return (left.merged() ^ right.merged()).is_empty()


def _obs_regions(lef_text: str, dbu_um: float = DBU_UM) -> dict[str, kdb.Region]:
    """``{layer: Region}`` rebuilt from the LEF's ``OBS`` statements (dbu)."""
    regions: dict[str, kdb.Region] = {}
    layer = None
    in_obs = False
    for words in (line.split() for line in lef_text.splitlines()):
        if words == ["OBS"]:
            in_obs = True
        elif in_obs and words[0] == "LAYER":
            layer = words[1]
            regions[layer] = kdb.Region()
        elif in_obs and words[0] in ("RECT", "POLYGON"):
            coords = [round(float(v) / dbu_um) for v in words[1:-1]]
            if words[0] == "RECT":
                regions[layer].insert(kdb.Box(*coords))
            else:
                points = [
                    kdb.Point(coords[i], coords[i + 1])
                    for i in range(0, len(coords), 2)
                ]
                regions[layer].insert(kdb.Polygon(points))
        elif words == ["END"]:
            in_obs = False
    return regions


def _outline() -> kdb.Region:
    return kdb.Region(_box_um(0.0, 0.0, OUTLINE_UM, OUTLINE_UM))


def _opening(lef_text: str, layer: str) -> kdb.Region:
    """What ``layer``'s coarse bounding rectangle (the whole outline here)
    leaves open, read back from the written LEF."""
    return _obs_regions(lef_text)[layer].merged() ^ _outline()


def _pin(report: dict, name: str = "A") -> dict:
    return next(pin for pin in report["pins"] if pin["name"] == name)


def _pin_warnings(report: dict, name: str = "A") -> list[str]:
    return [w for w in report["warnings"] if w.startswith(f"pin '{name}':")]


def _entry(report: dict, layer: str) -> dict:
    return next(e for e in report["routing_resource"] if e["layer"] == layer)


# --------------------------------------------------------------------------- #
# coarse mode: the openings
# --------------------------------------------------------------------------- #


def test_coarse_opens_port_plus_width_and_spacing_over_a_lower_layer_pin(
    tmp_path, monkeypatch
):
    """The issue's macro: ``met2``'s bounding rectangle covers the ``met1``
    pin. In ``coarse`` mode the window is the PORT grown by ``met2``'s own
    WIDTH + SPACING (0.40 um) on every side."""
    report = _run(tmp_path, monkeypatch, obs_mode="coarse")
    assert report["self_check"]["status"] == "pass"
    opening = _opening(report["_lef_text"], "met2")
    assert opening.bbox() == _box_um(0.6, 1.6, 2.4, 4.4)
    assert opening.area() == 1800 * 2800  # one rectangle, (0.6, 1.6) - (2.4, 4.4)
    assert _entry(report, "met2")["obstructed_fraction"] == 0.9496
    assert _pin(report)["obs_covering_layers"] == []
    assert _pin_warnings(report) == []


def test_coarse_top_layer_slot_reaches_the_nearer_outline_edge(tmp_path, monkeypatch):
    """``met3`` is the topmost routing layer: a window enclosed there could
    not be entered. The slot keeps the window's width and runs, along the
    layer's VERTICAL preferred direction, to the nearer (bottom) edge."""
    report = _run(tmp_path, monkeypatch, obs_mode="coarse")
    opening = _opening(report["_lef_text"], "met3")
    assert opening.bbox() == _box_um(0.4, 0.0, 2.6, 4.6)
    assert opening.area() == 2200 * 4600  # window + slot, (0.4, 0) - (2.6, 4.6)
    assert _entry(report, "met3")["obstructed_fraction"] == 0.8988
    assert _pin(report)["obs_covering_layers"] == []
    assert _pin_warnings(report) == []


def test_drawn_higher_layer_metal_survives_the_opening(tmp_path, monkeypatch):
    """Real metal inside a window is never opened: a ``met2`` strip drawn
    over the pin is unioned back after the window is cut, and the window
    around it stays open."""
    report = _run(
        tmp_path,
        monkeypatch,
        obs_mode="coarse",
        layout=_layout(_with((MET2_NET, (1.5, 2.5, 4.0, 3.5)))),
    )
    met2 = _obs_regions(report["_lef_text"])["met2"]
    assert not (met2 & kdb.Region(_box_um(1.5, 2.5, 4.0, 3.5))).is_empty()
    assert (met2 & kdb.Region(_box_um(0.6, 3.6, 1.4, 4.4))).is_empty()


# --------------------------------------------------------------------------- #
# the report: obs_covering_layers and warnings
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("obs_mode", ["detailed", "coarse"])
def test_covered_pin_is_reported_with_a_warning_in_both_modes(
    tmp_path, monkeypatch, obs_mode
):
    report = _run(
        tmp_path,
        monkeypatch,
        obs_mode=obs_mode,
        layout=_layout(_with((MET2_NET, (1.5, 2.5, 4.0, 3.5)))),
    )
    assert _pin(report)["obs_covering_layers"] == ["met2"]
    assert _pin_warnings(report) == [
        "pin 'A': PORT on met1 is covered by OBS on higher layer(s): met2"
    ]


@pytest.mark.parametrize("obs_mode", ["detailed", "coarse"])
def test_uncovered_pin_carries_an_empty_list_and_no_warning(
    tmp_path, monkeypatch, obs_mode
):
    report = _run(tmp_path, monkeypatch, obs_mode=obs_mode)
    assert _pin(report)["obs_covering_layers"] == []
    assert _pin_warnings(report) == []


def test_detailed_mode_opens_nothing(tmp_path, monkeypatch):
    """``detailed`` only reports: the corner squares do not reach the pin,
    and the OBS stays exactly the drawn geometry."""
    regions = _obs_regions(_run(tmp_path, monkeypatch)["_lef_text"])
    assert sorted(regions) == ["met2", "met3"]
    assert _same(
        regions["met2"],
        kdb.Region(_box_um(0.0, 0.0, 1.0, 1.0))
        + kdb.Region(_box_um(9.0, 9.0, 10.0, 10.0)),
    )


@pytest.mark.parametrize(("bottom", "top"), [(0.5, 1.0), (0.0, DBU_UM)])
def test_slot_blocked_by_drawn_metal_names_the_pin(tmp_path, monkeypatch, bottom, top):
    """A ``met3`` strip across the slot: the PORT stays open on the top
    layer, but its opening no longer reaches the outline edge."""
    report = _run(
        tmp_path,
        monkeypatch,
        obs_mode="coarse",
        layout=_layout(_with((MET3_NET, (0.0, bottom, 5.0, top)))),
    )
    slot = kdb.Region(_box_um(0.4, 0.0, 2.6, 4.6))
    barrier = kdb.Region(_box_um(0.0, bottom, 5.0, top))
    assert _same(_opening(report["_lef_text"], "met3"), slot - barrier)
    assert _pin(report)["obs_covering_layers"] == []
    assert _pin_warnings(report) == [
        "pin 'A': PORT on met1 is open on top layer met3, but its opening does "
        "not reach the outline edge (enclosed or blocked by drawn metal)"
    ]


def test_top_layer_without_direction_leaves_the_window_enclosed(tmp_path, monkeypatch):
    """No ``DIRECTION`` on the top layer: the window is cut, but no slot can
    be chosen, so the window stays enclosed and the pin is named."""
    tech_lef_text = _TECH_LEF_TEXT.replace(
        "LAYER met3\n  TYPE ROUTING ;\n  DIRECTION VERTICAL ;\n",
        "LAYER met3\n  TYPE ROUTING ;\n",
    )
    report = _run(tmp_path, monkeypatch, obs_mode="coarse", tech_lef_text=tech_lef_text)
    assert _opening(report["_lef_text"], "met3").bbox() == _box_um(0.4, 1.4, 2.6, 4.6)
    assert _pin(report)["obs_covering_layers"] == []
    assert len(_pin_warnings(report)) == 1
    assert "top layer met3" in _pin_warnings(report)[0]


@pytest.mark.parametrize(
    ("missing", "replacement"),
    [
        ("SPACING 0.2 ;", ""),
        ("WIDTH 0.2 ;", ""),
        (
            "SPACING 0.2 ;",
            "SPACINGTABLE PARALLELRUNLENGTH 0.0\n    WIDTH 0.1 0.2 ;\n"
            "  SPACINGTABLE INFLUENCE\n    WIDTH 0.4 WITHIN 1.0 SPACING 0.5 ;",
        ),
        ("SPACING 0.2 ;", 'PROPERTY LEF58_SPACING "SPACING 0.49 ;" ;'),
    ],
)
def test_layer_missing_width_or_spacing_stays_closed_and_warns(
    tmp_path, monkeypatch, missing, replacement
):
    report = _run(
        tmp_path,
        monkeypatch,
        obs_mode="coarse",
        tech_lef_text=_TECH_LEF_TEXT.replace(missing, replacement),
    )
    assert _opening(report["_lef_text"], "met2").is_empty()
    assert _pin(report)["obs_covering_layers"] == ["met2"]
    assert any("coarse obs: layer 'met2'" in w for w in report["warnings"])


@pytest.mark.parametrize("obs_mode", ["detailed", "coarse"])
def test_sloped_metal_stays_obstructed_and_is_reported(tmp_path, monkeypatch, obs_mode):
    """A ``met2`` edge crosses pin A's bottom between points of a 10 nm grid."""
    edge = [(0.0, 1.0), (0.0, 2.0), (6.0, 2.01), (6.0, 1.0)]
    layout = _layout({MET1_NET: _STACKED[MET1_NET]}, dbu_um=0.01)
    drawn = kdb.DPolygon([kdb.DPoint(x, y) for x, y in edge]).to_itype(0.01)
    layout.top_cell().shapes(layout.layer(*MET2_NET)).insert(drawn)
    report = _run(tmp_path, monkeypatch, layout=layout, obs_mode=obs_mode)
    # Read back on the tech LEF's finer grid, as a router would.
    metal = kdb.Region(kdb.Polygon([_box_um(x, y, x, y).p1 for x, y in edge]))
    obs = _obs_regions(report["_lef_text"])["met2"]
    assert (metal - obs).is_empty()
    assert not (obs & kdb.Region(_box_um(1.0, 2.0, 2.0, 4.0))).is_empty()
    assert _pin(report)["obs_covering_layers"] == ["met2"]
    assert _pin_warnings(report)[0].endswith("higher layer(s): met2")


def test_off_grid_margin_rounds_outward_in_written_lef(tmp_path, monkeypatch):
    report = _run(
        tmp_path,
        monkeypatch,
        obs_mode="coarse",
        layout=_layout(dbu_um=0.1),
        tech_lef_text=_TECH_LEF_TEXT.replace("WIDTH 0.2 ;", "WIDTH 0.14 ;").replace(
            "SPACING 0.2 ;", "SPACING 0.10 ;"
        ),
    )
    # A minimum 0.24 um margin takes three 0.1 um database units on every side.
    expected = kdb.Region(_box_um(0.7, 1.7, 2.3, 4.3))
    assert _same(_opening(report["_lef_text"], "met2"), expected)
    assert _pin(report)["geometry_source"] == "drawn"


def test_external_port_has_no_enclosed_opening_warning(tmp_path, monkeypatch):
    report = _run(
        tmp_path,
        monkeypatch,
        obs_mode="coarse",
        layout=_layout(_with((MET1_NET, (12, 4, 13, 5)))),
        descriptor=_descriptor(
            [{"name": "A", "layer": list(MET1_NET), "x": 12.5, "y": 4.5}]
        ),
    )
    assert _pin(report)["geometry_source"] == "drawn"
    assert _pin(report)["obs_covering_layers"] == []
    assert _pin_warnings(report) == []


# --------------------------------------------------------------------------- #
# edge cases
# --------------------------------------------------------------------------- #


def test_pin_at_the_outline_edge_opens_to_that_edge(tmp_path, monkeypatch):
    """The grown window runs past the outline; clipping leaves an opening
    that reaches the edge, and the pin is open on every layer above."""
    report = _run(
        tmp_path,
        monkeypatch,
        obs_mode="coarse",
        layout=_layout({**_STACKED, MET1_NET: [(0.0, 2.0, 1.0, 4.0)]}),
        descriptor=_descriptor(
            [{"name": "A", "layer": list(MET1_NET), "x": 0.5, "y": 3.0}]
        ),
    )
    assert report["self_check"]["status"] == "pass"
    assert _opening(report["_lef_text"], "met2").bbox() == _box_um(0.0, 1.6, 1.4, 4.4)
    assert _opening(report["_lef_text"], "met2").area() == 1400 * 2800
    assert _pin_warnings(report) == []


def test_two_nearby_pins_share_one_opening(tmp_path, monkeypatch):
    descriptor = _descriptor(
        [
            {"name": "A", "layer": list(MET1_NET), "x": 1.5, "y": 3.0},
            {"name": "B", "layer": list(MET1_NET), "x": 3.0, "y": 3.0},
        ]
    )
    report = _run(
        tmp_path,
        monkeypatch,
        obs_mode="coarse",
        layout=_layout(_with((MET1_NET, (2.5, 2.0, 3.5, 4.0)))),
        descriptor=descriptor,
    )
    assert _opening(report["_lef_text"], "met2").bbox() == _box_um(0.6, 1.6, 3.9, 4.4)
    assert _opening(report["_lef_text"], "met3").bbox() == _box_um(0.4, 0.0, 4.1, 4.6)
    assert [_pin(report, name)["obs_covering_layers"] for name in ("A", "B")] == [
        [],
        [],
    ]


def test_above_follows_declaration_order_not_name_order(tmp_path, monkeypatch):
    """``alpha`` is declared above ``zeta`` but sorts before it. The pin on
    ``zeta`` is opened on ``alpha`` -- a name sort would make ``alpha`` the
    layer below the pin, with nothing to open."""
    tech_lef_text = (
        "VERSION 5.7 ;\nUNITS\n  DATABASE MICRONS 1000 ;\nEND UNITS\n"
        + _layer_text("zeta", "HORIZONTAL", 0.14, 0.14, 0.34, 0.17)
        + "\n"
        + _layer_text("alpha", "VERTICAL", 0.2, 0.2, 0.5, 0.25)
    )
    drawn = {ZETA_NET: [(1.0, 2.0, 2.0, 4.0)], ALPHA_NET: _STACKED[MET2_NET]}
    report = _run(
        tmp_path,
        monkeypatch,
        obs_mode="coarse",
        layout=_layout(drawn),
        descriptor=_descriptor(
            [{"name": "A", "layer": list(ZETA_NET), "x": 1.5, "y": 3.0}]
        ),
        tech_lef_text=tech_lef_text,
        map_text=(
            "zeta    NET,SPNET,PIN           67  20\n"
            "alpha   NET,SPNET,PIN           71  20\n"
        ),
    )
    assert _opening(report["_lef_text"], "alpha").bbox() == _box_um(0.6, 0.0, 2.4, 4.4)
    assert _pin(report)["obs_covering_layers"] == []


def test_pin_on_the_top_layer_has_nothing_above_it(tmp_path, monkeypatch):
    """A pin on ``met3`` itself: no layer is above it, so nothing opens for
    it and nothing covers it; layers without a pin below stay closed."""
    report = _run(
        tmp_path,
        monkeypatch,
        obs_mode="coarse",
        layout=_layout(_with((MET3_NET, (4.0, 4.0, 6.0, 6.0)))),
        descriptor=_descriptor(
            [{"name": "T", "layer": list(MET3_NET), "x": 5.0, "y": 5.0}]
        ),
    )
    assert _pin(report, "T")["obs_covering_layers"] == []
    assert _pin_warnings(report, "T") == []
    assert _opening(report["_lef_text"], "met2").is_empty()


def test_unresolved_pin_layer_reports_no_covering_layers(tmp_path, monkeypatch):
    report = _run(
        tmp_path,
        monkeypatch,
        descriptor=_descriptor([{"name": "X", "layer": [99, 99], "x": 5.0, "y": 5.0}]),
    )
    assert _pin(report, "X")["obs_covering_layers"] == []
    assert _pin_warnings(report, "X") == [
        "pin 'X': layer 99/99 does not resolve to a known routing LEF layer "
        "-- emitted with no PORT geometry"
    ]
