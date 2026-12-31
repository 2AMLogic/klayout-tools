"""The comparison circuits of the ``"yosys-sequential"`` engine's
register-transition correspondence proof (issue #8185).

:func:`build_miter` merges the two exported modules into one combinational
Yosys JSON module: every flip-flop is removed, each register pair's Q net
becomes one shared module *input*, each primary input is shared, and every
primary output bit and every flip-flop input bit of each pair becomes one
``$eqx`` (case equality) feeding an ``$assert``. The result is the exact
circuit ``sat`` is asked about, kept on disk for audit. A pair of two types
is one bit stored inverted (issue #12065): gate's Q is the complement of the
shared input, and gate's D is compared with the complement of gold's. For
a reduced set/reset cell, R compares when the surviving control asserts.

:func:`build_duplicate_proof` is what lets a pair be N-to-1 (issue #11227):
one side alone, every flip-flop removed and every state bit a free input of
its own, with each member of a group of same-named flip-flops having its
input ports asserted equal to the group's first member's. Only a group this
proves is recorded in :class:`Sharing` and so counts as one state bit.

Bit identities: in a Yosys JSON export an alias (``assign a = b``) *is* a
shared bit id, so "these two nets are the same net" is expressed by giving
them one id. Gold ids are kept as they are, gate ids are shifted above the
highest gold id, and sharing is a gate-id -> gold-id alias table applied to
every connection.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from .equiv_transition_inversion import not_cell

#: The comparison module's name.
MODULE = "equiv_transition"

#: The duplicate-proof circuit's module name.
DUPLICATE_MODULE = "equiv_transition_duplicates"
_CMP_PREFIX = "klt_cmp."

#: State this proof models: ``simplemap``'s one-bit flip-flops and a latch's
#: stored value (issue #12095, ``equiv_transition_latch``), both "flip-flop" here.
LATCH_TYPE = "$_DLATCH_"
FF_TYPE_RE = re.compile(r"^\$_(?:DFF|SDFF|ALDFF|DLATCH_$)")

_EQX_PARAMETERS = {
    "A_SIGNED": "0" * 32,
    "A_WIDTH": "0" * 31 + "1",
    "B_SIGNED": "0" * 32,
    "B_WIDTH": "0" * 31 + "1",
    "Y_WIDTH": "0" * 31 + "1",
}


@dataclass(frozen=True)
class Register:
    """One one-bit flip-flop: its cell name, type, Q bit id, the single bit
    (or constant) on every input port, and the stable ``(name, index)``
    aliases of its Q net. ``stated_as`` is the flip-flop's own name when
    ``request.register_map`` pairs it, ``keys`` then being its mate's."""

    cell: str
    type: str
    q: int
    inputs: dict[str, Any]
    keys: frozenset[tuple[str, int]]
    stated_as: str = ""
    #: Original DFFSR pin proven inactive, when compared as a single-control FF.
    inactive_control: str = ""
    #: Read the surviving input R complemented to match the effective type.
    invert_reset: bool = False

    @property
    def label(self) -> str:
        """``stated_as``, else the first stable name, else the cell name."""

        key = min(self.keys, default=None)
        named = self.cell if key is None else f"{key[0]}[{key[1]}]"
        return self.stated_as or named


@dataclass(frozen=True)
class StateBit:
    """One state bit of one side: a flip-flop, or the flip-flops a duplicate
    proof showed to be the same register (issue #11227). The first member
    is the representative -- the one whose inputs the comparison circuit
    asserts; every member has its type, input ports and ``init`` value."""

    members: tuple[Register, ...]

    @property
    def representative(self) -> Register:
        return self.members[0]

    @property
    def q(self) -> int:
        return self.representative.q

    @property
    def type(self) -> str:
        return self.representative.type

    @property
    def inputs(self) -> dict[str, Any]:
        return self.representative.inputs

    @property
    def keys(self) -> frozenset[tuple[str, int]]:
        return frozenset().union(*(member.keys for member in self.members))


