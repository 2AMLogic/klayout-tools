"""Macro pin edges against the gap they face (issue #10486), offline.

Geometry and parsing only: no engine runs here. The engine lines in
``_ENGINE_LINES`` were captured from the stacked SRAM fixture on OpenROAD
26Q3-1510-g6cb3f2b704 with sky130A, and the orientation table was checked
against OpenDB's placed pin boxes on the same build. The stubbed flow is in
``test_place_and_route_macro_gaps_flow.py`` and the live runs in
``test_place_and_route_macro_gaps_live.py``.
"""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from klayout_tools.place_and_route_layers import RouteLayerSettings
from klayout_tools.place_and_route_macro_gaps import (
    gap_probe_lines,
    macro_gap_fields,
    macro_gap_warnings,
    macro_pin_gaps,
    macro_pin_sides,
    parse_gap_report,
)

_FIXTURE = (
    Path(__file__).parent / "fixtures/place_and_route/blocked_gcell_sram_stack.lef"
)
_SRAM_SIZE = (699.89, 677.565)
_LIBRARY = "sky130_fd_sc_hd"


def _macro(instance, x, y, orientation="R0", *, lef=_FIXTURE, size=_SRAM_SIZE):
    """A validated ``request.macros[]`` record, as the request layer builds it."""
    master = "blocked_gcell_sram" if lef == _FIXTURE else "blk"
    return {
        "instance": instance,
        "lef": str(lef),
        "cell_name": master,
        "lef_master": master,
        "x_um": float(x),
        "y_um": float(y),
        "orientation": orientation,
        "width_um": size[0],
        "height_um": size[1],
    }


def _stack():
    """The fixture's placement: bank 0 at (11, 12), bank 1 at (11, 705)."""
    return [_macro("u0", 11, 12), _macro("u1", 11, 705)]


def _lef(path, pins, size=(20.0, 10.0)):
    """A ``blk`` macro whose ``pins`` map a name to ``(USE, [rect, ...])``."""
    body = ""
    for name, (use, rects) in pins.items():
        shapes = "".join(
            f"        RECT {' '.join(str(value) for value in rect)} ;\n"
            for rect in rects
        )
        body += (
            f"  PIN {name}\n    DIRECTION INOUT ;\n    USE {use} ;\n    PORT\n"
            f"      LAYER met2 ;\n{shapes}    END\n  END {name}\n"
        )
    path.write_text(
        "VERSION 5.7 ;\nMACRO blk\n  CLASS BLOCK ;\n"
        f"  SIZE {size[0]} BY {size[1]} ;\n{body}END blk\nEND LIBRARY\n",
        encoding="utf-8",
    )
    return path


def _edge(instance, side, pins, wired=None):
    return {
        "instance": instance,
        "side": side,
        "pin_count": pins,
        "connected_pin_count": wired,
    }


def _record(kind, direction, edges, gap_um):
    """A gap record before the engine measured it."""
    return {
        "kind": kind,
        "direction": direction,
        "edges": edges,
        "pin_count": sum(edge["pin_count"] for edge in edges),
        "connected_pin_count": None,
        "gap_um": gap_um,
        "gcell_count": None,
        "tracks": None,
        "tracks_by_layer": None,
        "pins_exceed_tracks": None,
    }


#: What the engine printed for the stacked fixture with all 32 nets per bus.
_ENGINE_LINES = """\
KLT_MACRO_GAP_WIRED 0 0 32
KLT_MACRO_GAP_WIRED 0 1 32
KLT_MACRO_GAP_WIRED 1 0 32
KLT_MACRO_GAP_WIRED 2 0 32
KLT_MACRO_GAP 0 689.565 705.0 2 62 met1=41 met3=20 met5=1
KLT_MACRO_GAP 1 0.0 12.0 1 32 met1=20 met3=10 met5=2
KLT_MACRO_GAP 2 1382.565 1410.0 3 106 met1=68 met3=33 met5=5
"""

_CHANNEL_WARNING = (
    "macro pin gap (issue #10486): u0.north (32 of 32 pins wired) and u1.south "
    "(32 of 32 pins wired) face each other across 15.435 um: 2 whole GCell rows "
    "offer 62 horizontal routing tracks (met1 41, met3 20, met5 1) for 64 wired "
    "pins. Nets that find no track there are routed through macro interiors and "
    "fail global routing with route_blocked_gcell_overflow; widen the gap or "
    "move pins to an edge with more room (stages[0].macro_pin_gaps)"
)


