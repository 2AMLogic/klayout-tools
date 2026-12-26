"""Macro pin figures against routing tracks (issue #10922), offline.

Geometry, the offset search, the report built from a floorplan stage's
stdout, the ``require_pins_on_track`` opt-in and the stubbed flow. No engine
runs here; ``test_place_and_route_macro_pin_tracks_openroad.py`` compares the
rule with the router's own ``DRT-0418`` on a real OpenROAD.

Distances are database units at 1000 per um. ``_GRID`` is what
``make_tracks`` derives from the tech LEF of the engine test: lines every
0.68 um from 0.19 um on ``met3`` (horizontal) and every 0.92 um from 0.20 um
on ``met4`` (vertical), on both axes.
"""

from __future__ import annotations

import pytest

from klayout_tools.place_and_route_macro_pin_tracks import (
    parse_pin_track_report,
    pin_track_warnings,
    refuse_off_track,
)
from klayout_tools.place_and_route_pin_tracks import (
    Figure,
    TrackLayer,
    macro_pin_figures,
    nearest_on_track_offset,
    off_track_pins,
)

_SIZE = (4.6, 3.64)
_MET3 = ((190, 29, 680),)
_MET4 = ((200, 22, 920),)
TRACKS = {
    "met3": TrackLayer("HORIZONTAL", _MET3, _MET3),
    "met4": TrackLayer("VERTICAL", _MET4, _MET4),
}
_GRID = [
    "KLT_PIN_TRACKS UNITS 1000 5",
    "KLT_PIN_TRACKS LAYER met3 HORIZONTAL",
    "KLT_PIN_TRACKS PATTERN met3 X 190 29 680",
    "KLT_PIN_TRACKS PATTERN met3 Y 190 29 680",
    "KLT_PIN_TRACKS LAYER met4 VERTICAL",
    "KLT_PIN_TRACKS PATTERN met4 X 200 22 920",
    "KLT_PIN_TRACKS PATTERN met4 Y 200 22 920",
]
#: ``blk``'s pins: at the origin (1, 1) um every one is on a track; at
#: (1.075, 1.045) um ``C`` and ``VDD`` sit between the ``met4`` lines.
_PINS = {
    "A": ("met3", ["RECT 0.19 1.0 0.57 1.38"]),
    "B": ("met3", ["RECT 1.10 1.0 1.48 1.38"]),
    "C": ("met4", ["RECT 1.0 0.10 1.38 0.48"]),
    "D": ("met4", ["RECT 1.0 0.93 1.38 1.31"]),
    "E": ("met4", ["RECT 1.0 0.93 1.38 1.31", "RECT 2.0 0.93 2.38 1.31"]),
    "P": (
        "met3",
        ["POLYGON 2.90 1.60 3.80 1.60 3.80 1.98 3.28 1.98 3.28 2.60 2.90 2.60"],
    ),
    "VDD": ("met4", ["RECT 3.90 0.10 4.30 0.50"]),
}
_SIGNALS = ["A", "B", "C", "D", "E", "P"]


def lef(path, pins=_PINS, *, size=_SIZE):
    """A ``blk`` BLOCK macro; ``pins`` maps a name to ``(layer, [shape, ...])``."""
    body = ""
    for name, (layer, shapes) in pins.items():
        geometry = "".join(f"      {shape} ;\n" for shape in shapes)
        body += (
            f"  PIN {name}\n    DIRECTION INPUT ;\n    PORT\n"
            f"      LAYER {layer} ;\n{geometry}    END\n  END {name}\n"
        )
    path.write_text(
        "VERSION 5.8 ;\nMACRO blk\n  CLASS BLOCK ;\n"
        f"  SIZE {size[0]} BY {size[1]} ;\n{body}END blk\nEND LIBRARY\n",
        encoding="utf-8",
    )
    return path


def macro(lef_path, *, x=1.0, y=1.0, orientation="R0", **extra):
    """A validated ``request.macros[]`` record, as the request layer builds it."""
    return {
        "instance": "u0",
        "lef": str(lef_path),
        "cell_name": "blk",
        "lef_master": "blk",
        "x_um": x,
        "y_um": y,
        "orientation": orientation,
        "width_um": _SIZE[0],
        "height_um": _SIZE[1],
        **extra,
    }