class Sharing:
    """Which flip-flops of each side are one state bit (issue #11227): a
    union-find over ``(side, Q bit id)`` that grows only by proof. A fresh
    one holds every flip-flop apart, so the register map is one-to-one."""

    def __init__(self) -> None:
        self._root: dict[tuple[str, int], tuple[str, int]] = {}

    def find(self, side: str, bit: int) -> tuple[str, int]:
        """The member of ``bit``'s class that stands for it."""

        node = root = (side, bit)
        while self._root.get(root, root) != root:
            root = self._root[root]
        while self._root.get(node, node) != node:
            self._root[node], node = root, self._root[node]
        return root

    def merge(self, side: str, bits: Iterable[int]) -> bool:
        """Make the flip-flops whose Q nets are ``bits`` one class, under
        the smallest Q bit id; ``True`` unless they already were."""

        roots = {self.find(side, bit) for bit in bits}
        first = min(roots)
        for root in roots:
            self._root[root] = first
        return len(roots) > 1


@dataclass(frozen=True)
class DuplicateGroup:
    """The flip-flops of one side that share their stable names with one
    counterpart group and would be one state bit if proven the same
    register (issue #11227): one member per state bit so far, under the
    label the pair would take."""

    members: tuple[Register, ...]
    label: str


@dataclass(frozen=True)
class Comparison:
    """One asserted case-equality: ``label`` names what is compared and
    ``wire`` is the public 1-bit wire the solver's model reports.
    ``left``/``right`` are the compared bits: gold's and gate's in a
    comparison circuit, the first member's and another member's in a
    duplicate-proof circuit."""

    label: str
    wire: str
    left: Any
    right: Any


def _max_bit(module: dict[str, Any]) -> int:
    bits = [bit for info in module["netnames"].values() for bit in info["bits"]]
    for cell in module["cells"].values():
        bits += [bit for port in cell["connections"].values() for bit in port]
    return max((bit for bit in bits if isinstance(bit, int)), default=-1)


def _is_flip_flop(cell: dict[str, Any]) -> bool:
    return bool(FF_TYPE_RE.match(cell["type"]))


def _combinational(
    module: dict[str, Any], conv: Callable[[list[Any]], list[Any]], prefix: str = ""
) -> dict[str, Any]:
    """``module``'s cells with every flip-flop and ``$scopeinfo`` dropped,
    every connection through ``conv``, named under ``prefix``."""

    return {
        prefix + name: {
            **cell,
            "connections": {
                port: conv(bits) for port, bits in cell["connections"].items()
            },
        }
        for name, cell in module["cells"].items()
        if cell["type"] != "$scopeinfo" and not _is_flip_flop(cell)
    }


def _through(alias: dict[int, int]) -> Callable[[list[Any]], list[Any]]:
    """A connection converter that follows ``alias`` to the net each bit is
    the same as."""

    def conv(bits: list[Any]) -> list[Any]:
        moved: list[Any] = []
        for bit in bits:
            while bit in alias:
                bit = alias[bit]
            moved.append(bit)
        return moved

    return conv


def _state_aliases(
    module: dict[str, Any], side: str, sharing: Sharing
) -> tuple[dict[int, int], list[int]]:
    """``({Q bit: the Q bit it is shared with}, [Q bits])`` over ``module``'s
    flip-flops: every member of a class ``sharing`` holds together aliased
    to the class's Q bit, and each class's Q bit once, in first-seen order."""

    alias: dict[int, int] = {}
    classes: dict[int, None] = {}  # insertion-ordered set
    for cell in module["cells"].values():
        if _is_flip_flop(cell):
            q = cell["connections"]["Q"][0]
            root = sharing.find(side, q)[1]
            if root != q:
                alias[q] = root
            classes[root] = None
    return alias, list(classes)


def _assert_equal(
    cells: dict[str, Any],
    netnames: dict[str, Any],
    label: str,
    left: list[Any],
    right: list[Any],
    output: int,
) -> Comparison:
    """Add to ``cells`` the case-equality of the one-bit ``left`` and
    ``right`` and the assertion that it holds, and to ``netnames`` the
    comparison's output -- the one public internal wire, so a found model's
    ``-show-public`` table names exactly the bits that differ."""

    cells[f"klt_eqx.{label}"] = {
        "hide_name": 0,
        "type": "$eqx",
        "parameters": _EQX_PARAMETERS,
        "port_directions": {"A": "input", "B": "input", "Y": "output"},
        "connections": {"A": left, "B": right, "Y": [output]},
    }
    cells[f"klt_assert.{label}"] = {
        "hide_name": 0,
        "type": "$assert",
        "parameters": {},
        "port_directions": {"A": "input", "EN": "input"},
        "connections": {"A": [output], "EN": ["1"]},
    }
    netnames[_CMP_PREFIX + label] = {"hide_name": 0, "bits": [output]}
    return Comparison(label, _CMP_PREFIX + label, left[0], right[0])


