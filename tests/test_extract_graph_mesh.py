"""Graded mesh lines around contacts in wide metal (issue #10682); the lines
where a narrow wire opens into one are in ``test_extract_graph_mesh_junction``.

The reference values are the issue's own: the same plate solved with uniform
extra cut lines, so they do not come from the grading under test. They are not
converged: uniform meshes of the issue's plate extrapolate to about 2.9 squares.
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

from klayout_tools import extract_graph_mesh
from klayout_tools.cli import main
from klayout_tools.extract_graph_mesh import (
    MAX_SPREAD_CELLS,
    SPREAD_CELLS,
    SPREAD_SCALES,
    MeshLines,
    net_meshes,
    port_mesh_lines,
    spread_budget,
)
from klayout_tools.extract_resistance_graph import (
    LandingInput,
    PortInput,
    RoleInput,
    build_resistance_graph,
    effective_resistance,
    terminal_resistance_matrix,
)
from klayout_tools.extract_resistance_graph_caps import RESISTANCE_GRAPH_CAP_DEFAULTS
from klayout_tools.ir_factor import FactoredNetwork
from klayout_tools.pex_resistance_graph import _resistance_graph_fallback_reason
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
            PortInput(
                f"p{i}",
                tuple(
                    ("m", box if isinstance(box, kdb.Box) else kdb.Box(*box))
                    for box in boxes
                ),
            )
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


def _reduced(graph) -> dict:
    """The detail of the graph's one diagnostic, a reduced mesh."""
    assert graph.status == "ok"
    (note,) = graph.diagnostics
    assert note.code == "spreading_mesh_reduced"
    return note.detail


def _cli_graph(tmp_path, capsys, conductor, contacts, label_at) -> dict:
    """The ``resistance_graph`` report on sky130 li1 of ``conductor`` (boxes)
    with a label at ``label_at`` and a li.1 contact at each of ``contacts``."""
    layout = kdb.Layout()
    top = layout.create_cell("TOP")
    for box in conductor:
        top.shapes(layout.layer(*LI1)).insert(kdb.Box(*box))
    for box in contacts:
        top.shapes(layout.layer(*LICON1)).insert(kdb.Box(*box))
    top.shapes(layout.layer(*LI1_LABEL)).insert(kdb.Text("PL", kdb.Trans(*label_at)))
    path = tmp_path / "net.gds"
    layout.write(str(path))

    argv = ["extract", str(path), "--deck", "sky130", "--pins", "PL"]
    flags = ["--parasitics", "--resistance-graph", "--format", "json"]
    assert main([*argv, *flags]) == 0
    (net,) = json.loads(capsys.readouterr().out)["parasitics"]["nets"]
    return net["resistance_graph"]


def _cli_plate_graph(tmp_path, capsys) -> dict:
    """The ``resistance_graph`` report of the first issue's plate."""
    return _cli_graph(tmp_path, capsys, (PLATE,), (NEAR, FAR), (5 * UM, 5 * UM))


def test_cli_extract_matches_the_fine_mesh_on_a_wide_plate(tmp_path, capsys):
    graph = _cli_plate_graph(tmp_path, capsys)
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
    lines = port_mesh_lines(strip, [port, contact], ((), ()), 4096).wanted
    along, across = (lines.y, lines.x) if vertical else (lines.x, lines.y)
    assert lines.added > 0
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
    plain = _ungraded(monkeypatch, plate, *ports)
    assert (graph.nodes, graph.edges) == (plain.nodes, plain.edges)
    detail = _reduced(graph)
    assert (detail["ungraded_polygons"], detail["scale"]) == (1, None)
    assert detail["limits"] == ["max_cells"]


@pytest.mark.parametrize("cap", ["max_nodes", "max_edges"])
def test_grading_over_a_net_cap_falls_back_to_the_plain_mesh(monkeypatch, cap):
    plain = _ungraded(monkeypatch, PLATE, (NEAR,), (FAR,))
    needed = len(plain.nodes if cap == "max_nodes" else plain.edges)
    graph = _graph(PLATE, (NEAR,), (FAR,), **{cap: needed})
    assert (graph.nodes, graph.edges) == (plain.nodes, plain.edges)
    detail = _reduced(graph)
    assert (detail["ungraded_polygons"], detail["scale"]) == (1, None)
    assert detail["limits"] == [cap]
    (refused,) = _graph(PLATE, (NEAR,), (FAR,), **{cap: needed - 1}).diagnostics
    assert refused.code == "graph_too_large"