def stdout(terms, *, grid=_GRID, extra=()):
    """Probe output for ``(instance, master, type, {pin: checked})`` terms."""
    lines = []
    for name, master, kind, pins in terms:
        lines.append(f"KLT_PIN_TRACKS INSTANCE {name} {master} {kind}")
        lines += [
            f"KLT_PIN_TRACKS TERM {name} {pin} {int(on)}" for pin, on in pins.items()
        ]
    return "\n".join([*grid, *lines, *extra, "[INFO DRT-0198] Annotate wires."])


def checked(*pins):
    """The probe's term line for ``u0`` with ``pins`` on signal nets."""
    return ("u0", "blk", "BLOCK", {pin: pin in pins for pin in _PINS})


def figure(layer, x0, y0, x1, y1):
    return Figure(layer, x0, y0, x1, y1)


def only(*, x=(), y=(), direction="HORIZONTAL"):
    return {"met3": TrackLayer(direction, tuple(x), tuple(y))}


# -- the router's rule -------------------------------------------------------- #


@pytest.mark.parametrize(
    "y0,y1,on_track",
    [(500, 870, True), (500, 869, False), (190, 500, True), (191, 500, False)],
)
def test_a_track_counts_up_to_the_figure_edge_inclusive(y0, y1, on_track):
    """Between x = 0.2 and 0.67 um no ``met3`` line runs along y, so only the
    lines at y = 0.19 and 0.87 um can cross."""
    fig = figure("met3", 200, y0, 670, y1)
    tracks = only(y=_MET3)
    assert off_track_pins({"A": [fig]}, tracks) == ([] if on_track else ["A"])


def test_a_line_in_the_non_preferred_direction_counts_by_default():
    """The router's ``USENONPREFTRACKS`` is on, so a line along x crosses a
    pin of a horizontal layer. With it off only the preferred direction does."""
    wrong_way = {
        # the line at x = 0.19 um, on a horizontal layer
        "h": [figure("h", 100, 500, 300, 869)],
        # the line at y = 0.19 um, on a vertical layer
        "v": [figure("v", 200, 100, 670, 300)],
    }
    tracks = {
        "h": TrackLayer("HORIZONTAL", _MET3, _MET3),
        "v": TrackLayer("VERTICAL", _MET3, _MET3),
    }
    assert off_track_pins(wrong_way, tracks) == []
    assert off_track_pins(wrong_way, tracks, non_preferred=False) == ["h", "v"]
    right_way = {"h": [figure("h", 700, 100, 1000, 300)]}  # along y, preferred
    assert off_track_pins(right_way, tracks, non_preferred=False) == []


def test_a_pin_is_on_a_track_when_any_of_its_figures_is():
    off = figure("met4", 2075, 1145, 2455, 1525)
    on = figure("met4", 2000, 1100, 2380, 1480)
    assert off_track_pins({"A": [off, on], "B": [off], "C": []}, TRACKS) == ["B", "C"]


def test_every_pattern_of_a_layer_offers_its_lines():
    """Between the first pattern's lines at 0.19 and 0.87 um lies the second
    pattern's line at 0.53 um."""
    tracks = only(x=(*_MET3, (530, 20, 1360)), y=_MET3)
    assert off_track_pins({"A": [figure("met3", 500, 500, 560, 869)]}, tracks) == []


def test_a_line_beyond_its_pattern_s_count_does_not_exist():
    tracks = only(x=((0, 2, 1000),), direction="VERTICAL")
    assert off_track_pins({"near": [figure("met3", 1000, 0, 1200, 500)]}, tracks) == []
    assert off_track_pins({"far": [figure("met3", 1900, 0, 2100, 500)]}, tracks) == [
        "far"
    ]


def test_a_layer_without_tracks_leaves_its_pins_off_track():
    assert off_track_pins({"A": [figure("met8", 0, 0, 100, 100)]}, TRACKS) == ["A"]