def _name_unused(cells: dict[str, Any], netnames: dict[str, Any]) -> None:
    used = {
        bit
        for cell in cells.values()
        for bits in cell["connections"].values()
        for bit in bits
        if isinstance(bit, int)
    }
    for bit in sorted(used):
        netnames.setdefault(f"$klt_n{bit}", {"hide_name": 1, "bits": [bit]})


class _Miter:
    """Builds the comparison module step by step; ``comparisons`` records
    every assertion's human label beside the public wire the solver's model
    reports."""

    def __init__(
        self,
        gold: dict[str, Any],
        gate: dict[str, Any],
        pairs: list[tuple[StateBit, StateBit, str]],
    ) -> None:
        self._gold = gold
        self._gate = gate
        self._pairs = pairs
        self._offset = _max_bit(gold) + 1
        self._next = self._offset + _max_bit(gate) + 1
        self._alias: dict[int, int] = {}
        self.ports: dict[str, Any] = {}
        self.cells: dict[str, Any] = {}
        self.netnames: dict[str, Any] = {}
        self.comparisons: list[Comparison] = []

    def _canon(self, bit: int) -> int:
        while bit in self._alias:
            bit = self._alias[bit]
        return bit

    def _link(self, gold_bit: int, gate_bit: int) -> None:
        """Make the gate net ``gate_bit`` the same net as ``gold_bit``."""

        self._alias[self._canon(gate_bit + self._offset)] = self._canon(gold_bit)

    def _conv(self, bits: list[Any], side: str) -> list[Any]:
        moved: list[Any] = []
        for bit in bits:
            if isinstance(bit, int):
                bit = (
                    self._canon(bit + self._offset)
                    if side == "gate"
                    else self._canon(bit)
                )
            moved.append(bit)
        return moved

    def _share_inputs(self) -> None:
        for name, info in self._gold["ports"].items():
            if info["direction"] == "input":
                mates = self._gate["ports"][name]["bits"]
                for gold_bit, gate_bit in zip(info["bits"], mates, strict=True):
                    self._link(gold_bit, gate_bit)
                self.ports[f"in_{name}"] = {
                    "direction": "input",
                    "bits": self._conv(info["bits"], "gold"),
                }

    def _share_state(self) -> None:
        """One shared input per pair: the flip-flops are gone, so the Q net
        is free and the proof quantifies over every value of it. Every
        flip-flop of a state bit is that net, so members a duplicate proof
        joined (issue #11227) read the same value on both sides -- or its
        complement, for a gate side stored inverted (issue #12065)."""

        for index, (left, right, _) in enumerate(self._pairs):
            for state_bit, side in ((left, "gold"), (right, "gate")):
                for member in state_bit.members:
                    bit = member.q + self._offset if side == "gate" else member.q
                    if side == "gate" and left.type != right.type:
                        inverter = not_cell(self._canon(left.q), bit)
                        self.cells[f"klt_not.{bit}"] = inverter
                    elif self._canon(bit) != self._canon(left.q):
                        self._alias[self._canon(bit)] = self._canon(left.q)
            self.ports[f"state_{index}"] = {
                "direction": "input",
                "bits": [self._canon(left.q)],
            }

    def _emit(self, module: dict[str, Any], side: str) -> None:
        self.cells.update(
            _combinational(module, lambda bits: self._conv(bits, side), f"{side}.")
        )

    def _compare(
        self, label: str, gold_bit: Any, gate_bit: Any, inverted: bool = False
    ) -> None:
        left, right = self._conv([gold_bit], "gold"), self._conv([gate_bit], "gate")
        if inverted:
            self.cells[f"klt_not.{self._next}"] = not_cell(left[0], self._next)
            left, self._next = [self._next], self._next + 1
        comparison = _assert_equal(
            self.cells, self.netnames, label, left, right, self._next
        )
        self._next += 1
        self.comparisons.append(comparison)

    def _compare_outputs(self) -> None:
        for name, info in self._gold["ports"].items():
            if info["direction"] == "output":
                mates = self._gate["ports"][name]["bits"]
                for index, (gold_bit, gate_bit) in enumerate(
                    zip(info["bits"], mates, strict=True)
                ):
                    self._compare(f"out.{name}[{index}]", gold_bit, gate_bit)

    def build(self) -> tuple[dict[str, Any], list[Comparison]]:
        self._share_inputs()
        self._share_state()
        self._emit(self._gold, "gold")
        self._emit(self._gate, "gate")
        self._compare_outputs()
        for left, right, label in self._pairs:
            invert_reset = (
                left.representative.invert_reset != right.representative.invert_reset
            )
            for port in sorted(left.inputs):
                self._compare(
                    f"reg.{label}.{port}",
                    left.inputs[port],
                    right.inputs[port],
                    inverted=(port == "D" and left.type != right.type)
                    or (port == "R" and invert_reset),
                )
        _name_unused(self.cells, self.netnames)
        module = {
            "ports": self.ports,
            "cells": self.cells,
            "netnames": self.netnames,
        }
        return {MODULE: module}, self.comparisons


