"""The GF180 MOS rows and the reference circuit behind the
``--resistance-port terminals=`` tests (issue #10676).

Expected values come from an independent circuit of the same row: the rail,
the source pads and a zero-ohm diffusion per finger, with the selected device
faces shorted by 0 ohm ties and solved by :func:`effective_resistance`. GF180
nominal coefficients: Metal1/Metal2 90 mΩ/sq, 6.3 Ω per n+ contact, 4.5 Ω per
Via1 cut.
"""

from __future__ import annotations

import klayout.db as kdb

from klayout_tools.extract_resistance_graph import (
    LandingInput,
    PortInput,
    RoleInput,
    build_resistance_graph,
    effective_resistance,
)
from test_extract_resistance_ports import _graphs, _pairs

COMP, NPLUS, POLY, CO, VIA1 = (22, 0), (32, 0), (30, 0), (33, 0), (35, 0)
M1, M1_LABEL, M2, M2_LABEL = (34, 0), (34, 10), (36, 0), (36, 10)
PITCH = 3.0
RAIL = "name=rail,net=RAIL,layer=metal1,edge=left"


def _write(path, cell, shapes, labels) -> str:
    """Boxes and labels in µm, in one top cell named ``cell``."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell(cell)
    for layer, box in shapes:
        top.shapes(layout.layer(*layer)).insert(kdb.DBox(*box))
    for layer, text, x, y in labels:
        top.shapes(layout.layer(*layer)).insert(kdb.DText(text, x, y))
    layout.write(str(path))
    return str(path)


def _fet(shapes, labels, x, index):
    """One GF180 NMOS at ``x`` with a contacted, padded S, D and G."""
    shapes += [
        (COMP, (x, 0, x + 1.4, 1.0)),
        (NPLUS, (x - 0.2, -0.2, x + 1.6, 1.2)),
        (POLY, (x + 0.56, -0.3, x + 0.84, 1.7)),
        (POLY, (x + 0.4, 1.35, x + 1.0, 1.95)),
    ]
    for dx, dy in ((0.24, 0.5), (1.16, 0.5), (0.7, 1.65)):
        shapes += [
            (CO, (x + dx - 0.11, dy - 0.11, x + dx + 0.11, dy + 0.11)),
            (M1, (x + dx - 0.21, dy - 0.21, x + dx + 0.21, dy + 0.21)),
        ]
    labels += [
        (M1_LABEL, f"D{index}", x + 1.16, 0.5),
        (M1_LABEL, f"G{index}", x + 0.7, 1.65),
    ]


def _row(tmp_path, count=3) -> str:
    """``count`` separate NMOS whose source pads reach one Metal2 rail
    through a Via1 each. Device ``$i`` is the ``i``-th from the west; its
    drain is ``D<i>`` and its gate ``G<i>``."""
    shapes, labels = [], []
    for i in range(count):
        _fet(shapes, labels, i * PITCH, i + 1)
        shapes.append((VIA1, (i * PITCH + 0.14, 0.4, i * PITCH + 0.34, 0.6)))
    shapes.append((M2, (-1.0, 0.3, (count - 1) * PITCH + 2.0, 0.7)))
    labels.append((M2_LABEL, "RAIL", 0, 0.5))
    return _write(tmp_path / "row.gds", "ROW", shapes, labels)


def _tie(name, *members):
    return f"name={name},net=RAIL,terminals={'+'.join(members)}"


def _group(path, members, **options):
    return _graphs(path, [RAIL, _tie("row", *members)], **options)["RAIL"]


def _rail_to_row(path, members, **options):
    return _pairs(_group(path, members, **options))[("rail", "row")]


def _shorted_circuit(fingers, count, co_ohm, via_ohm) -> float:
    """A row of ``fingers`` as a circuit of its own: rail, source pads, one
    zero-ohm diffusion per finger and a device face on each. ``count`` faces
    are shorted; the resistance from the rail's west edge to that short is
    solved with ``effective_resistance``'s 0 ohm ties."""
    diffusion, pads, rail = kdb.Region(), kdb.Region(), kdb.Region()
    landings, faces = [], []
    for i in range(fingers):
        x = i * PITCH * 1000
        diffusion.insert(kdb.Box(x - 200, -200, x + 1600, 1200))
        pads.insert(kdb.Box(x + 30, 290, x + 450, 710))
        landings += [
            LandingInput(
                "nfet_sd", "metal0", kdb.Box(x + 130, 390, x + 350, 610), 0.0484, co_ohm
            ),
            LandingInput(
                "metal0", "metal1", kdb.Box(x + 140, 400, x + 340, 600), 0.04, via_ohm
            ),
        ]
        faces.append(
            PortInput(f"d{i + 1}", (("nfet_sd", kdb.Box(x + 560, 0, x + 560, 1000)),))
        )
    rail.insert(kdb.Box(-1000, 300, (fingers - 1) * PITCH * 1000 + 2000, 700))
    west = PortInput("rail", (("metal1", kdb.Box(-1000, 300, -1000, 700)),), True, True)
    roles = [
        RoleInput("nfet_sd", 0.0, tuple(diffusion.each())),
        RoleInput("metal0", 0.09, tuple(pads.each())),
        RoleInput("metal1", 0.09, tuple(rail.each())),
    ]
    graph = build_resistance_graph(roles, [west, *faces], landings, 0.001)
    assert graph.status == "ok", graph.diagnostics
    ties = [("d1", f"d{i}") for i in range(2, count + 1)]
    return effective_resistance(graph, "rail", "d1", ties=ties)
