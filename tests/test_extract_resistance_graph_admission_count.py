"""The adjusted terminal count of a refused net (issue #11991).

A net over the terminal cap even with each card terminal's contacts counted
once is refused, and the refusal names the grouped count however far over the
cap it is, so a caller knows the cap to set. The count is checked on a
connectivity graph that is never solved, and that the terminal cap does not
bound. The fixtures are those of
``test_extract_resistance_graph_admission.py``.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from klayout_tools._time_budget import TimeBudgetExceeded, time_budget
from klayout_tools._unionfind import UnionFind
from klayout_tools.extract_graph_admission import (
    build_admitted_graph,
    build_connectivity_graph,
)
from klayout_tools.extract_resistance_graph import (
    LandingInput,
    PortInput,
    RoleInput,
    build_resistance_graph,
)
from test_extract_resistance_graph_admission import (
    DBU,
    _contact,
    _has_star_leg,
    _net,
    _network_run,
    _strips,
    _wide_parallel_fingers,
)


def test_over_cap_card_count_is_reported_at_default_caps(tmp_path):
    """105 fingers: 421 raw ports and 106 card and pin terminals per net,
    both over the default cap. The refusal names the 106, which is the cap
    that admits the net: 105 does not. The graded mesh of this net is over the
    default cell cap, which must not hide the count (issue #11991)."""
    layout = _wide_parallel_fingers(105)
    geometry = {"max_cells": 65536, "max_nodes": 65536, "max_edges": 262144}
    for label, caps, cap in (
        ("default", None, 64),
        ("one_short", {**geometry, "max_terminals": 105}, 105),
    ):
        report, path = _network_run(tmp_path, label, layout, caps)
        for name in ("D", "S"):
            result = _net(report, name)
            (diagnostic,) = result["diagnostics"]
            assert diagnostic["detail"] == {
                "terminals": 106,
                "max_terminals": cap,
                "raw_terminals": 421,
                "adjusted_terminals": 106,
            }
            assert result["network"]["written"] == "legacy"
            assert _has_star_leg(path, name)
    report, _ = _network_run(
        tmp_path, "admitted", layout, {**geometry, "max_terminals": 106}
    )
    for name in ("D", "S"):
        result = _net(report, name)
        assert len(result["terminals"]) == 106
        assert result["network"]["written"] == "reduced"


def test_over_cap_check_splits_only_the_card_on_separate_conductors():
    """Two cards are over a cap of one. The one on two strips keeps its
    contacts, the one on a single strip is still counted once."""
    near, far, left, right = (_contact(x) for x in (40, 240, 440, 480))
    strips = ((0, 0, 100, 100), (200, 0, 300, 100), (400, 0, 600, 100))
    role = RoleInput("metal0", 0.125, tuple(kdb.Box(*box) for box in strips))
    ports = [near, far, left, right]
    claims = [(1, 1, near.name), (1, 1, far.name), (2, 1, left.name)]
    claims.append((2, 1, right.name))
    graph, grouping = build_admitted_graph(
        [role], ports, [], DBU, claims, {"max_terminals": 1}
    )
    assert [port.name for port in grouping.ports] == [
        left.name.replace("via@", "device@"),
        near.name,
        far.name,
    ]
    assert grouping.adjusted_terminals == 3
    (diagnostic,) = graph.diagnostics
    assert diagnostic.detail["adjusted_terminals"] == 3


def test_over_cap_check_reports_geometry_it_cannot_cut():
    triangle = kdb.Polygon([kdb.Point(0, 0), kdb.Point(0, 100), kdb.Point(300, 0)])
    role = RoleInput("metal0", 0.125, (triangle,))
    ports = [_contact(x) for x in (40, 60, 240)]
    claims = [(1, 1, ports[0].name), (1, 1, ports[1].name), (2, 1, ports[2].name)]
    graph, grouping = build_admitted_graph(
        [role], ports, [], DBU, claims, {"max_terminals": 1}
    )
    assert grouping.adjusted_terminals is None
    (diagnostic,) = graph.diagnostics
    assert diagnostic.detail["adjusted_terminals_reason"] == "unsupported_geometry"
    assert "adjusted_terminals_limits" not in diagnostic.detail


# -- the connectivity check ---------------------------------------------------


def _groups(graph):
    """The terminal names, grouped by the conductor that joins them."""
    components = UnionFind()
    for edge in graph.edges:
        components.union(edge.a, edge.b)
    groups = {}
    for name, node in graph.terminals:
        groups.setdefault(components.find(node), set()).add(name)
    return sorted(sorted(group) for group in groups.values())


def test_connectivity_graph_joins_what_the_full_mesh_joins():
    """Overlapping, edge and merely abutting patches, a corner-only touch and
    a via: the vertex grid reaches the same conductors as the full mesh."""
    boxes = ((0, 0, 1000, 100), (1000, 100, 1400, 500), (0, 300, 600, 400))
    roles = [
        RoleInput("metal0", 0.125, tuple(kdb.Box(*box) for box in boxes)),
        RoleInput("metal1", 0.125, (kdb.Box(400, 0, 500, 400),)),
    ]

    def port(name, *box, role="metal0"):
        return PortInput(name, ((role, kdb.Box(*box)),))

    ports = [
        port("end", 0, 0, 0, 100),
        port("inside", 700, 20, 720, 80),
        port("across", 800, 0, 800, 100),
        port("abutting", 100, 100, 120, 120),
        port("corner", 1200, 300, 1220, 320),
        port("upper", 100, 320, 120, 340),
    ]
    via = LandingInput("metal0", "metal1", kdb.Box(440, 40, 460, 60), 0.0289, 9.0)
    second = LandingInput("metal0", "metal1", kdb.Box(440, 340, 460, 360), 0.0289, 9.0)
    for landings in ([], [via], [via, second]):
        full = build_resistance_graph(roles, ports, landings, DBU)
        coarse = build_connectivity_graph(roles, ports, landings, DBU)
        assert _groups(coarse) == _groups(full)
        assert [d.detail.get("port") for d in coarse.diagnostics] == [
            d.detail.get("port") for d in full.diagnostics
        ]
        assert len(coarse.nodes) < len(full.nodes)
    assert _groups(coarse) == [
        ["abutting"],
        ["across", "end", "inside", "upper"],
        ["corner"],
    ]


def test_connectivity_graph_honours_the_time_budget():
    role, ports, _claims = _strips(((0, 0, 300, 100),), False)
    with pytest.raises(TimeBudgetExceeded):
        with time_budget(-1.0):
            build_connectivity_graph([role], ports, [], DBU)
            pytest.fail("the check ran to the end without reading the clock")
