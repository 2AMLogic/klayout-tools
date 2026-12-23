"""Graded mesh lines around contacts in wide metal (issue #10682).

The reference values are the issue's own: the same plate solved with uniform
extra cut lines, so they do not come from the grading under test.
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

from klayout_tools import extract_graph_mesh
from klayout_tools.cli import main
from klayout_tools.extract_graph_mesh import port_mesh_lines, spread_budget
from klayout_tools.extract_resistance_graph import (
    LandingInput,
    PortInput,
    RoleInput,
    build_resistance_graph,
    terminal_resistance_matrix,
)
from klayout_tools.extract_resistance_graph_caps import RESISTANCE_GRAPH_CAP_DEFAULTS
from test_extract_resistance_graph_caps import (
    LI1,
    LI1_LABEL,
    LICON1,
    UM,
    _perforated_plate,
)

PLATE = (0, 0, 10 * UM, 10 * UM)
NEAR, FAR = (500, 500, 720, 720), (9280, 9280, 9500, 9500)
#: Squares between NEAR and FAR on PLATE with extra lines every 0.25 um.
FINE_MESH_SQUARES = 3.289128
LI1_SHEET_OHM = 12.8  # sky130


def _graph(conductor, *ports, **caps):
    """One 1 ohm/sq conductor with a terminal per entry of ``ports``, each a
    tuple of patch boxes."""
    polygon = (
        conductor
        if isinstance(conductor, kdb.Polygon)
        else kdb.Polygon(kdb.Box(*conductor))
    )
    return build_resistance_graph(
        [RoleInput("m", 1.0, (polygon,))],
        [
            PortInput(f"p{i}", tuple(("m", kdb.Box(*box)) for box in boxes))
            for i, boxes in enumerate(ports)
        ],
        [],
        0.001,
        **caps,
    )


def _squares(graph) -> float:
    assert graph.status == "ok"
    return terminal_resistance_matrix(graph).pair_resistance_ohm[0][1]


def _ungraded(monkeypatch, *args, **caps):
    with monkeypatch.context() as patch:
        patch.setattr(extract_graph_mesh, "SPREAD_CELLS", 0)
        return _graph(*args, **caps)


def test_cli_extract_matches_the_fine_mesh_on_a_wide_plate(tmp_path, capsys):
    layout = kdb.Layout()
    top = layout.create_cell("TOP")
    top.shapes(layout.layer(*LI1)).insert(kdb.Box(*PLATE))
    for box in (NEAR, FAR):
        top.shapes(layout.layer(*LICON1)).insert(kdb.Box(*box))
    label = kdb.Text("PL", kdb.Trans(5 * UM, 5 * UM))
    top.shapes(layout.layer(*LI1_LABEL)).insert(label)
    path = tmp_path / "plate.gds"
    layout.write(str(path))

    argv = ["extract", str(path), "--deck", "sky130", "--pins", "PL"]
    flags = ["--parasitics", "--resistance-graph", "--format", "json"]
    assert main([*argv, *flags]) == 0
    (net,) = json.loads(capsys.readouterr().out)["parasitics"]["nets"]
    graph = net["resistance_graph"]
    assert graph["status"] == "ok"
    assert graph["diagnostics"] == []
    squares = graph["pair_resistance_ohm"][0][1] / LI1_SHEET_OHM
    assert squares == pytest.approx(FINE_MESH_SQUARES, rel=0.10)
    assert graph["nodes"] < 500


def test_boxes_tied_at_their_inner_faces_match_the_fine_mesh():
    """1 um boxes in opposite corners, tied where current leaves them. The
    issue gives 2.38 squares on a 0.125 um mesh."""
    um, far = UM, 9 * UM
    near_faces = ((um, 0, um, um), (0, um, um, um))
    far_faces = ((far, far, far, 10 * um), (far, far, 10 * um, far))
    graph = _graph(PLATE, near_faces, far_faces)
    assert _squares(graph) == pytest.approx(2.38, rel=0.05)


def test_contact_attached_along_the_plate_edge_is_graded(monkeypatch):
    """A 0.22 um side contact facing a full-width edge: 2.219 squares with
    extra lines every 0.125 um."""
    ports = (((0, 4890, 0, 5110),), ((10 * UM, 0, 10 * UM, 10 * UM),))
    assert _squares(_graph(PLATE, *ports)) == pytest.approx(2.219, rel=0.10)
    assert _squares(_ungraded(monkeypatch, PLATE, *ports)) > 20


@pytest.mark.parametrize("vertical", [False, True])
@pytest.mark.parametrize(("inset", "squares"), [(0, 10.0), (2 * UM, 9.0)])
def test_full_width_ports_leave_a_strip_exact_and_uncut(vertical, inset, squares):
    """Edge ports give ``L / W``; area ports keep their centre-to-centre
    value. Neither adds a line, so the strip has only its required pieces."""

    def box(left, bottom, right, top):
        return (bottom, left, top, right) if vertical else (left, bottom, right, top)

    length, width = 20 * UM, 2 * UM
    graph = _graph(
        box(0, 0, length, width),
        (box(0, 0, inset, width),),
        (box(length - inset, 0, length, width),),
    )
    assert _squares(graph) == pytest.approx(squares, rel=1e-9)
    assert sum(n.kind == "piece" for n in graph.nodes) == (3 if inset else 1)


@pytest.mark.parametrize("vertical", [False, True])
def test_grading_never_cuts_a_full_width_port_along_the_current(vertical):
    """A small contact's lines stop at a port that crosses the whole strip."""

    def turned(box):
        return kdb.Box(box[1], box[0], box[3], box[2]) if vertical else kdb.Box(*box)

    strip = kdb.Polygon(turned((0, 0, 20 * UM, 2 * UM)))
    port, contact = turned((0, 0, 4 * UM, 2 * UM)), turned((4200, 900, 4300, 1000))
    lines = port_mesh_lines(strip, [port, contact], ((), ()), 4096, 4096)
    along, across = (lines[1], lines[0]) if vertical else (lines[0], lines[1])
    assert lines[2] > 0
    assert not [c for c in along if 0 < c < 4 * UM]
    assert [c for c in along if 4300 < c < 20 * UM]
    assert [c for c in across if 1000 < c < 2 * UM]