def _printed(line):
    """What Tcl prints for one of the probe's ``puts <literal>`` lines."""
    assert line.startswith("puts ")
    return re.sub(r"\\(.)", r"\1", line[len("puts ") :])


def _stdout(macros, engine_lines):
    """A floorplan stage's stdout: the probe's own gap records, then
    ``engine_lines``."""
    first = gap_probe_lines(macros, None, _LIBRARY, None)[0]
    return _printed(first) + "\n" + engine_lines


# -- which footprint edge a pin sits on ------------------------------------- #


def test_fixture_pins_sit_on_the_south_and_north_edges():
    sides = macro_pin_sides(_macro("u0", 11, 12))

    assert len(sides) == 64
    assert {tuple(sides[f"din0[{i}]"]) for i in range(32)} == {("south",)}
    assert {tuple(sides[f"dout1[{i}]"]) for i in range(32)} == {("north",)}
    assert sides["dout1[0]"]["north"] == pytest.approx((162.19, 162.57))


@pytest.mark.parametrize(
    ("orientation", "din0_side", "din0_span"),
    [
        ("R0", "south", (127.54, 127.92)),
        ("R90", "east", (128.54, 128.92)),
        ("R180", "north", (593.97, 594.35)),
        ("R270", "west", (594.97, 595.35)),
        ("MX", "north", (127.54, 127.92)),
        ("MY", "south", (593.97, 594.35)),
        ("MXR90", "west", (128.54, 128.92)),
        ("MYR90", "east", (594.97, 595.35)),
    ],
)
def test_orientation_moves_the_pin_edges_as_the_engine_places_them(
    orientation, din0_side, din0_span
):
    opposite = {"north": "south", "south": "north", "east": "west", "west": "east"}

    sides = macro_pin_sides(_macro("u0", 11, 12, orientation))

    assert list(sides["din0[0]"]) == [din0_side]
    assert sides["din0[0]"][din0_side] == pytest.approx(din0_span)
    assert list(sides["dout1[0]"]) == [opposite[din0_side]]


def test_only_signal_pins_on_the_boundary_are_counted(tmp_path):
    lef = _lef(
        tmp_path / "blk.lef",
        {
            "VDD": ("POWER", [(0, 4, 0.5, 5)]),
            "w0": ("SIGNAL", [(0, 1, 0.5, 2)]),
            "inner": ("SIGNAL", [(5, 4, 6, 5)]),
            "corner": ("SIGNAL", [(19.5, 9.5, 20, 10)]),
            "wide": ("SIGNAL", [(2, 9.5, 3, 10), (8, 9.5, 9, 10), (4, 4, 5, 5)]),
        },
    )

    sides = macro_pin_sides(_macro("a", 100, 50, lef=lef, size=(20.0, 10.0)))

    assert sides == {
        "w0": {"west": (51.0, 52.0)},
        "inner": {},
        "corner": {"north": (119.5, 120.0), "east": (59.5, 60.0)},
        # Two shapes on the edge span it; the interior shape adds nothing.
        "wide": {"north": (102.0, 109.0)},
    }


def test_a_macro_without_a_size_or_a_readable_lef_has_no_pins(tmp_path):
    unsized = _macro("u0", 11, 12, size=(None, None))
    missing = _macro("u0", 11, 12, lef=tmp_path / "gone.lef", size=(20.0, 10.0))

    assert macro_pin_sides(unsized) == {}
    assert macro_pin_sides(missing) == {}
    assert macro_pin_gaps([unsized, missing]) == []


# -- the gaps the pins open into -------------------------------------------- #


