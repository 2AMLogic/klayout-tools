"""Graded mesh lines where a narrow wire opens into wide metal (issue #10694).

The reference values are the issue's own or the same shapes solved with uniform
extra cut lines, so they do not come from the grading under test.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from klayout_tools import extract_graph_mesh
from klayout_tools.extract_graph_mesh import port_mesh_lines
from test_extract_graph_mesh import (
    LI1_SHEET_OHM,
    PLATE,
    UM,
    _cli_graph,
    _graph,
    _reduced,
    _squares,
    _ungraded,
)

#: A 0.22 um wire entering the middle of PLATE's left side, and the squares
#: from its end edge to PLATE's right edge with extra lines every 0.125 um.
WIRE = (-2000, 4890, 0, 5110)
WIRE_END, PLATE_END = ((-2000, 4890, -2000, 5110),), ((10 * UM, 0, 10 * UM, 10 * UM),)
WIRE_PLATE_SQUARES = 11.310


def _wire_plate(wire=WIRE, plate=PLATE) -> kdb.Polygon:
    """``plate`` with ``wire`` entering its left side, as one merged polygon."""

    (polygon,) = kdb.Region([kdb.Box(*wire), kdb.Box(*plate)]).merged().each()
    return polygon


def test_wire_opening_into_a_plate_matches_the_fine_mesh(monkeypatch):
    """A 0.22 um wire entering the middle of a plate's side, with full-width
    ports at both ends (issue #10694): 32.44 squares without the lines."""
    ends = (WIRE_END, PLATE_END)
    graph = _graph(_wire_plate(), *ends)
    assert graph.diagnostics == ()
    assert _squares(graph) == pytest.approx(WIRE_PLATE_SQUARES, rel=0.10)
    assert sum(n.kind == "piece" for n in graph.nodes) < 100
    plain = _ungraded(monkeypatch, _wire_plate(), *ends)
    assert _squares(plain) == pytest.approx(32.44, rel=1e-3)
    detail = _reduced(plain)
    assert (detail["ungraded_polygons"], detail["scale"]) == (1, None)
    assert (detail["limits"], detail["max_added_cells"]) == (["max_added_cells"], 0)


def test_wire_flush_with_the_plate_edge_is_graded_too():
    """One corner at the junction instead of two: 12.367 squares with extra
    lines every 0.125 um, 32.786 without them."""
    ends = (((-2000, 0, -2000, 220),), PLATE_END)
    graph = _graph(_wire_plate((-2000, 0, 0, 220)), *ends)
    assert _squares(graph) == pytest.approx(12.367, rel=0.10)
    assert sum(n.kind == "piece" for n in graph.nodes) < 100


def test_junction_pieces_are_as_wide_as_the_wire_and_double_away_from_it():
    lines = port_mesh_lines(_wire_plate(), [], ((), ()), 4096).wanted
    assert [c for c in lines.x if 0 < c < 4000] == [220, 660, 1540, 3300]
    assert [c for c in lines.y if 5110 < c < 7000] == [5330, 5770, 6650]
    assert [c for c in lines.y if 3000 < c < 4890] == [3350, 4230, 4670]


def test_junction_value_does_not_depend_on_how_the_layout_is_turned():
    drawn = _graph(_wire_plate(), WIRE_END, PLATE_END)
    for angle in range(4):
        for mirror in (0, 1):
            turn = kdb.Trans(angle, mirror, 0, 0)
            ends = tuple(
                tuple(kdb.Box(*box).transformed(turn) for box in port)
                for port in (WIRE_END, PLATE_END)
            )
            graph = _graph(_wire_plate().transformed(turn), *ends)
            assert _squares(graph) == pytest.approx(_squares(drawn), rel=1e-9)
            assert (len(graph.nodes), len(graph.edges)) == (
                len(drawn.nodes),
                len(drawn.edges),
            )


@pytest.mark.parametrize("cap", ["max_nodes", "max_edges"])
def test_junction_lines_over_a_net_cap_fall_back_to_the_plain_mesh(monkeypatch, cap):
    ends = (WIRE_END, PLATE_END)
    plain = _ungraded(monkeypatch, _wire_plate(), *ends)
    needed = len(plain.nodes if cap == "max_nodes" else plain.edges)
    graph = _graph(_wire_plate(), *ends, **{cap: needed})
    assert (graph.nodes, graph.edges) == (plain.nodes, plain.edges)
    detail = _reduced(graph)
    assert (detail["ungraded_polygons"], detail["scale"], detail["limits"]) == (
        1,
        None,
        [cap],
    )


def _bend(second_arm) -> tuple[kdb.Polygon, tuple]:
    """A 1 um L: one arm along x, 10 um long, and ``second_arm`` along y; and
    full-width ports at their ends."""
    width = second_arm[2]
    (polygon,) = (
        kdb.Region([kdb.Box(0, 0, 10 * UM, UM), kdb.Box(*second_arm)]).merged().each()
    )
    ends = (((10 * UM, 0, 10 * UM, UM),), ((0, 10 * UM, width, 10 * UM),))
    return polygon, ends


def test_bend_between_parts_of_one_width_adds_no_line():
    """The vertex mesh keeps its 19 squares. A fine mesh gives 18.57, but no
    width changes at a bend, so it is not graded."""
    polygon, ends = _bend((0, 0, UM, 10 * UM))
    assert port_mesh_lines(polygon, [], ((), ()), 4096).wanted.added == 0
    graph = _graph(polygon, *ends)
    assert _squares(graph) == 19.0
    assert sum(n.kind == "piece" for n in graph.nodes) == 3


def test_bend_into_a_wider_part_is_graded(monkeypatch):
    """The arm along y 2 um wide: 13.159 squares with extra lines every
    0.125 um, 13.75 without them."""
    polygon, ends = _bend((0, 0, 2 * UM, 10 * UM))
    assert _squares(_graph(polygon, *ends)) == pytest.approx(13.159, rel=0.05)
    assert _squares(_ungraded(monkeypatch, polygon, *ends)) > 13.3


def test_a_diagonal_edge_and_a_one_database_unit_notch_add_no_junction_line():
    """A corner on a diagonal edge is none, and metal with a diagonal edge
    has no columns to measure, so a junction elsewhere on it is not graded
    either (the graph refuses such metal anyway). A notch one database unit
    wide faces a column too thin to hold metal. None of this fails."""
    triangle = kdb.Polygon(
        [
            kdb.Point(4 * UM, 10 * UM),
            kdb.Point(6 * UM, 10 * UM),
            kdb.Point(5 * UM, 9 * UM),
        ]
    )
    cut = kdb.Region(kdb.Box(*PLATE)) - kdb.Region(triangle)
    (polygon,) = kdb.Region([*cut.each(), kdb.Polygon(kdb.Box(*WIRE))]).merged().each()
    meshes = port_mesh_lines(polygon, [], ((), ()), 4096)
    assert set(map(id, meshes.levels)) == {id(meshes.wanted)}
    notched = kdb.Region(kdb.Box(*PLATE)) - kdb.Region(
        kdb.Box(5000, 9999, 5001, 10 * UM)
    )
    (polygon,) = notched.merged().each()
    assert port_mesh_lines(polygon, [], ((), ()), 4096).wanted.added == 0


def test_t_junction_and_a_hole_are_graded_only_where_the_widths_differ():
    """A stem as wide as the bar it meets, and a square hole in a plate, leave
    the same metal width beside both edges of every inward corner."""
    plate, bar = (
        kdb.Region(kdb.Box(*PLATE)),
        kdb.Region(kdb.Box(0, UM, 10 * UM, 2 * UM)),
    )
    shapes = [
        bar + kdb.Region(kdb.Box(4500, 0, 5500, UM)),
        bar + kdb.Region(kdb.Box(4890, 0, 5110, UM)),
        plate - kdb.Region(kdb.Box(4 * UM, 4 * UM, 6 * UM, 6 * UM)),
        plate - kdb.Region(kdb.Box(4500, 2500, 5500, 7500)),
    ]
    added = [
        port_mesh_lines(polygon, [], ((), ()), 4096).wanted.added
        for shape in shapes
        for polygon in shape.merged().each()
    ]
    assert [(cells > 0) for cells in added] == [False, True, False, True]


def test_cli_extract_matches_the_fine_mesh_where_a_wire_opens_into_a_plate(
    tmp_path, capsys, monkeypatch
):
    """A 0.17 um li1 wire from one contact into a 10 um plate with the other
    near its far corner. 16.252 squares with extra lines every 0.125 um
    between the contacts' sides on the outline, 71.063 without them."""
    conductor = ((0, 4915, 2000, 5085), (2000, 0, 12 * UM, 10 * UM))
    contacts = ((0, 4915, 170, 5085), (11 * UM + 830, 170, 12 * UM, 340))

    def squares(graph):
        assert graph["status"] == "ok"
        return graph["pair_resistance_ohm"][0][1] / LI1_SHEET_OHM

    graph = _cli_graph(tmp_path, capsys, conductor, contacts, (7 * UM, 5 * UM))
    assert (graph["diagnostics"], graph["nodes"] < 300) == ([], True)
    assert squares(graph) == pytest.approx(16.252, rel=0.10)
    monkeypatch.setattr(extract_graph_mesh, "SPREAD_CELLS", 0)
    plain = _cli_graph(tmp_path, capsys, conductor, contacts, (7 * UM, 5 * UM))
    assert squares(plain) == pytest.approx(71.063, rel=1e-3)
    (note,) = plain["diagnostics"]
    assert (note["code"], note["detail"]["limits"]) == (
        "spreading_mesh_reduced",
        ["max_added_cells"],
    )