def test_grading_coarsens_before_it_is_dropped(monkeypatch):
    """Each step costs fewer cells and reads higher, and all but the full
    grading say so."""
    sizes = []
    for budget in (4096, 100, 40, 30, 0):
        monkeypatch.setattr(extract_graph_mesh, "SPREAD_CELLS", 2 * budget)
        graph = _graph(PLATE, (NEAR,), (FAR,))
        sizes.append((len(graph.nodes), _squares(graph)))
        if budget == 4096:
            assert graph.diagnostics == ()
            continue
        detail = _reduced(graph)
        assert detail["limits"] == ["max_added_cells"]
        assert detail["max_added_cells"] == budget
        graded = budget > 0
        assert detail["coarsened_polygons"] == graded
        assert detail["ungraded_polygons"] == (not graded)
        assert (detail["scale"] in SPREAD_SCALES[1:]) == graded
    assert sizes == sorted(sizes, key=lambda s: (-s[0], s[1]))
    assert len({nodes for nodes, _ in sizes}) == 5


def test_net_cap_coarsens_before_it_drops_the_grading():
    full = _graph(PLATE, (NEAR,), (FAR,))
    graph = _graph(PLATE, (NEAR,), (FAR,), max_nodes=len(full.nodes) - 1)
    detail = _reduced(graph)
    assert (detail["coarsened_polygons"], detail["scale"]) == (1, 2)
    assert detail["limits"] == ["max_nodes"]
    assert _squares(full) < _squares(graph) < 1.2 * _squares(full)


def test_budget_is_shared_between_the_terminals():
    assert [spread_budget(n) for n in (0, 1)] == [0, 0]
    assert spread_budget(2) == MAX_SPREAD_CELLS
    assert spread_budget(2) == RESISTANCE_GRAPH_CAP_DEFAULTS["max_cells"]
    assert spread_budget(64) == SPREAD_CELLS // 64 < MAX_SPREAD_CELLS


