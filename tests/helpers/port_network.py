"""Shared fixtures for ``klt extract --resistance-subcircuit`` (issue #10677).

The nodal oracle here is independent of the module under test: it reads the
*written* cards, solves each pair with every other port floating, and
compares the result with the JSON matrix the port report carries.
"""

from __future__ import annotations

import math

from klayout_tools.extract import run_extract
from test_extract_resistance_ports import M1, M1_LABEL, RAIL, VDD, _write

#: A second 10 x 1 um Metal1 rail, two micrometres above the first.
VSS = [(M1, (0, 2, 10, 3)), (M1_LABEL, "VSS", 5, 2.5)]
VSS_PORTS = [
    "name=lo,net=VSS,layer=metal0,edge=left",
    "name=hi,net=VSS,layer=metal0,edge=right",
]
#: A three-port series rail: 3 squares, a tied square, 5 squares. The outer
#: pair reads 9 squares (the tied square is removed), not 10.
CHAIN = [
    "name=m,net=VDD,layer=metal0,edge=left",
    "name=z,net=VDD,layer=metal0,box=3:0:4:1",
    "name=a,net=VDD,layer=metal0,edge=right",
]
#: A T: a 10 x 1 bar with a 1 x 3 stem, ports at the three arm ends. Every
#: pair is a distinct path, so the reduction is a full triangle. The stem
#: pairs read 0.765 ohm: the ideal 0.72 plus the ungraded junction (#10694).
TEE = (M1, (4.5, 1, 5.5, 4))
TEE_PORTS = [
    "name=l,net=VDD,layer=metal0,edge=left",
    "name=r,net=VDD,layer=metal0,edge=right",
    "name=t,net=VDD,layer=metal0,edge=top",
]
#: A box in empty space above the rail: it reaches none of VDD's metal.
LOST = "name=lost,net=VDD,layer=metal0,box=3:4:4:5"


def rail_layout(tmp_path) -> str:
    return _write(tmp_path / "rail.gds", [RAIL], [VDD])


def two_rails(tmp_path) -> str:
    return _write(tmp_path / "two.gds", [RAIL, VSS[0]], [VDD, VSS[1]])


def extract(path: str, ports, deck, output=None, **options):
    """``run_extract`` with the export requested at ``deck``."""
    return run_extract(
        path,
        "gf180mcu",
        output=str(output if output is not None else deck.with_name("cell.spice")),
        parasitics=True,
        resistance_graph=True,
        resistance_ports=ports,
        resistance_subcircuit=str(deck),
        **options,
    )


def graph_of(report, net="VDD") -> dict:
    (entry,) = [n for n in report["parasitics"]["nets"] if n["net"] == net]
    return entry["resistance_graph"]


def body(text: str) -> list[str]:
    """A deck without its comment header."""
    return [line for line in text.splitlines() if not line.startswith("*")]


def blocks(text: str) -> dict[str, tuple[list[str], list[tuple[str, str, float]]]]:
    """``{subcircuit: (pins, cards)}`` as a deck writes them, a card being
    ``(a, b, ohm)``."""
    found: dict[str, tuple[list[str], list[tuple[str, str, float]]]] = {}
    current = None
    for line in body(text):
        words = line.split()
        if words[0] == ".SUBCKT":
            current = words[1]
            found[current] = (words[2:], [])
        elif words[0] != ".ENDS":
            found[current][1].append((words[1], words[2], float(words[3])))
    return found


def cards(text: str, name: str = "VDD_RAIL") -> list[tuple[str, str, float]]:
    """The resistor cards of subcircuit ``name`` in a written deck."""
    return blocks(text)[name][1]


def _nodes(cards, pins) -> dict[str, int]:
    """``{pin: node}`` after every 0 ohm card is collapsed into one node."""
    root = {pin: pin for pin in pins}

    def find(pin: str) -> str:
        while root[pin] != pin:
            pin = root[pin]
        return pin

    for a, b, ohm in cards:
        if ohm == 0:
            root[find(a)] = find(b)
    names = sorted({find(pin) for pin in pins})
    return {pin: names.index(find(pin)) for pin in pins}


def _laplacian(cards, node) -> list[list[float]]:
    n = 1 + max(node.values(), default=-1)
    laplacian = [[0.0] * n for _ in range(n)]
    for a, b, ohm in cards:
        if ohm:
            i, j, g = node[a], node[b], 1.0 / ohm
            laplacian[i][i] += g
            laplacian[j][j] += g
            laplacian[i][j] -= g
            laplacian[j][i] -= g
    return laplacian


def _inject(laplacian, i: int) -> list[float]:
    """Node voltages for 1 A into node ``i``, node 0 the reference."""
    n = len(laplacian)
    m = n - 1
    a = [row[1:] for row in laplacian[1:]]
    x = [1.0 if k == i else 0.0 for k in range(1, n)]
    for col in range(m):
        piv = max(range(col, m), key=lambda r: abs(a[r][col]))
        a[col], a[piv] = a[piv], a[col]
        x[col], x[piv] = x[piv], x[col]
        pivot = a[col][col]
        a[col] = [v / pivot for v in a[col]]
        x[col] /= pivot
        for r in range(m):
            if r != col and a[r][col]:
                factor = a[r][col]
                a[r] = [v - factor * w for v, w in zip(a[r], a[col], strict=True)]
                x[r] -= factor * x[col]
    return [0.0, *x]


def solve(cards, pins) -> dict[tuple[str, str], float]:
    """Effective resistance between every pair of ``pins`` read off ``cards``,
    every other pin floating; a 0 ohm card is a short."""
    node = _nodes(cards, pins)
    laplacian = _laplacian(cards, node)
    voltages = {i: _inject(laplacian, i) for i in range(1, len(laplacian))}
    zero = [0.0] * len(laplacian)
    return {
        (p, q): (
            0.0
            if node[p] == node[q]
            else math.fsum(
                (
                    voltages.get(node[p], zero)[node[p]],
                    voltages.get(node[q], zero)[node[q]],
                    -voltages.get(node[p], zero)[node[q]],
                    -voltages.get(node[q], zero)[node[p]],
                )
            )
        )
        for p in pins
        for q in pins
    }


def reproduces(cards, graph) -> bool:
    """Whether ``cards`` read every JSON pair back within 1e-6."""
    names, matrix = graph["terminals"], graph["pair_resistance_ohm"]
    solved = solve(cards, names)
    return all(
        math.isclose(solved[(a, b)], matrix[i][j], rel_tol=1e-6)
        for i, a in enumerate(names)
        for j, b in enumerate(names)
    )