def test_stacked_macros_share_one_gap_and_sum_both_facing_edges():
    gaps = macro_pin_gaps(_stack())

    channel = [_edge("u0", "north", 32), _edge("u1", "south", 32)]
    assert [gap.record for gap in gaps] == [
        _record("macro", "horizontal", channel, 15.435),
        _record("die", "horizontal", [_edge("u0", "south", 32)], None),
        _record("die", "horizontal", [_edge("u1", "north", 32)], None),
    ]
    assert gaps[0].record["pin_count"] == 64
    # Across: bank 0's north edge to bank 1's south edge. Along: every pin
    # of both edges, din0[0] at x = 127.54 to dout1[31] at x = 549.45.
    assert gaps[0].extent == pytest.approx((True, 689.565, 705.0, 127.54, 549.45))
    assert gaps[1].extent[:3] == (True, "die", 12.0)
    assert gaps[2].extent[:3] == (True, pytest.approx(1382.565), "die")
    assert gaps[0].pins == (
        tuple(f"dout1[{i}]" for i in range(32)),
        tuple(f"din0[{i}]" for i in range(32)),
    )


def test_each_pin_faces_the_macro_in_front_of_it_else_the_die(tmp_path):
    """`b` covers only the west half of `a`'s north edge: the pin under it
    faces `b`, the other faces the die boundary past `b`'s end."""
    lef = _lef(
        tmp_path / "blk.lef",
        {
            "left": ("SIGNAL", [(2, 9.5, 3, 10)]),
            "right": ("SIGNAL", [(15, 9.5, 16, 10)]),
        },
    )
    size = (20.0, 10.0)
    below = _macro("a", 0, 0, lef=lef, size=size)
    above = _macro("b", -15, 14, lef=lef, size=size)

    gaps = macro_pin_gaps([below, above])

    assert [(gap.record["kind"], gap.record["edges"]) for gap in gaps] == [
        ("die", [_edge("a", "north", 1)]),
        ("macro", [_edge("a", "north", 1), _edge("b", "south", 0)]),
        ("die", [_edge("b", "north", 2)]),
    ]
    assert gaps[0].pins == (("right",),)
    assert gaps[1].record["gap_um"] == 4.0
    assert gaps[1].pins == (("left",), ())


def test_side_by_side_macros_face_across_a_vertical_gap(tmp_path):
    lef = _lef(
        tmp_path / "blk.lef",
        {"e": ("SIGNAL", [(19.5, 4, 20, 5)]), "w": ("SIGNAL", [(0, 4, 0.5, 5)])},
    )
    size = (20.0, 10.0)
    left = _macro("l", 0, 0, lef=lef, size=size)
    # The second macro abuts the first: no wire is needed between them.
    abutting = _macro("r", 20, 0, lef=lef, size=size)
    apart = _macro("r", 23.5, 0, lef=lef, size=size)

    shared = macro_pin_gaps([left, apart])[0]

    assert shared.record == _record(
        "macro", "vertical", [_edge("l", "east", 1), _edge("r", "west", 1)], 3.5
    )
    assert shared.extent == (False, 20.0, 23.5, 4.0, 5.0)
    assert macro_pin_gaps([left, abutting])[0].record["gap_um"] == 0.0


# -- the probe appended to the floorplan script ----------------------------- #


def test_no_probe_without_a_pin_on_an_edge(tmp_path):
    lef = _lef(tmp_path / "blk.lef", {"inner": ("SIGNAL", [(5, 4, 6, 5)])})
    interior_only = [_macro("a", 0, 0, lef=lef, size=(20.0, 10.0))]

    assert gap_probe_lines([], None, _LIBRARY, None) == []
    assert gap_probe_lines(interior_only, None, _LIBRARY, None) == []


def test_probe_counts_wired_pins_before_it_empties_the_design():
    lines = gap_probe_lines(_stack(), None, _LIBRARY, None)

    assert lines[0].startswith("puts KLT_MACRO_PIN_GAPS\\ ")
    assert (
        "proc klt_macro_gap_tracks {index horizontal low high span_low span_high} {"
        in lines
    )
    guarded = lines[lines.index("if {[catch {") + 1 :]
    assert guarded[0] == "set_routing_layers -signal met1-met5"
    calls = [line for line in guarded if line.startswith("klt_macro_gap_")]
    assert [call.split(" [list ")[0] for call in calls] == [
        "klt_macro_gap_wired 0 0 u0",
        "klt_macro_gap_wired 0 1 u1",
        "klt_macro_gap_wired 1 0 u0",
        "klt_macro_gap_wired 2 0 u1",
        "klt_macro_gap_grid",
        "klt_macro_gap_tracks 0 1 689.565 705.0 127.54 549.45",
        "klt_macro_gap_tracks 1 1 die 12.0 127.54 308.96",
        "klt_macro_gap_tracks 2 1 1382.565 die 162.19 549.45",
    ]
    assert calls[0].endswith("dout1\\[30\\] dout1\\[31\\]]")
    assert guarded[-3:] == [
        "} klt_macro_gap_error]} {",
        '  puts "KLT_MACRO_GAPS_FAILED $klt_macro_gap_error"',
        "}",
    ]