def _crowded_ports(count):
    """Two 0.17 um contacts 24 um apart on a 40 um plate, and the rest in a
    row along its bottom edge."""
    row = [(1000 + i * (38 * UM // (count - 2)), 300) for i in range(count - 2)]
    spots = [(8 * UM, 20 * UM), (32 * UM, 20 * UM), *row]
    return [((x, y, x + 170, y + 170),) for x, y in spots]


@pytest.mark.parametrize("count", [24, 64])
def test_far_contacts_do_not_bring_the_ungraded_value_back(monkeypatch, count):
    """The pair reads 2.4 squares alone. More contacts far from it coarsen
    the mesh, which is reported, but it stays well under the plain value."""
    plate, ports = (0, 0, 40 * UM, 40 * UM), _crowded_ports(count)
    graph = _graph(plate, *ports)
    squares = effective_resistance(graph, "p0", "p1")
    plain = effective_resistance(_ungraded(monkeypatch, plate, *ports), "p0", "p1")
    assert 2.2 < squares < 3.5 < 5.5 < plain
    assert "max_added_cells" in _reduced(graph)["limits"]


@pytest.mark.parametrize("cells", [SPREAD_CELLS, 3000])
def test_value_does_not_depend_on_how_the_layout_is_turned(monkeypatch, cells):
    """Two separate plates joined by a strap on a second conductor, with more
    contacts than the short budget can grade fully."""
    monkeypatch.setattr(extract_graph_mesh, "SPREAD_CELLS", cells)
    plates = [kdb.Box(0, 0, 10 * UM, 10 * UM), kdb.Box(14 * UM, 0, 24 * UM, 10 * UM)]
    strap = kdb.Box(9 * UM, 4 * UM, 15 * UM, 5 * UM)
    vias = [kdb.Box(9400, 4400, 9600, 4600), kdb.Box(14400, 4400, 14600, 4600)]
    spots = [(1000, 1000), (22780, 8780)]
    spots += [(700 + 1100 * i, 7000) for i in range(7)]
    spots += [(14700 + 2200 * i, 2000) for i in range(3)]

    def pair(turn):
        def polygon(box):
            return kdb.Polygon(box.transformed(turn))

        graph = build_resistance_graph(
            [
                RoleInput("m1", 1.0, tuple(map(polygon, plates))),
                RoleInput("m2", 1.0, (polygon(strap),)),
            ],
            [
                PortInput(
                    f"p{i:02d}",
                    (("m1", kdb.Box(x, y, x + 220, y + 220).transformed(turn)),),
                )
                for i, (x, y) in enumerate(spots)
            ],
            [
                LandingInput("m1", "m2", via.transformed(turn), 0.04, 0.0)
                for via in vias
            ],
            0.001,
        )
        notes = [(d.code, d.detail) for d in graph.diagnostics]
        return effective_resistance(graph, "p00", "p01"), len(graph.nodes), notes

    turns = [kdb.Trans(angle, mirror, 0, 0) for angle in range(4) for mirror in (0, 1)]
    drawn, *others = [pair(turn) for turn in turns]
    assert bool(drawn[2]) == (cells < SPREAD_CELLS)
    for value, nodes, notes in others:
        assert value == pytest.approx(drawn[0], rel=1e-3)
        assert (nodes, notes) == drawn[1:]


def test_cli_reports_a_reduced_mesh_beside_ok(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(extract_graph_mesh, "SPREAD_CELLS", 0)
    graph = _cli_plate_graph(tmp_path, capsys)
    assert (graph["status"], graph["resistance_source"]) == ("ok", "graph")
    (note,) = graph["diagnostics"]
    assert note["code"] == "spreading_mesh_reduced"
    assert note["detail"] == {
        "coarsened_polygons": 0,
        "ungraded_polygons": 1,
        "scale": None,
        "limits": ["max_added_cells"],
        "max_added_cells": 0,
    }
    assert _resistance_graph_fallback_reason(graph) is None


def test_reduced_mesh_is_not_the_reason_a_failed_solve_falls_back(
    monkeypatch, tmp_path, capsys
):
    """PEX takes the first code of an unsupported net as its reason."""
    monkeypatch.setattr(extract_graph_mesh, "SPREAD_CELLS", 0)
    monkeypatch.setattr(FactoredNetwork, "transfer", lambda *_args: None)
    graph = _cli_plate_graph(tmp_path, capsys)
    codes = [d["code"] for d in graph["diagnostics"]]
    assert codes == ["singular_system", "spreading_mesh_reduced"]
    detail = graph["diagnostics"][0]["detail"]
    assert (
        detail["stage"] == "graph_solve" and detail["check"] == "unit_current_transfer"
    )
    assert detail["reference"] != detail["source"]
    assert {detail["source"], detail["reference"]} <= set(graph["terminals"])
    assert _resistance_graph_fallback_reason(graph) == "singular_system"


def test_net_without_a_pair_is_neither_graded_nor_reported():
    graph = _graph(PLATE, (NEAR,))
    assert (graph.status, graph.diagnostics) == ("ok", ())
    assert sum(n.kind == "piece" for n in graph.nodes) == 9


def test_pieces_double_away_from_a_contact_and_across_required_lines():
    """A line the caller asks for beside the contact must not restart the
    grading at a coarse size, on either side of it."""
    plate, contact = kdb.Polygon(kdb.Box(*PLATE)), kdb.Box(5000, 5000, 5100, 5100)
    lines = port_mesh_lines(plate, [contact], ((), ()), 4096).wanted
    doubled = [5000, 5100, 5200, 5400, 5800, 6600]
    assert [c for c in lines.x if 5000 <= c < 7000] == doubled
    assert [c for c in lines.x if 3000 < c < 5000] == [3500, 4300, 4700, 4900]

    extra = ((4850, 5250), ())
    lines = port_mesh_lines(plate, [contact], extra, 4096).wanted
    right = [c for c in lines.x if c >= 5250]
    left = [c for c in reversed(lines.x) if c <= 4850]
    for cuts in (right, left):
        steps = [abs(b - a) for a, b in zip(cuts, cuts[1:], strict=False)]
        assert 200 <= steps[0] <= 300
        # The last piece takes up to half a step more, to end on the outline.
        assert all(b <= 3 * a for a, b in zip(steps, steps[1:], strict=False))


def test_each_level_fits_the_cell_cap_and_the_last_is_ungraded():
    plate, contacts = kdb.Polygon(kdb.Box(*PLATE)), [kdb.Box(*NEAR), kdb.Box(*FAR)]
    full = port_mesh_lines(plate, contacts, ((), ()), 4096)
    assert full.levels[0] == full.wanted
    cells = [(len(m.x) - 1) * (len(m.y) - 1) for m in full.levels[:-1]]
    assert cells == sorted(cells, reverse=True)

    capped = port_mesh_lines(plate, contacts, ((), ()), cells[0] - 1)
    assert capped.wanted == full.wanted
    assert capped.levels == (full.levels[1], *full.levels[1:])
    first = next(net_meshes([capped, full], 2))
    assert (first.coarsened, first.ungraded) == (1, 0)
    assert first.limits == {"max_cells"}
    assert first.lines == [full.levels[1], full.wanted]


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
    meshes = port_mesh_lines(metal, boxes, ((), ()), 4096)
    cuts = [500, 5000, 5200]
    assert meshes.wanted == MeshLines(cuts, cuts)
    assert set(map(id, meshes.levels)) == {id(meshes.wanted)}