def test_grading_stops_where_a_long_wire_carries_uniform_current():
    """The line count does not follow the wire's length."""

    def pieces(length):
        contacts = (((30, 30, 200, 200),), ((length - 200, 30, length - 30, 200),))
        graph = _graph((0, 0, length, 230), *contacts)
        assert _squares(graph) > 0
        return sum(n.kind == "piece" for n in graph.nodes)

    assert pieces(100 * UM) == pieces(1000 * UM) < 40


def test_net_near_the_cell_cap_keeps_its_graph():
    """The 87-column perforated plate solves today; one more column is over
    the cell cap."""

    def build(cols):
        plate, near, far = _perforated_plate(cols, 10)
        return _graph(plate, (near,), (far,))

    graph = build(87)
    assert (len(graph.nodes), len(graph.edges)) == (3105, 4173)
    assert 0 < _squares(graph) < float("inf")
    assert [d.code for d in build(88).diagnostics] == ["graph_too_large"]


def test_grading_that_does_not_fit_the_cell_cap_is_dropped(monkeypatch):
    """Small contacts on the same plate: there is no room for their lines."""
    plate, _near, far = _perforated_plate(83, 10)
    ports = (((100, 100, 200, 200),), ((far[2] - 200, far[3] - 200, *far[2:]),))
    graph = _graph(plate, *ports)
    assert graph.status == "ok"
    assert graph == _ungraded(monkeypatch, plate, *ports)


@pytest.mark.parametrize("cap", ["max_nodes", "max_edges"])
def test_grading_over_a_net_cap_falls_back_to_the_plain_mesh(monkeypatch, cap):
    plain = _ungraded(monkeypatch, PLATE, (NEAR,), (FAR,))
    needed = len(plain.nodes if cap == "max_nodes" else plain.edges)
    assert _graph(PLATE, (NEAR,), (FAR,), **{cap: needed}) == plain
    (refused,) = _graph(PLATE, (NEAR,), (FAR,), **{cap: needed - 1}).diagnostics
    assert refused.code == "graph_too_large"


def test_grading_coarsens_before_it_is_dropped(monkeypatch):
    sizes = []
    for cells in (8192, 300, 100, 0):
        monkeypatch.setattr(extract_graph_mesh, "SPREAD_CELLS", cells)
        graph = _graph(PLATE, (NEAR,), (FAR,))
        sizes.append((len(graph.nodes), _squares(graph)))
    assert sizes == sorted(sizes, key=lambda s: (-s[0], s[1]))
    assert len({nodes for nodes, _ in sizes}) == 4


def test_budget_is_shared_between_the_terminals():
    assert [spread_budget(n) for n in (0, 1)] == [0, 0]
    assert spread_budget(2) == RESISTANCE_GRAPH_CAP_DEFAULTS["max_cells"]
    assert spread_budget(64) == spread_budget(2) // 32


def test_landing_between_two_plates_is_graded_on_both():
    boxes = [kdb.Box(*b) for b in (NEAR, FAR)]
    landing = kdb.Box(4890, 4890, 5110, 5110)
    plate = kdb.Polygon(kdb.Box(*PLATE))
    graph = build_resistance_graph(
        [RoleInput(name, 1.0, (plate,)) for name in ("lower", "upper")],
        [
            PortInput("a", (("lower", boxes[0]),)),
            PortInput("b", (("upper", boxes[1]),)),
        ],
        [LandingInput("lower", "upper", landing, 0.0484, 0.0)],
        0.001,
    )
    assert graph.status == "ok"
    for role in ("lower", "upper"):
        widths = {
            n.bbox[2] - n.bbox[0]
            for n in graph.nodes
            if n.role == role and n.bbox is not None and n.bbox[0] == landing.right
        }
        assert widths == {220}


def test_patch_off_the_metal_adds_no_grading():
    """An L: one box is inside its extent but off its metal, one is a point."""
    corner = kdb.Region(kdb.Box(*PLATE)) - kdb.Region(kdb.Box(2000, 2000, 10000, 10000))
    (metal,) = corner.each()
    boxes = [kdb.Box(5000, 5000, 5200, 5200), kdb.Box(500, 500, 500, 500)]
    xs, ys, added = port_mesh_lines(metal, boxes, ((), ()), 4096, 4096)
    assert (xs, ys, added) == ([500, 5000, 5200], [500, 5000, 5200], 0)
