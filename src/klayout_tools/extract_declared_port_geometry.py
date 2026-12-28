"""Where each declared ``--resistance-port`` lands on its net's metal.

The geometry half of :mod:`klayout_tools.extract_declared_ports`: a selector
(box or cell edge) becomes patches of the net's own conductor, and declarations
with the same patches become one electrode. A terminal selection
(``terminals=``) is placed by
:func:`klayout_tools.extract_declared_ports.tied_device_ports` instead,
through its devices' contacts.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from ._time_budget import checked
from .extract_base import ExtractError
from .extract_resistance_graph import GraphDiagnostic, PortInput

if TYPE_CHECKING:
    import klayout.db as kdb

    from .extract_declared_ports import ResistancePort

FLAG = "--resistance-port"
#: A layout database coordinate is a signed 32-bit count of database units.
_COORD_MIN, _COORD_MAX = -(2**31), 2**31 - 1


def _edge_patches(region: kdb.Region, edge: str, cell_box: kdb.Box) -> list[kdb.Box]:
    """Where ``region``'s outline runs along one side of ``cell_box``, as
    zero-width boxes."""
    import klayout.db as kdb

    if cell_box.empty():
        return []
    p1, p2 = cell_box.p1, cell_box.p2
    side = {
        "left": kdb.Edge(p1.x, p1.y, p1.x, p2.y),
        "right": kdb.Edge(p2.x, p1.y, p2.x, p2.y),
        "bottom": kdb.Edge(p1.x, p1.y, p2.x, p1.y),
        "top": kdb.Edge(p1.x, p2.y, p2.x, p2.y),
    }[edge]
    shared = (region.edges() & kdb.Edges(side)).merged()
    return [run.bbox() for run in shared.each() if run.length() > 0]


def _grid_box(port: ResistancePort, dbu: float) -> kdb.Box:
    """``port.box_um`` on the database grid, refused when it does not fit."""
    import klayout.db as kdb

    assert port.box_um is not None
    scaled = [v / dbu for v in port.box_um]  # may overflow to infinity
    if not all(_COORD_MIN <= v <= _COORD_MAX for v in scaled):
        raise ExtractError(
            f"{FLAG} {port.name!r}: box {list(port.box_um)} is outside the "
            f"coordinate range of the layout's {dbu:g} um database grid "
            f"({_COORD_MIN * dbu:.10g} to {_COORD_MAX * dbu:.10g} um)"
        )
    return kdb.Box(*(round(v) for v in scaled))


def _port_patches(
    port: ResistancePort, region: kdb.Region, cell_box: kdb.Box, dbu: float
) -> tuple[list[kdb.Box], dict[str, Any]]:
    """The conductor ``port`` reaches, and its selector on the database grid
    (µm): ``{"box_um": [...]}`` or ``{"edge": ..., "edge_um": ...}``."""
    import klayout.db as kdb

    if port.edge is not None:
        at = {
            "left": cell_box.left,
            "right": cell_box.right,
            "bottom": cell_box.bottom,
            "top": cell_box.top,
        }[port.edge]
        at_um = None if cell_box.empty() else round(at * dbu, 6)
        selector: dict[str, Any] = {"edge": port.edge, "edge_um": at_um}
        return _edge_patches(region, port.edge, cell_box), selector
    box = _grid_box(port, dbu)
    sides = (box.left, box.bottom, box.right, box.top)
    selector = {"box_um": [round(v * dbu, 6) for v in sides]}
    metal = region & kdb.Region(box)
    if metal.is_empty():
        return [], selector
    # The patch is the bounds of the metal inside the box, never the box: empty
    # space must not move a mesh line or make a second electrode of the same metal.
    return [metal.bbox()], selector


def declared_electrodes(
    regions: Mapping[str, kdb.Region],
    ports: Sequence[ResistancePort],
    cell_box: kdb.Box,
    dbu: float,
) -> tuple[
    list[PortInput],
    dict[str, str],
    list[dict[str, Any]],
    list[GraphDiagnostic],
]:
    """Place each declaration on its net's metal.

    Declarations that reach exactly the same conductor are one electrode and
    become one graph port: a second one would add its own way into the metal,
    and read the resistance of both ways between the two names. Returns the
    graph ports, the graph port name of every declaration that reaches metal,
    the ``declared_ports`` entries and the ``unattached_port`` diagnostics."""
    import klayout.db as kdb

    attached: list[PortInput] = []
    electrode_of: dict[str, str] = {}
    by_metal: dict[tuple[str, frozenset[tuple[int, ...]]], str] = {}
    declared: list[dict[str, Any]] = []
    missed: list[GraphDiagnostic] = []
    for port in checked(ports):
        assert port.layer is not None  # a terminal selection is placed elsewhere
        region = regions.get(port.layer, kdb.Region())
        patches, selector = _port_patches(port, region, cell_box, dbu)
        declared.append({"name": port.name, "layer": port.layer, **selector})
        if patches:
            metal = frozenset((b.left, b.bottom, b.right, b.top) for b in patches)
            electrode = by_metal.setdefault((port.layer, metal), port.name)
            electrode_of[port.name] = electrode
            if electrode == port.name:
                where = tuple((port.layer, box) for box in patches)
                attached.append(PortInput(port.name, where, equipotential=True))
            continue
        spot = f"at its {port.edge} cell edge" if port.edge else "in its box"
        missed.append(
            GraphDiagnostic(
                "unattached_port",
                f"port {port.name!r}: net {port.net!r} has no {port.layer!r} "
                f"conductor {spot}",
                {"port": port.name, "net": port.net, "role": port.layer, **selector},
            )
        )
    return attached, electrode_of, declared, missed
