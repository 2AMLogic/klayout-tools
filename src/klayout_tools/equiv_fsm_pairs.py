"""The bits a map-based ``"yosys-sequential"`` start compares (issue #12421).

The start has to establish what stage 1's induction assumed.
``equiv_make -make_assert`` compares whole wires exactly, which asks for more
in two cases:

- ``equiv_make`` pairs an internal wire bit by bit and skips a bit that
  nothing drives on one side, for example where synthesis removed a tie cell
  whose output nothing reads.
- ``equiv_induct -undef`` accepts any gate value while the gold bit is ``x``.
  Synthesis picks a value for such a don't-care, and Yosys leaves the
  argument wires of an inlined Verilog function at ``x``.

An exported undriven bit is ``x`` too, and a gate ``x`` that stage 1 does pair
has to be compared. So :func:`pairing_lines` has Yosys pair the designs as
stage 1 does first, and :func:`compare_as_assumed` takes the skipped bits and
the paired wires from the log.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterator
from itertools import count
from typing import Any

from .equiv_fsm_encoding import _equiv_make_options

#: The module of the pairing run only for its log.
PAIRS = "klt_pairs"

_SKIPPED_RE = re.compile(
    r"^\s*Skipping signal bit (\S+)_(gold|gate) \[([0-9]+)\]: undriven on \2 side\.$",
    re.MULTILINE,
)
_PAIRED_RE = re.compile(r"^Presumably equivalent wires: (\S+)_gold \(", re.MULTILINE)

#: Cells that tell an ``x`` from a defined value.
_SEES_X = frozenset({"$eqx", "$nex", "$bweqx"})


def pairing_lines(
    module: str, blacklist_path: str | None, encfile: str | None
) -> list[str]:
    """Pair ``gold`` and ``gate`` as stage 1 does, for the log alone, then
    build ``module`` with an assertion per pair."""

    options = _equiv_make_options(blacklist_path, encfile)
    return [
        f"equiv_make{options} gold gate {PAIRS}",
        f"delete {PAIRS}",
        f"equiv_make -make_assert{options} gold gate {module}",
    ]


def _gate_or_gold_x(
    module: dict[str, Any], gold: list[Any], gate: list[Any], nets: Iterator[int]
) -> list[int]:
    """New nets that are ``gate``, but ``x`` while ``gold`` is ``x``."""

    is_x, either = ([next(nets) for _ in gold] for _ in range(2))
    for kind, output, inputs in (
        ("$bweqx", is_x, {"A": gold, "B": ["x"] * len(gold)}),
        ("$bwmux", either, {"A": gate, "B": gold, "S": is_x}),
    ):
        module["cells"][f"$klt_gold_x${output[0]}"] = {
            "hide_name": 1,
            "type": kind,
            "parameters": {"WIDTH": f"{len(gold):032b}"},
            "attributes": {},
            "port_directions": {**dict.fromkeys(inputs, "input"), "Y": "output"},
            "connections": {**inputs, "Y": output},
        }
    return either


def _clock_cone(cells: dict[str, Any]) -> set[Any]:
    """The gate nets that reach the clock of a gate flip-flop, through other
    flip-flops and latches too."""

    sources: dict[Any, list[Any]] = {}
    pending: list[Any] = []
    for name, cell in cells.items():
        if not name.endswith("_gate"):
            continue
        ports = cell["connections"]
        ways = cell["port_directions"]
        inputs = [bit for port in ports if ways[port] == "input" for bit in ports[port]]
        for port in ports:
            if ways[port] == "output":
                sources.update(dict.fromkeys(ports[port], inputs))
        if "Q" in ports:  # Elsewhere ``C`` is a data input, as on ``$_AOI3_``.
            pending += ports.get("CLK", ports.get("C", []))
    cone: set[Any] = set()
    while pending:
        bit = pending.pop()
        if bit not in cone:
            cone.add(bit)
            pending += sources.get(bit, [])
    return cone


def _comparisons(
    cells: dict[str, Any],
) -> dict[tuple[tuple[Any, ...], ...], list[dict[str, Any]]]:
    """``{(gold bits, gate bits): connections of each assertion on them}``.
    ``equiv_make`` suffixes the designs' own cells, so the others are its."""

    found: dict[tuple[tuple[Any, ...], ...], list[dict[str, Any]]] = {}
    for name, cell in cells.items():
        if cell["type"] == "$eqx" and not name.endswith(("_gold", "_gate")):
            ports = cell["connections"]
            found.setdefault((tuple(ports["A"]), tuple(ports["B"])), []).append(ports)
    return found


def compare_as_assumed(
    module: dict[str, Any], stdout: str, recoded: Collection[str]
) -> None:
    """Make the comparisons of ``module`` ask for what the induction assumed
    about each internal wire ``stdout`` reports as paired: nothing about a bit
    it reports as skipped, and nothing about any other bit while the gold is
    ``x``. An output port and a ``recoded`` register are compared exactly.

    Stage 1 makes the gate's readers of a paired net read the gold's ``x``. A
    proof with that ``x`` holds for the real value, unless the gate sees the
    ``x`` itself: through a cell of its own (``===``), or at a clock, where
    ``clk2fflogic`` detects the edge with an ``$eqx`` and an ``x`` is no edge.
    So every bit is compared exactly in the first case, and every bit that
    reaches a clock in the second. A constant gate bit is safe either way,
    because its readers hold the constant, not the net.
    """

    netnames = module["netnames"]
    sees_x = any(
        cell["type"] in _SEES_X and name.endswith("_gate")
        for name, cell in module["cells"].items()
    )
    clocks = _clock_cone(module["cells"])
    skipped: dict[str, set[int]] = {}
    for name, side, index in _SKIPPED_RE.findall(stdout):
        if netnames[f"{name}_{side}"]["bits"][int(index)] == "x":
            skipped.setdefault(name, set()).add(int(index))

    comparisons = _comparisons(module["cells"])
    bits = (bit for net in netnames.values() for bit in net["bits"])
    nets = count(1 + max((bit for bit in bits if isinstance(bit, int)), default=1))
    for name in dict.fromkeys(_PAIRED_RE.findall(stdout)):
        if name in recoded or name in module["ports"]:
            continue
        gold, gate = (
            netnames.get(f"{name}_{side}", {"bits": []})["bits"]
            for side in ("gold", "gate")
        )
        # An output port can alias this wire and have an equal comparison.
        # Changing one per wire leaves the port's in place.
        same = comparisons.get((tuple(gold), tuple(gate)))
        if not same:
            continue
        ports = same.pop()
        left, right = ports["A"], ports["B"]
        for index in skipped.get(name, ()):
            left[index] = right[index] = "0"
        loose = [
            index
            for index, bit in enumerate(left)
            if bit not in ("0", "1")
            and (right[index] in ("0", "1") or not (sees_x or right[index] in clocks))
        ]
        if loose:
            either = _gate_or_gold_x(
                module, [left[i] for i in loose], [right[i] for i in loose], nets
            )
            for index, net in zip(loose, either, strict=True):
                right[index] = net
