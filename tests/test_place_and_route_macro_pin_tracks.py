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

from klayout_tools.place_and_route_base import PlaceAndRouteError
from klayout_tools.place_and_route_macro_pin_tracks import (
    parse_pin_track_report,
    pin_track_warnings,
    refuse_off_track,
)
from klayout_tools.place_and_route_pin_tracks import (
    Figure,
    TrackLayer,
    off_track_pins,
    placed_figure,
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
    "KLT_PIN_TRACKS LAYER met3 HORIZONTAL 0",
    "KLT_PIN_TRACKS PATTERN met3 X 190 29 680",
    "KLT_PIN_TRACKS PATTERN met3 Y 190 29 680",
    "KLT_PIN_TRACKS LAYER met4 VERTICAL 0",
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


# Master-local integer figures as emitted by OpenDB for the LEF fixture.
_DB_FIGURES = {
    "A": "met3 190 1000 570 1380",
    "B": "met3 1100 1000 1480 1380",
    "C": "met4 1000 100 1380 480",
    "D": "met4 1000 930 1380 1310",
    "E": "met4 1000 930 1380 1310 met4 2000 930 2380 1310",
    "P": "met3 2900 1600 3800 1980 met3 2900 1980 3280 2600",
    "VDD": "met4 3900 100 4300 500",
}


def stdout(terms, *, grid=_GRID, extra=(), location=(1000, 1000), figures=_DB_FIGURES):
    """Probe output for ``(instance, master, type, {pin: checked})`` terms."""
    lines = []
    for name, master, kind, pins in terms:
        x, y = location
        block = int(kind in {"BLOCK", "BLOCK_SOFT", "BLOCK_BLACKBOX"})
        lines.append(
            f"KLT_PIN_TRACKS INSTANCE {name} {master} {kind} {block} {x} {y} R0 {x} {y}"
        )
        for pin, on in pins.items():
            if not on:
                continue
            if pin in figures:
                lines.append(f"KLT_PIN_TRACKS PIN {name} {pin} {figures[pin]}")
            else:
                lines.append(f"KLT_PIN_TRACKS UNREAD {name} {pin}")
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
    "orientation,origin,box",
    [
        ("R0", (1000, 1000), (1190, 2000, 1570, 2380)),
        ("R90", (4640, 1000), (3260, 1190, 3640, 1570)),
        ("R180", (5600, 4640), (5030, 3260, 5410, 3640)),
        ("R270", (1000, 5600), (2000, 5030, 2380, 5410)),
        ("MX", (1000, 4640), (1190, 3260, 1570, 3640)),
        ("MY", (5600, 1000), (5030, 2000, 5410, 2380)),
        ("MXR90", (1000, 1000), (2000, 1190, 2380, 1570)),
        ("MYR90", (4640, 5600), (3260, 5030, 3640, 5410)),
    ],
)
def test_each_orientation_places_the_figures_like_the_router(orientation, origin, box):
    placed = placed_figure("met3", (190, 1000, 570, 1380), orientation, origin)
    assert (placed.layer, placed.x0, placed.y0, placed.x1, placed.y1) == ("met3", *box)


# -- the report --------------------------------------------------------------- #


def test_the_report_counts_checked_pins_and_names_the_off_track_ones(tmp_path):
    record = macro(lef(tmp_path / "blk.lef"), x=1.075, y=1.045)
    block = parse_pin_track_report(
        stdout([checked(*_SIGNALS)], location=(1075, 1045)), [record]
    )
    assert (block["status"], block["reason"]) == ("measured", None)
    assert (block["off_track_pin_count"], block["off_track_macro_count"]) == (1, 1)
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
    block = parse_pin_track_report(
        stdout([checked("A", "VDD")], location=(1075, 1045)), [record]
    )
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


@pytest.mark.parametrize(
    "unread", ["UNREAD u0 A", "PIN u0 A met3 1 2 3", "PIN u0 A met3 bad 2 3 4"]
)
def test_an_unread_pin_preserves_proven_sibling_failures(unread):
    text = stdout(
        [checked("C")], location=(1075, 1045), extra=["KLT_PIN_TRACKS " + unread]
    )
    record = {"instance": "u0", "require_pins_on_track": True}
    block = parse_pin_track_report(text, [record])
    assert block["status"] == "unmeasured"
    assert (
        block["off_track_pin_count"] is None and block["off_track_macro_count"] is None
    )
    entry = block["macros"][0]
    assert entry["unmeasured_pins"] == ["A"]
    assert entry["checked_pin_count"] == 2
    assert entry["off_track_pins"] == ["C"]
    assert entry["off_track_pin_count"] is entry["on_track_origin_um"] is None
    assert (
        "nearest on-track origin is unknown"
        in pin_track_warnings([{"macro_pin_tracks": block}])[0]
    )
    with pytest.raises(PlaceAndRouteError, match=r"DRT-0418\): C\."):
        refuse_off_track(block, [record])


def test_an_unread_pin_alone_has_no_proven_failure():
    text = stdout([checked("A")], figures={})
    record = {"instance": "u0", "require_pins_on_track": True}
    block = parse_pin_track_report(text, [record])
    assert block["macros"][0]["unmeasured_pins"] == ["A"]
    assert block["macros"][0]["off_track_pins"] == []
    refuse_off_track(block, [record])


def test_successfully_read_empty_pin_has_no_crossing():
    block = parse_pin_track_report(
        stdout([checked("A")], figures={"A": ""}), [{"instance": "u0"}]
    )
    assert block["status"] == "measured"
    assert block["macros"][0]["off_track_pins"] == ["A"]