def test_probe_measures_under_the_route_stage_layer_controls():
    """The track count has to be the one global routing will see: the
    request's own signal range and capacity adjustments apply to the probe."""
    settings = RouteLayerSettings(clock="met3-met5", adjustments=(("met1", 0.5),))

    lines = gap_probe_lines(_stack(), settings, _LIBRARY, {"route_layers": "met1-met4"})

    start = lines.index("if {[catch {")
    assert lines[start + 1 : start + 3] == [
        "set_routing_layers -signal met1-met4 -clock met3-met5",
        "set_global_routing_layer_adjustment met1 0.5",
    ]


def test_unverified_library_reports_the_edges_without_measuring():
    lines = gap_probe_lines(_stack(), None, "some_other_lib", None)

    assert len(lines) == 2
    block = parse_gap_report("\n".join(_printed(line) for line in lines))
    assert block["status"] == "unmeasured"
    assert block["reason"] == (
        "no verified signal routing range for cell_library 'some_other_lib'"
    )
    assert [gap["pin_count"] for gap in block["gaps"]] == [64, 32, 32]


# -- reading the probe back ------------------------------------------------- #


def test_measured_report_flags_the_gap_with_more_wired_pins_than_tracks():
    block = parse_gap_report(_stdout(_stack(), _ENGINE_LINES))

    assert block["status"] == "measured"
    assert block["reason"] is None
    assert block["undersized_count"] == 1
    channel, south, north = block["gaps"]
    assert channel == {
        "kind": "macro",
        "direction": "horizontal",
        "edges": [_edge("u0", "north", 32, 32), _edge("u1", "south", 32, 32)],
        "pin_count": 64,
        "connected_pin_count": 64,
        "gap_um": 15.435,
        "gcell_count": 2,
        "tracks": 62,
        "tracks_by_layer": {"met1": 41, "met3": 20, "met5": 1},
        "pins_exceed_tracks": True,
    }
    # The die boundary is the engine's to report: 12 um below, 27.435 above.
    assert (south["gap_um"], south["gcell_count"], south["tracks"]) == (12.0, 1, 32)
    assert (north["gap_um"], north["gcell_count"], north["tracks"]) == (27.435, 3, 106)
    # 32 wired pins against 32 tracks fit.
    assert south["pins_exceed_tracks"] is False
    assert north["pins_exceed_tracks"] is False


def test_unwired_pins_do_not_count_against_the_tracks():
    """24 nets per bus route clean on the fixture (issue #10149): the 64 LEF
    pins outnumber the 62 tracks, the 48 wired ones do not."""
    wired = _ENGINE_LINES.replace("0 32\n", "0 24\n").replace("1 32\n", "1 24\n")

    block = parse_gap_report(_stdout(_stack(), wired))

    channel = block["gaps"][0]
    assert (channel["pin_count"], channel["connected_pin_count"]) == (64, 48)
    assert channel["edges"][0] == _edge("u0", "north", 32, 24)
    assert channel["pins_exceed_tracks"] is False
    assert block["undersized_count"] == 0
    assert macro_gap_warnings([{"macro_pin_gaps": block}]) == []


def test_abutting_edges_never_warn():
    """Issue #10154: abutted pins connect without a wire between them."""
    stdout = _stdout(_stack(), _ENGINE_LINES).replace('"gap_um":15.435', '"gap_um":0.0')
    stdout = stdout.replace(
        "KLT_MACRO_GAP 0 689.565 705.0 2 62", "KLT_MACRO_GAP 0 0 0 0 0"
    )

    channel = parse_gap_report(stdout)["gaps"][0]

    assert (channel["connected_pin_count"], channel["tracks"]) == (64, 0)
    assert channel["pins_exceed_tracks"] is False


