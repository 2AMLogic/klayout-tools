"""The bits a map-based ``"yosys-sequential"`` start compares (issue #12421).

The start has to establish what stage 1's induction assumed.
``equiv_make -make_assert`` compares whole wires, which asks for more in two
cases:

- ``equiv_make`` pairs an internal wire bit by bit and skips a bit that
  nothing drives on one side, for example where synthesis removed a tie cell
  whose output nothing reads.
- ``equiv_induct -undef`` accepts any gate value where the gold bit is ``x``,
  so it assumes nothing about a bit the gold ties to ``x``. Yosys leaves the
  argument wires of an inlined Verilog function that way.

An exported undriven bit is ``x`` too, and a gate ``x`` that stage 1 does pair
has to be compared. So :func:`pairing_lines` has Yosys pair the designs as
stage 1 does first, and :func:`drop_unassumed_bits` takes the skipped bits and
the paired wires from the log.
"""

from __future__ import annotations

import re
from collections.abc import Collection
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


def _gold_x_bits(
    module: dict[str, Any], stdout: str, recoded: Collection[str]
) -> dict[str, set[int]]:
    """``{internal wire: bits}`` that are ``x`` in the gold, whatever the gate
    has there.

    Stage 1 makes the gate's readers of a paired net read the gold's ``x``. A
    proof with that ``x`` holds for the real value, unless a gate cell sees the
    ``x`` itself (``===``): then the bit stays compared. A constant gate bit is
    safe either way, because its readers hold the constant, not the net.
    """

    sees_x = any(
        cell["type"] in _SEES_X and name.endswith("_gate")
        for name, cell in module["cells"].items()
    )
    found: dict[str, set[int]] = {}
    for name in set(_PAIRED_RE.findall(stdout)).difference(recoded, module["ports"]):
        gold, gate = (
            module["netnames"].get(f"{name}_{side}", {"bits": []})["bits"]
            for side in ("gold", "gate")
        )
        bits = {
            index
            for index, (left, right) in enumerate(zip(gold, gate, strict=False))
            if left == "x" and (right in ("0", "1") or not sees_x)
        }
        if bits:
            found[name] = bits
    return found


def drop_unassumed_bits(
    module: dict[str, Any], stdout: str, recoded: Collection[str]
) -> None:
    """Make the comparisons of ``module`` skip the internal bits the induction
    assumed nothing about: those ``stdout`` reports as unpaired, and those
    that are ``x`` in the gold (:func:`_gold_x_bits`).

    Every other bit of the same wire is still compared, and so are an output
    port and a ``recoded`` register as a whole.
    """

    unassumed = _gold_x_bits(module, stdout, recoded)
    for name, side, index in _SKIPPED_RE.findall(stdout):
        bit = int(index)
        undriven = module["netnames"][f"{name}_{side}"]["bits"][bit] == "x"
        if undriven and name not in recoded:
            unassumed.setdefault(name, set()).add(bit)

    # equiv_make suffixes the designs' own cells, so these are its assertions.
    comparisons: dict[tuple[tuple[Any, ...], ...], list[dict[str, Any]]] = {}
    for name, cell in module["cells"].items():
        if cell["type"] == "$eqx" and not name.endswith(("_gold", "_gate")):
            ports = cell["connections"]
            key = (tuple(ports["A"]), tuple(ports["B"]))
            comparisons.setdefault(key, []).append(ports)

    for name, bits in unassumed.items():
        gold, gate = (
            tuple(module["netnames"][f"{name}_{side}"]["bits"])
            for side in ("gold", "gate")
        )
        # An output port can alias this wire and have an equal comparison.
        # Changing one per skipped wire leaves the port's in place.
        if same := comparisons.get((gold, gate)):
            ports = same.pop()
            for port in ("A", "B"):
                ports[port] = [
                    "0" if index in bits else bit
                    for index, bit in enumerate(ports[port])
                ]
