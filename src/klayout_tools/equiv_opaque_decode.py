"""Cell semantics the ``klt equiv`` opaque cut's analysis needs (issue #10869).

Two questions about the elaborated, unoptimized design: can a multiplexer's
selects produce an unknown (:func:`mux_defined`), and can a cell turn a
released or unknown value into a result no 0 or 1 would give
(:func:`deciding_ports`).
"""

from __future__ import annotations

import re
from itertools import combinations
from typing import Any

#: Flip-flops and latches, coarse (``$dff``) and gate level (``$_DFF_PN0_``).
_REGISTER_RE = re.compile(
    r"^\$(?:(?:ff|dffe?|adffe?|aldffe?|sdffe?|sdffce|dffsre?|dlatch|adlatch"
    r"|dlatchsr|sr)$"
    r"|_(?:FF|DFFE?|SDFFE?|SDFFCE|ALDFFE?|DFFSRE?|DLATCH|DLATCHSR|SR)_"
    r"(?:[NP01]+_)?$)"
)

_CASE_EQUALITY = ("$eqx", "$nex", "$bweqx")
_MEMORY_DECISIONS = (
    "WR_ADDR",
    "WR_EN",
    "WR_CLK",
    "RD_CLK",
    "RD_EN",
    "RD_ARST",
    "RD_SRST",
)

#: The bit values under which a select is set: ``{source bit: "0" or "1"}``.
_Cube = dict[Any, str]


def is_register(kind: str) -> bool:
    return _REGISTER_RE.match(kind) is not None


def deciding_ports(name: str, cell: dict[str, Any]) -> tuple[str, tuple[str, ...]]:
    """``(description, input ports)`` of a cell on which simulation does not
    merely propagate an unknown. ``===`` answers it with a defined bit, an
    ``if``/``case`` takes a branch, a write is ignored, and a clock or reset
    sees an edge or a level. Logic, arithmetic and ``?:`` have no such port.
    """
    kind = str(cell.get("type"))
    if kind in _CASE_EQUALITY:
        return "a case equality ('===' / '!==')", ("A", "B")
    if kind in ("$mux", "$pmux") and "$procmux$" in name:
        return "a procedural 'if' or 'case' condition", ("S",)
    if kind == "$shift":
        return "a variable bit-write index", ("B",)
    if kind == "$mem_v2":
        return "a memory write or control", _MEMORY_DECISIONS
    if is_register(kind):
        ports = cell.get("port_directions", {})
        return "a flip-flop or latch control", tuple(
            port
            for port, direction in ports.items()
            if direction == "input" and port not in ("D", "AD")
        )
    return "", ()


def mux_defined(
    selects: list[Any], decoders: dict[Any, tuple[str, list[Any], list[Any]]]
) -> tuple[bool, bool]:
    """``(one_hot, exhaustive)`` for a mux's select bits: no two can be set at
    once, and one is always set (so the default input is never selected).
    ``decoders`` maps a bit to the ``(type, A, B)`` of the compare driving it;
    any other bit counts as a free variable, which can only lose a proof.
    """
    cubes = [_cubes(bit, decoders, set()) for bit in selects]
    one_hot = all(
        any(second.get(bit, value) != value for bit, value in first.items())
        for left, right in combinations(cubes, 2)
        for first in left
        for second in right
    )
    every = [cube for group in cubes for cube in group]
    # Too many bits to cover is a lost proof, not a deep recursion.
    narrow = len({bit for cube in every for bit in cube}) <= 64
    return one_hot, narrow and _covers(every)


def _cubes(
    bit: Any,
    decoders: dict[Any, tuple[str, list[Any], list[Any]]],
    seen: set[Any],
) -> list[_Cube]:
    """The assignments under which ``bit`` is 1 (none for constant 0)."""
    if bit == "0":
        return []
    if bit == "1":
        return [{}]
    kind, a, b = decoders.get(bit, ("", [], []))
    if bit in seen:
        kind = ""
    seen.add(bit)
    if kind in ("$eq", "$eqx"):
        compared = _compare_cubes(a, b)
        if compared is not None:
            return compared
    elif kind == "$logic_not":
        return [] if "1" in a else [{source: "0" for source in a if source != "0"}]
    elif kind in ("$reduce_or", "$reduce_bool", "$logic_or"):
        return [cube for source in a + b for cube in _cubes(source, decoders, seen)]
    return [{bit: "1"}]


def _compare_cubes(a: list[Any], b: list[Any]) -> list[_Cube] | None:
    """The cubes of ``a == b`` when one side of every bit pair is a constant
    0 or 1, else ``None``."""
    if len(a) != len(b):
        return None
    cube: _Cube = {}
    for left, right in zip(a, b, strict=True):
        if left in ("0", "1"):
            left, right = right, left
        if right not in ("0", "1"):
            return None
        if left in ("0", "1"):
            if left != right:
                return []
        elif cube.setdefault(left, right) != right:
            return []
    return [cube]


def _covers(cubes: list[_Cube]) -> bool:
    """Whether every assignment of the cubes' bits lies in one of them."""
    if any(not cube for cube in cubes):
        return True
    if not cubes:
        return False
    split = next(iter(cubes[0]))
    return all(
        _covers(
            [
                {bit: bound for bit, bound in cube.items() if bit != split}
                for cube in cubes
                if cube.get(split, value) == value
            ]
        )
        for value in ("0", "1")
    )
