"""Polygon-to-resistor modelling for ``klt power``'s resistive-network
extraction (:mod:`klayout_tools.power`).

One rectangular merged polygon becomes a single end-to-end edge
(:func:`_model_box_polygon`); a non-rectangular Manhattan one becomes a
finite-difference resistor mesh over its decomposed cells
(:func:`_model_mesh_polygon`, with :func:`_flow_is_horizontal` and
:func:`_cell_sides`); one with 45-degree edges becomes a centreline graph
(:func:`_model_centreline_polygon`). The network that calls these lives in
:mod:`klayout_tools._power_network`.

Split out of :mod:`klayout_tools.power` unchanged (``_cell_sides`` for issue
#5791; the three modellers for issue #8452) to respect the per-file size and
complexity ratchets. No runtime KLayout dependency: ``kdb`` is imported under
``TYPE_CHECKING`` only, for the ``kdb.Box`` annotations.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import klayout.db as kdb

    from ._power_octilinear import Plan


def _cell_sides(
    column: int,
    row: int,
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    horizontal_major: bool,
) -> tuple[
    tuple[tuple[int, int], tuple[str, int, int], float, float, float, float, bool], ...
]:
    """The four sides of one mesh cell as ``(neighbour_key, port_key, port_x,
    port_y, half_length_um, cross_um, is_major_axis_end)`` tuples.

    ``port_key`` is deliberately shared by the two cells on either side of a
    boundary, so they meet at **one** node; ``half_length_um`` is the
    centre-to-side travel along the flow direction and ``cross_um`` the
    conducting width across it.
    """
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    half_w, half_h = (x1 - x0) / 2, (y1 - y0) / 2
    width_um, height_um = x1 - x0, y1 - y0
    return (
        (
            (column - 1, row),
            ("v", column, row),
            x0,
            cy,
            half_w,
            height_um,
            horizontal_major,
        ),
        (
            (column + 1, row),
            ("v", column + 1, row),
            x1,
            cy,
            half_w,
            height_um,
            horizontal_major,
        ),
        (
            (column, row - 1),
            ("h", column, row),
            cx,
            y0,
            half_h,
            width_um,
            not horizontal_major,
        ),
        (
            (column, row + 1),
            ("h", column, row + 1),
            cx,
            y1,
            half_h,
            width_um,
            not horizontal_major,
        ),
    )


def _model_box_polygon(
    box: kdb.Box,
    entry: dict[str, Any],
    dbu: float,
    add_node: Any,
    add_edge: Any,
) -> list[tuple[str, float, float]]:
    """A rectangular merged polygon: one edge between two endpoint nodes at
    the box's ends along its longer axis -- the model ``klt power`` has always
    used, and the one every ``klt par`` standard-cell rail matches exactly."""
    x0, y0 = box.left * dbu, box.bottom * dbu
    x1, y1 = box.right * dbu, box.top * dbu
    width_um, height_um = x1 - x0, y1 - y0
    if width_um <= 0 or height_um <= 0:
        return []

    if width_um >= height_um:
        y_mid = (y0 + y1) / 2
        a_x, a_y, b_x, b_y = x0, y_mid, x1, y_mid
        length_um, cross_um = width_um, height_um
    else:
        x_mid = (x0 + x1) / 2
        a_x, a_y, b_x, b_y = x_mid, y0, x_mid, y1
        length_um, cross_um = height_um, width_um

    n_a = add_node(entry["name"], a_x, a_y)
    n_b = add_node(entry["name"], b_x, b_y)
    # A metal role's EM limit is per-width (like a real PDK's own
    # `DCCURRENTDENSITY`, mA/um at that layer's fixed thickness), so it
    # scales by this specific merged rail's own cross-width -- a narrow rail
    # has a lower absolute current limit than a wide one on the same layer,
    # exactly as electromigration physics says it should.
    current_limit_a = entry["current_limit_a_per_um"]
    if current_limit_a is not None:
        current_limit_a = current_limit_a * cross_um
    add_edge(
        "metal",
        entry["name"],
        n_a,
        n_b,
        entry["sheet_resistance_ohm_per_sq"] * length_um / cross_um,
        current_limit_a,
        entry["current_limit_source"],
        length_um=length_um,
        cross_um=cross_um,
        resistance_ohm_source=entry["sheet_resistance_source"],
    )
    return [(n_a, a_x, a_y), (n_b, b_x, b_y)]


def _model_centreline_polygon(
    plan: Plan,
    entry: dict[str, Any],
    dbu: float,
    add_node: Any,
    add_edge: Any,
) -> list[tuple[str, float, float]]:
    """A polygon with 45-degree edges: one edge per half segment of its
    :mod:`klayout_tools._power_octilinear` centreline graph (issue #11992), at
    the segment's width perpendicular to flow."""
    endpoints = []
    for x, y in plan.nodes:
        node_id = add_node(entry["name"], x * dbu, y * dbu)
        endpoints.append((node_id, x * dbu, y * dbu))
    limit_per_um = entry["current_limit_a_per_um"]
    for a, b, length, width in plan.segments:
        length_um, cross_um = length * dbu, width * dbu
        add_edge(
            "metal",
            entry["name"],
            endpoints[a][0],
            endpoints[b][0],
            entry["sheet_resistance_ohm_per_sq"] * length_um / cross_um,
            None if limit_per_um is None else limit_per_um * cross_um,
            entry["current_limit_source"],
            length_um=length_um,
            cross_um=cross_um,
            resistance_ohm_source=entry["sheet_resistance_source"],
        )
    return endpoints


def _flow_is_horizontal(
    column: int,
    row: int,
    occupied: set[tuple[int, int]],
    fallback: bool,
) -> bool:
    """Whether one decomposition cell's conductive flow runs along the
    horizontal axis -- decided from which of its neighbouring grid cells are
    actually part of the polygon, not the cell's own width-vs-height aspect
    ratio (issue #2190).

    A cell whose vertex-grid cuts happen to make it narrower along the arm's
    real flow direction than across it -- any bar with a stub/tee, or
    non-square cuts from the vertex grid -- disagreed with its own box
    aspect ratio under the old per-cell test, so the arm's true physical end
    got no terminal node while a perpendicular side of an interior cell
    spuriously got one instead. Neighbour occupancy is unambiguous for any
    cell that continues in only one direction; only an isolated single-cell
    island or a true junction (occupied on both axes) is ambiguous, and
    falls back to the box-aspect heuristic."""
    has_h_neighbour = (column - 1, row) in occupied or (column + 1, row) in occupied
    has_v_neighbour = (column, row - 1) in occupied or (column, row + 1) in occupied
    if has_h_neighbour and not has_v_neighbour:
        return True
    if has_v_neighbour and not has_h_neighbour:
        return False
    return fallback


def _model_mesh_polygon(
    cells: list[tuple[int, int, kdb.Box]],
    entry: dict[str, Any],
    dbu: float,
    add_node: Any,
    add_edge: Any,
) -> list[tuple[str, float, float]]:
    """A decomposed non-rectangular merged polygon: a finite-difference
    resistor mesh over its rectangles (issue #2171).

    Each cell gets a centre node; each boundary it shares with a neighbour
    gets a port node **shared** by both cells, and each free end of the
    cell's own longer axis gets a terminal port node so the arm's true
    extremity is still represented (that is where a pad or a load actually
    attaches). Every centre-to-port edge is ``sheet_resistance * (half the
    cell's extent along the flow direction) / (its conducting width across
    it)``, so an L's two arms contribute their own lengths at their own
    widths instead of one resistor sized by a bounding box far wider than
    either arm is drawn.
    """
    occupied = {(column, row) for column, row, _ in cells}
    ports: dict[tuple[str, int, int], str] = {}
    endpoints: list[tuple[str, float, float]] = []
    sheet_r = entry["sheet_resistance_ohm_per_sq"]
    limit_per_um = entry["current_limit_a_per_um"]

    for column, row, box in cells:
        x0, y0 = box.left * dbu, box.bottom * dbu
        x1, y1 = box.right * dbu, box.top * dbu
        if x1 - x0 <= 0 or y1 - y0 <= 0:
            continue
        centre = add_node(entry["name"], (x0 + x1) / 2, (y0 + y1) / 2)
        endpoints.append((centre, (x0 + x1) / 2, (y0 + y1) / 2))
        horizontal_major = _flow_is_horizontal(
            column, row, occupied, (x1 - x0) >= (y1 - y0)
        )
        sides = _cell_sides(column, row, x0, y0, x1, y1, horizontal_major)
        for neighbour, port_key, px, py, half_um, cross_um, is_end in sides:
            if neighbour in occupied:
                port = ports.get(port_key)
                if port is None:
                    port = add_node(entry["name"], px, py)
                    ports[port_key] = port
                    endpoints.append((port, px, py))
            elif is_end:
                port = add_node(entry["name"], px, py)
                endpoints.append((port, px, py))
            else:
                continue
            add_edge(
                "metal",
                entry["name"],
                centre,
                port,
                sheet_r * half_um / cross_um,
                None if limit_per_um is None else limit_per_um * cross_um,
                entry["current_limit_source"],
                length_um=half_um,
                cross_um=cross_um,
                resistance_ohm_source=entry["sheet_resistance_source"],
            )
    return endpoints