@pytest.mark.parametrize(
    "orientation,box",
    [
        ("R0", (1190, 2000, 1570, 2380)),
        ("R90", (3260, 1190, 3640, 1570)),
        ("R180", (5030, 3260, 5410, 3640)),
        ("R270", (2000, 5030, 2380, 5410)),
        ("MX", (1190, 3260, 1570, 3640)),
        ("MY", (5030, 2000, 5410, 2380)),
        ("MXR90", (2000, 1190, 2380, 1570)),
        ("MYR90", (3260, 5030, 3640, 5410)),
    ],
)
def test_each_orientation_places_the_figures_like_the_router(
    tmp_path, orientation, box
):
    record = macro(lef(tmp_path / "blk.lef"), orientation=orientation)
    (placed,) = macro_pin_figures(record, 1000)["A"]
    assert (placed.layer, placed.x0, placed.y0, placed.x1, placed.y1) == ("met3", *box)


def test_a_polygon_counts_where_any_of_its_runs_does(tmp_path):
    """``P`` is an L: a 0.9 by 0.38 um foot with a 0.38 by 0.62 um leg on its
    west end."""
    record = macro(lef(tmp_path / "blk.lef"))
    runs = macro_pin_figures(record, 1000)["P"]
    assert [(run.x0, run.y0, run.x1, run.y1) for run in runs] == [
        (3900, 2600, 4800, 2980),
        (3900, 2980, 4280, 3600),
    ]
    pins = {"P": runs}
    assert off_track_pins(pins, only(y=[(2980, 1, 1)])) == []  # the edge they share
    assert off_track_pins(pins, only(x=[(4700, 1, 1)])) == []  # the foot alone
    assert off_track_pins(pins, only(y=[(3300, 1, 1)])) == []  # the leg alone
    assert off_track_pins(pins, only(y=[(3700, 1, 1)])) == ["P"]  # past the leg
    assert off_track_pins(pins, only(x=[(4900, 1, 1)])) == ["P"]  # past the foot


def test_a_port_this_reader_cannot_carve_out_is_not_evidence(tmp_path):
    path = tmp_path / "blk.lef"
    path.write_text(
        "MACRO blk\n  SIZE 4.6 BY 3.64 ;\n  PIN A\n    PORT LAYER met3 ;"
        " RECT 0.19 1.0 0.57 1.38 ; END\n  END A\nEND blk\n",
        encoding="utf-8",
    )
    assert macro_pin_figures(macro(path), 1000) is None
    assert macro_pin_figures(macro(tmp_path / "absent.lef"), 1000) is None


_BETWEEN = "RECT 0.70 0.70 1.08 1.08"


@pytest.mark.parametrize(
    "shapes",
    [
        ["WIDTH 0.3", "PATH 2.0 1.0 2.0 3.0"],
        # The second copy, at x = 1.10 to 1.48, is crossed.
        ["RECT ITERATE 0.70 0.70 1.08 1.08 DO 2 BY 1 STEP 0.40 0"],
        [
            "POLYGON ITERATE 0.70 0.70 1.08 0.70 1.08 1.08 0.70 1.08"
            " DO 2 BY 1 STEP 0.40 0"
        ],
        [_BETWEEN, "VIA 2.25 1.0 via3"],
        [_BETWEEN, "VIA ITERATE 2.25 1.0 via3 DO 2 BY 1 STEP 0.40 0"],
        ["POLYGON 0.70 0.70 1.40 0.70 1.40 1.40"],
        ["RECT 0.70 0.70 1.08"],
        [],
    ],
    ids=[
        "path",
        "rect-iterate",
        "polygon-iterate",
        "via",
        "via-iterate",
        "45-degree",
        "short-rect",
        "no-geometry",
    ],
)
def test_a_pin_with_geometry_this_check_does_not_model_is_unmeasured(tmp_path, shapes):
    path = lef(tmp_path / "blk.lef", {"A": ("met3", shapes)})
    record = macro(path, require_pins_on_track=True)
    block = parse_pin_track_report(
        stdout([("u0", "blk", "BLOCK", {"A": True})]), [record]
    )
    entry = block["macros"][0]
    assert (entry["status"], entry["off_track_pins"]) == ("unmeasured", None)
    assert (
        entry["reason"] == "the LEF geometry of pin(s) A of master 'blk' cannot be read"
    )
    refuse_off_track(block, [record])  # not evidence, so nothing is refused