def build_miter(
    gold: dict[str, Any],
    gate: dict[str, Any],
    pairs: list[tuple[StateBit, StateBit, str]],
) -> tuple[dict[str, Any], list[Comparison]]:
    """The ``{"<module>": {...}}`` JSON to write and the comparisons it
    asserts, in assertion order."""

    return _Miter(gold, gate, pairs).build()


def _duplicate_assertions(
    cells: dict[str, Any],
    netnames: dict[str, Any],
    conv: Callable[[list[Any]], list[Any]],
    candidates: list[DuplicateGroup],
    output: int,
) -> dict[str, tuple[str, str]]:
    """Assert, for every candidate group, each member's every input port
    equal to the first member's. Index comparison wires by their exact
    name so a failed assertion identifies its group and port."""

    owners: dict[str, tuple[str, str]] = {}
    for group in candidates:
        first, *others = group.members
        for index, member in enumerate(others, 1):
            for port in sorted(first.inputs):
                comparison = _assert_equal(
                    cells,
                    netnames,
                    f"dup.{group.label}.{index}.{port}",
                    conv([first.inputs[port]]),
                    conv([member.inputs[port]]),
                    output,
                )
                owners[comparison.wire] = (group.label, port)
                output += 1
    return owners


def build_duplicate_proof(
    module: dict[str, Any],
    side: str,
    sharing: Sharing,
    candidates: list[DuplicateGroup],
) -> tuple[dict[str, Any], dict[str, tuple[str, str]]]:
    """The ``{"<module>": {...}}`` JSON of ``side``'s duplicate-proof circuit
    and its comparison wire to (group label, port) index: every candidate
    group of the side at once, so one ``sat`` run proves them all when it
    can (issue #11227).

    Every flip-flop of ``module`` is removed and every state bit -- a
    flip-flop on its own, or a class ``sharing`` already holds together --
    is one free module *input* beside the primary inputs, so the members of
    a candidate start from states free and independent of each other's.
    Each member after the first has every input port asserted equal to the
    first member's, under ``dup.<group label>.<member>.<PORT>``.
    """

    alias, classes = _state_aliases(module, side, sharing)
    conv = _through(alias)
    cells = _combinational(module, conv)
    ports: dict[str, Any] = {
        f"in_{name}": {"direction": "input", "bits": conv(info["bits"])}
        for name, info in module["ports"].items()
        if info["direction"] == "input"
    }
    ports.update(
        (f"state_{index}", {"direction": "input", "bits": [root]})
        for index, root in enumerate(classes)
    )
    netnames: dict[str, Any] = {}
    owners = _duplicate_assertions(
        cells, netnames, conv, candidates, _max_bit(module) + 1
    )
    _name_unused(cells, netnames)
    circuit = {"ports": ports, "cells": cells, "netnames": netnames}
    return {DUPLICATE_MODULE: circuit}, owners


def compared_output_ports(miter_path: str | None) -> dict[str, int] | None:
    """``{port: width}`` of the primary outputs the comparison circuit written
    at ``miter_path`` asserts equal, or ``None`` when it cannot be read."""
    try:
        with open(miter_path or "", encoding="utf-8") as handle:
            netnames = json.load(handle)["modules"][MODULE]["netnames"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    output = re.compile(rf"^{re.escape(_CMP_PREFIX)}out\.(.+)\[\d+\]$")
    widths: dict[str, int] = {}
    for match in filter(None, map(output.match, netnames)):
        name = match.group(1).removeprefix("\\")
        widths[name] = widths.get(name, 0) + 1
    return widths