@pytest.mark.parametrize(
    ("engine_lines", "reason"),
    [
        ("KLT_MACRO_GAPS_FAILED GRT-0010 boom\n", "GRT-0010 boom"),
        ("KLT_MACRO_GAPS_FAILED\n", "the engine reported no cause"),
        ("", "the engine printed no measurement for a gap"),
        # A truncated or garbled line is no measurement.
        (
            "KLT_MACRO_GAP_WIRED 0 0 many\nKLT_MACRO_GAP zero 1 2\n",
            "the engine printed no measurement for a gap",
        ),
    ],
)
def test_a_probe_that_did_not_finish_leaves_the_edges_unmeasured(engine_lines, reason):
    block = parse_gap_report(_stdout(_stack(), engine_lines))

    assert block["status"] == "unmeasured"
    assert block["reason"] == reason
    assert block["undersized_count"] == 0
    assert [gap["edges"][0]["pin_count"] for gap in block["gaps"]] == [32, 32, 32]
    assert {gap["tracks"] for gap in block["gaps"]} == {None}
    assert macro_gap_warnings([{"macro_pin_gaps": block}]) == [
        "macro pin gap (issue #10486): the routing tracks in the gaps the macro "
        f"pins face were not measured: {reason}. stages[0].macro_pin_gaps still "
        "lists each edge's pin count"
    ]


def test_a_partly_measured_report_keeps_what_the_engine_did_print():
    lines = "".join(
        line
        for line in _ENGINE_LINES.splitlines(keepends=True)
        if not line.startswith("KLT_MACRO_GAP 2 ")
    )

    block = parse_gap_report(_stdout(_stack(), lines))

    assert block["status"] == "unmeasured"
    assert [gap["tracks"] for gap in block["gaps"]] == [62, 32, None]
    assert block["undersized_count"] == 1
    assert len(macro_gap_warnings([{"macro_pin_gaps": block}])) == 2


@pytest.mark.parametrize("stdout", ["", "[INFO] no probe\n", "KLT_MACRO_PIN_GAPS {\n"])
def test_stdout_without_a_probe_has_no_report(stdout):
    assert parse_gap_report(stdout) is None


# -- warnings and the stage field ------------------------------------------- #


def test_floorplan_stage_carries_the_report_and_announces_the_warning(capsys):
    completed = SimpleNamespace(stdout=_stdout(_stack(), _ENGINE_LINES))

    fields = macro_gap_fields("floorplan", completed)

    assert fields["macro_pin_gaps"]["undersized_count"] == 1
    assert capsys.readouterr().err == (
        f"klt place-and-route: warning: {_CHANNEL_WARNING}\n"
    )
    assert macro_gap_warnings([fields, {"name": "place"}]) == [_CHANNEL_WARNING]


def test_only_the_floorplan_stage_carries_the_field(capsys):
    completed = SimpleNamespace(stdout=_stdout(_stack(), _ENGINE_LINES))

    assert macro_gap_fields("place", completed) == {}
    assert macro_gap_fields("floorplan", SimpleNamespace(stdout=None)) == {
        "macro_pin_gaps": None
    }
    assert capsys.readouterr().err == ""
    assert macro_gap_warnings([]) == []
    assert macro_gap_warnings([{"name": "floorplan"}]) == []
    assert macro_gap_warnings([{"macro_pin_gaps": None}]) == []


def test_die_boundary_warning_names_the_edge_and_its_columns():
    gap = {
        **_record("die", "vertical", [_edge("u0", "west", 32, 30)], 9.0),
        "connected_pin_count": 30,
        "gcell_count": 1,
        "tracks": 22,
        "tracks_by_layer": {"met2": 15, "met4": 7},
        "pins_exceed_tracks": True,
    }
    empty = {**gap, "tracks": 0, "tracks_by_layer": {}, "gcell_count": 0}
    block = {"status": "measured", "reason": None, "gaps": [gap, empty]}

    first, second = macro_gap_warnings([{"macro_pin_gaps": block}])

    assert first.startswith(
        "macro pin gap (issue #10486): u0.west (30 of 32 pins wired) faces the die "
        "boundary across 9 um: 1 whole GCell column offers 22 vertical routing "
        "tracks (met2 15, met4 7) for 30 wired pins. "
    )
    assert (
        "0 whole GCell columns offer 0 vertical routing tracks (no signal layer)"
        in second
    )