def test_an_unmodelled_shape_on_a_pin_the_router_skips_voids_nothing(tmp_path):
    supply = ("met4", ["RECT 3.90 0.10 4.30 0.50", "VIA 4.10 0.30 via3"])
    record = macro(lef(tmp_path / "blk.lef", _PINS | {"VDD": supply}))
    block = parse_pin_track_report(stdout([checked(*_SIGNALS)]), [record])
    assert (block["status"], block["off_track_pin_count"]) == ("measured", 0)


def test_a_mask_and_parenthesized_points_are_read(tmp_path):
    shape = "RECT MASK 1 ( 0.19 1.0 ) ( 0.57 1.38 )"
    path = lef(tmp_path / "blk.lef", {"A": ("met3", [shape])})
    (placed,) = macro_pin_figures(macro(path), 1000)["A"]
    assert (placed.x0, placed.y0, placed.x1, placed.y1) == (1190, 2000, 1570, 2380)


# -- the nearest origin with every pin on a track ---------------------------- #


def test_the_nearest_offset_clears_the_off_track_pin_on_the_grid():
    off = {"C": [figure("met4", 2075, 1145, 2455, 1525)]}
    assert nearest_on_track_offset(off, TRACKS, radius=5000, grid=5) == (0, -25)
    on = {"A": [figure("met3", 1190, 2000, 1570, 2380)]}
    assert nearest_on_track_offset(on, TRACKS, radius=5000, grid=5) == (0, 0)


def test_pins_on_different_layers_take_an_offset_on_both_axes():
    pins = {
        "by_x": [figure("vx", 2075, 1000, 2455, 2000)],
        "by_y": [figure("hy", 2000, 1145, 3000, 1525)],
    }
    tracks = {
        "vx": TrackLayer("VERTICAL", x=_MET4),
        "hy": TrackLayer("VERTICAL", y=_MET4),
    }
    assert nearest_on_track_offset(pins, tracks, radius=5000, grid=5) == (-35, -25)


@pytest.mark.parametrize(
    "tracks, expected",
    [
        (only(y=[(3, 1, 10)]), None),
        (only(y=[(-2, 1, 10)]), None),
        (only(y=[(3, 2, 7)]), (0, 10)),
        (only(x=[(-10, 2, 21)]), (-10, 0)),
    ],
)
def test_nearest_offset_with_narrow_pin_and_coarse_grid(tracks, expected):
    pins = {"A": [figure("met3", 0, 0, 1, 1)]}
    assert nearest_on_track_offset(pins, tracks, radius=10, grid=5) == expected


def test_no_offset_in_the_window_is_none():
    far = {"A": [figure("met4", 50000, 50000, 50380, 50380)]}
    assert nearest_on_track_offset(far, TRACKS, radius=5000, grid=5) is None


@pytest.mark.parametrize(
    "grid,offset", [(5, (0, -25)), (25, (0, -25)), (40, (0, -40)), (100, (0, -100))]
)
def test_the_offset_is_a_multiple_of_the_manufacturing_grid(grid, offset):
    """A coarser grid moves the offset to the grid's nearest step; an equal
    step on x loses the tie because the smaller |dx| is taken first."""
    off = {"C": [figure("met4", 2075, 1145, 2455, 1525)]}
    found = nearest_on_track_offset(off, TRACKS, radius=5000, grid=grid)
    assert found == offset
    assert all(value % grid == 0 for value in found)


# -- the report --------------------------------------------------------------- #


