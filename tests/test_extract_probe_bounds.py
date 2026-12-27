"""Check the finite probe's two meshes against analytic sheet resistances."""

import klayout.db as kdb
import pytest

from klayout_tools.extract_probe_bounds import probe_mesh
from klayout_tools.extract_resistance_graph import (
    LandingInput,
    PortInput,
    RoleInput,
    build_resistance_graph,
    terminal_resistance_matrix,
)


def _pair(graph):
    matrix = terminal_resistance_matrix(graph)
    assert matrix.status == "ok"
    return matrix.pair_resistance_ohm[0][1]


@pytest.mark.parametrize("sheet1", [0.0, 2.0], ids=["ideal-metal", "resistive-metal"])
def test_bounds_include_the_series_via_and_both_sheets(sheet1):
    # Each full-width electrode ends three squares from the via electrode.
    # M1 and M2 overlap at that electrode and connect only through its cut.
    roles = [
        RoleInput("M1", sheet1, (kdb.Polygon(kdb.Box(0, 0, 20, 4)),)),
        RoleInput("M2", 4.0, (kdb.Polygon(kdb.Box(16, 0, 36, 4)),)),
    ]
    ports = [
        PortInput("A", (("M1", kdb.Box(0, 0, 4, 4)),)),
        PortInput("B", (("M2", kdb.Box(32, 0, 36, 4)),)),
    ]
    via = LandingInput("M1", "M2", kdb.Box(16, 0, 20, 4), 16, 5)
    graph = build_resistance_graph(roles, ports, [via], 1.0)
    sheet_ohm = 3 * sheet1 + 5 + 3 * 4
    assert _pair(probe_mesh(graph, roles, None, "lower")) == pytest.approx(sheet_ohm)
    assert _pair(probe_mesh(graph, roles, None, "upper")) >= sheet_ohm


@pytest.mark.parametrize("copies", [1, 2])
def test_upper_bound_counts_current_at_an_interior_line_electrode_once(copies):
    roles = [
        RoleInput(
            "M1", 4, (kdb.Polygon(kdb.Box(0, 0, 24, 4)),), extra_cut_x=(4, 12, 20)
        )
    ]
    ports = [
        PortInput("A", (("M1", kdb.Box(8, 0, 8, 4)),) * copies),
        PortInput("B", (("M1", kdb.Box(24, 0, 24, 4)),)),
    ]
    graph = build_resistance_graph(roles, ports, [], 1.0)
    # 16 units along a 4-unit-wide strip at 4 ohms per square. The ordinary
    # cell mesh has a parallel path crossing the interior line at x = 8.
    assert _pair(graph) < 16
    assert _pair(probe_mesh(graph, roles, None, "upper")) == pytest.approx(16)
