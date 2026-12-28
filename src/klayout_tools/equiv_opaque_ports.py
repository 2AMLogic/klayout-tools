"""Comparing the port declarations the two sides of a ``klt equiv`` opaque cut
elaborate (issue #10869): names, direction, width, signedness and numbering.
"""

from __future__ import annotations

from typing import Any

from .equiv_errors import EquivError
from .equiv_opaque_parameters import CUT_FIELD

#: ``{port: (direction, width)}``.
Shapes = dict[str, tuple[str, int]]
#: ``((port, start offset, ascending), ...)``.
Indices = tuple[tuple[str, int, bool], ...]


def port_shapes(ports: dict[str, Any]) -> Shapes:
    return {
        name: (port["direction"], len(port["bits"])) for name, port in ports.items()
    }


def port_indices(ports: dict[str, Any]) -> Indices:
    return tuple(
        (name, int(port.get("offset", 0)), bool(port.get("upto", 0)))
        for name, port in sorted(ports.items())
    )


def signed_ports(ports: dict[str, Any]) -> frozenset[str]:
    return frozenset(name for name, port in ports.items() if port.get("signed"))


def match_ports(where: str, gold: Shapes, gate: Shapes) -> None:
    for name in sorted(gold.keys() | gate.keys()):
        if name not in gold or name not in gate:
            present, absent = ("gate", "gold") if name in gate else ("gold", "gate")
            raise EquivError(
                f"{where}: {present} declares port '{name}', which {absent} does not"
            )
        difference = _port_difference(name, gold[name], gate[name])
        if difference:
            raise EquivError(f"{where}: {difference}")


def match_signedness(where: str, gold: frozenset[str], gate: frozenset[str]) -> None:
    """A port narrower than its connection is extended by its signedness at the
    instance boundary, so one macro cannot be declared both ways."""
    if differing := sorted(gold ^ gate):
        name = differing[0]
        signed, unsigned = ("gold", "gate") if name in gold else ("gate", "gold")
        raise EquivError(
            f"{where}: port '{name}' is signed on {signed} but unsigned on "
            f"{unsigned}, which changes how it is extended at the instance. "
            "Declare it the same way on both sides"
        )


def match_indices(instance: str, *layouts: tuple[Indices, Indices]) -> None:
    """Refuse equal-width ports whose bits are numbered differently: pins are
    paired by position, and a macro names them by index."""
    for gold_layout, gate_layout in layouts:
        for gold_port, gate_port in zip(gold_layout, gate_layout, strict=True):
            if gold_port != gate_port:
                raise EquivError(
                    f"{CUT_FIELD} '{instance}': port '{gold_port[0]}' numbers its "
                    f"bits differently -- {_shown_index(gold_port)} on gold but "
                    f"{_shown_index(gate_port)} on gate. Declare the same range "
                    "on both sides"
                )


def _shown_index(port: tuple[str, int, bool]) -> str:
    _, offset, ascending = port
    return f"{'ascending' if ascending else 'descending'} from offset {offset}"


def _port_difference(
    name: str, gold: tuple[str, int], gate: tuple[str, int]
) -> str | None:
    """Why the two sides' port ``name`` disagrees -- direction or width -- or
    ``None`` when they match."""
    (gold_direction, gold_width), (gate_direction, gate_width) = gold, gate
    if gold_direction != gate_direction:
        return (
            f"port '{name}' is {_article(gold_direction)} on gold but "
            f"{_article(gate_direction)} on gate"
        )
    if gold_width != gate_width:
        plural = "" if gold_width == 1 else "s"
        return (
            f"port '{name}' is {gold_width} bit{plural} wide on gold but "
            f"{gate_width} on gate"
        )
    return None


def _article(direction: str) -> str:
    """``"an input"`` / ``"an output"`` for the direction-mismatch message."""
    return f"an {direction}" if direction[0] in "aeiou" else f"a {direction}"