def test_the_report_counts_checked_pins_and_names_the_off_track_ones(tmp_path):
    record = macro(lef(tmp_path / "blk.lef"), x=1.075, y=1.045)
    block = parse_pin_track_report(stdout([checked(*_SIGNALS)]), [record])
    assert (block["status"], block["reason"]) == ("measured", None)
    assert (block["off_track_pin_count"], block["off_track_macro_count"]) == (1, 1)
    assert block["offset_search_radius_um"] == 5.0
    assert block["macros"] == [
        {
            "instance": "u0",
            "cell": "blk",
            "status": "measured",
            "reason": None,
            "checked_pin_count": 6,
            "off_track_pin_count": 1,
            "off_track_pins": ["C"],
            "on_track_offset_um": [0.0, -0.025],
            "on_track_origin_um": [1.075, 1.02],
        }
    ]


def test_unchecked_terminals_are_left_out_of_the_population(tmp_path):
    record = macro(lef(tmp_path / "blk.lef"), x=1.075, y=1.045)
    block = parse_pin_track_report(stdout([checked("A", "VDD")]), [record])
    entry = block["macros"][0]
    assert (entry["checked_pin_count"], entry["off_track_pins"]) == (2, ["VDD"])
    assert (block["off_track_pin_count"], block["off_track_macro_count"]) == (1, 1)


def test_a_master_the_router_does_not_check_is_reported_not_clean(tmp_path):
    record = macro(lef(tmp_path / "blk.lef"))
    block = parse_pin_track_report(stdout([("u0", "blk", "CORE", {})]), [record])
    entry = block["macros"][0]
    assert block["status"] == "measured"
    assert (entry["status"], entry["off_track_pin_count"], entry["off_track_pins"]) == (
        "not_checked",
        None,
        None,
    )
    assert "master type CORE is not BLOCK" in entry["reason"]
    assert pin_track_warnings([{"macro_pin_tracks": block}]) == []


@pytest.mark.parametrize(
    "text,reason",
    [
        (
            stdout([checked(*_SIGNALS)], extra=["KLT_PIN_TRACKS FAILED bad thing"]),
            "bad thing",
        ),
        (
            stdout([checked(*_SIGNALS)], extra=["KLT_PIN_TRACKS MISSING u0"]),
            "not in the design",
        ),
        ("[INFO DRT-0198] Annotate wires.", "no track patterns"),
        (stdout([checked(*_SIGNALS)], grid=[]), "no track patterns"),
        (stdout([]), "nothing for the instance"),
        (
            stdout(
                [checked(*_SIGNALS)], extra=["KLT_PIN_TRACKS PATTERN met3 X 190 29 0"]
            ),
            "track pattern that cannot be read",
        ),
    ],
)
def test_a_check_that_cannot_run_is_unmeasured_never_zero_off_track(
    tmp_path, text, reason
):
    record = macro(lef(tmp_path / "blk.lef"))
    block = parse_pin_track_report(text, [record])
    assert block["status"] == "unmeasured"
    assert reason in block["reason"]
    assert (block["off_track_pin_count"], block["off_track_macro_count"]) == (
        None,
        None,
    )
    entry = block["macros"][0]
    assert (entry["status"], entry["off_track_pin_count"], entry["off_track_pins"]) == (
        "unmeasured",
        None,
        None,
    )
    assert pin_track_warnings([{"macro_pin_tracks": block}]) == [
        "macro pins off routing tracks (issue #10922): the check could not run: "
        f"{block['reason']}. stages[0].macro_pin_tracks still lists each macro"
    ]


def test_an_unreadable_lef_is_unmeasured_and_voids_the_totals(tmp_path):
    good = macro(lef(tmp_path / "blk.lef")) | {"instance": "u0"}
    bad = macro(tmp_path / "gone.lef") | {"instance": "u1"}
    block = parse_pin_track_report(
        stdout([checked(*_SIGNALS), ("u1", "blk", "BLOCK", {"A": True})]), [good, bad]
    )
    assert block["status"] == "unmeasured"
    assert block["reason"] == "u1: the LEF pins of master 'blk' cannot be read"
    assert [entry["status"] for entry in block["macros"]] == ["measured", "unmeasured"]
    assert block["off_track_pin_count"] is None
