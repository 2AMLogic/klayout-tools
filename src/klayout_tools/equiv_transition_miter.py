"""The comparison circuit of the ``"yosys-sequential"`` engine's
register-transition correspondence proof (issue #8185).

:func:`build_miter` merges the two exported modules into one combinational
Yosys JSON module: every flip-flop is removed, each register pair's Q net
becomes one shared module *input*, each primary input is shared, and every
primary output bit and every flip-flop input bit of each pair becomes one
``$eqx`` (case equality) feeding an ``$assert``. The result is the exact
circuit ``sat`` is asked about, kept on disk for audit.

Bit identities: in a Yosys JSON export an alias (``assign a = b``) *is* a
shared bit id, so "these two nets are the same net" is expressed by giving
them one id. Gold ids are kept as they are, gate ids are shifted above the
highest gold id, and sharing is a gate-id -> gold-id alias table applied to
every connection.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, NamedTuple

#: The comparison module's name.
MODULE = "equiv_transition"
_CMP_PREFIX = "klt_cmp."

#: One-bit edge-triggered flip-flops ``simplemap`` emits (``$dff``/``$dffe``/
#: ``$dffsr``/``$dffsre``/``$adff``/``$adffe``/``$aldff``/``$aldffe``/``$sdff``/
#: ``$sdffe``/``$sdffce``): the only state this proof models.
FF_TYPE_RE = re.compile(r"^\$_(?:DFF|SDFF|ALDFF)")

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
    aliases of its Q net."""

    cell: str
    type: str
    q: int
    inputs: dict[str, Any]
    keys: frozenset[tuple[str, int]]


@dataclass(frozen=True)
class Comparison:
    """One asserted case-equality: ``label`` names what is compared and
    ``wire`` is the public 1-bit wire the solver's model reports."""

    label: str
    wire: str
    gold: Any
    gate: Any


class Plan(NamedTuple):
    """What an established register map hands the proof: the gold and gate
    modules, the ``(gold register, gate register, label)`` pairs, and whether
    the pairs were matched through stable names with ``/`` read as ``.``
    (issue #11218), which the report then records."""

    gold: dict[str, Any]
    gate: dict[str, Any]
    pairs: list[tuple[Register, Register, str]]
    separator_normalised: bool = False


def _max_bit(module: dict[str, Any]) -> int:
    bits = [bit for info in module["netnames"].values() for bit in info["bits"]]
    for cell in module["cells"].values():
        bits += [bit for port in cell["connections"].values() for bit in port]
    return max((bit for bit in bits if isinstance(bit, int)), default=-1)


class _Miter:
    """Builds the comparison module step by step; ``comparisons`` records
    every assertion's human label beside the public wire the solver's model
    reports."""

    def __init__(
        self,
        gold: dict[str, Any],
        gate: dict[str, Any],
        pairs: list[tuple[Register, Register, str]],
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
        """One shared input per register pair: the flip-flops are gone, so
        the Q net is free and the proof quantifies over every value of it."""

        for index, (left, right, _) in enumerate(self._pairs):
            self._link(left.q, right.q)
            self.ports[f"state_{index}"] = {
                "direction": "input",
                "bits": [self._canon(left.q)],
            }

    def _emit(self, module: dict[str, Any], side: str) -> None:
        for name, cell in module["cells"].items():
            if cell["type"] != "$scopeinfo" and not FF_TYPE_RE.match(cell["type"]):
                moved = {
                    port: self._conv(bits, side)
                    for port, bits in cell["connections"].items()
                }
                self.cells[f"{side}.{name}"] = {**cell, "connections": moved}

    def _compare(self, label: str, gold_bit: Any, gate_bit: Any) -> None:
        output = self._next
        self._next += 1
        self.cells[f"klt_eqx.{label}"] = {
            "hide_name": 0,
            "type": "$eqx",
            "parameters": _EQX_PARAMETERS,
            "port_directions": {"A": "input", "B": "input", "Y": "output"},
            "connections": {
                "A": self._conv([gold_bit], "gold"),
                "B": self._conv([gate_bit], "gate"),
                "Y": [output],
            },
        }
        self.cells[f"klt_assert.{label}"] = {
            "hide_name": 0,
            "type": "$assert",
            "parameters": {},
            "port_directions": {"A": "input", "EN": "input"},
            "connections": {"A": [output], "EN": ["1"]},
        }
        # The comparison's output is the one public internal wire: a found
        # model's `-show-public` table then names exactly the bits that differ.
        self.netnames[_CMP_PREFIX + label] = {"hide_name": 0, "bits": [output]}
        self.comparisons.append(
            Comparison(label, _CMP_PREFIX + label, gold_bit, gate_bit)
        )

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
            for port in sorted(left.inputs):
                self._compare(
                    f"reg.{label}.{port}", left.inputs[port], right.inputs[port]
                )
        used = {
            bit
            for cell in self.cells.values()
            for bits in cell["connections"].values()
            for bit in bits
            if isinstance(bit, int)
        }
        for bit in sorted(used):
            self.netnames.setdefault(f"$klt_n{bit}", {"hide_name": 1, "bits": [bit]})
        module = {
            "ports": self.ports,
            "cells": self.cells,
            "netnames": self.netnames,
        }
        return {MODULE: module}, self.comparisons


def build_miter(
    gold: dict[str, Any],
    gate: dict[str, Any],
    pairs: list[tuple[Register, Register, str]],
) -> tuple[dict[str, Any], list[Comparison]]:
    """The ``{"<module>": {...}}`` JSON to write and the comparisons it
    asserts, in assertion order."""

    return _Miter(gold, gate, pairs).build()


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
