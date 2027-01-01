"""The bits a map-based ``"yosys-sequential"`` start compares (issue #12421).

Stage 1's ``equiv_make`` pairs an internal wire bit by bit and skips a bit
that nothing drives on one side, for example where synthesis removed a tie
cell whose output nothing reads. ``equiv_make -make_assert`` compares the
whole wire instead, so the start would be asked for an equality that the
induction never assumed.

An exported undriven bit is ``x``, like a bit the source sets to ``x``, and
stage 1 does pair the second kind. So :func:`pairing_lines` has Yosys pair the
designs as stage 1 does first, and :func:`drop_unpaired_bits` takes the
skipped bits from that log.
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


def drop_unpaired_bits(
    module: dict[str, Any], stdout: str, recoded: Collection[str]
) -> None:
    """Make the comparisons of ``module`` skip the bits that ``stdout`` reports
    as unpaired.

    Every other bit of the same wire is still compared. Output ports are never
    skipped by ``equiv_make``, and a ``recoded`` register is compared whole.
    """

    unpaired: dict[str, set[int]] = {}
    for name, side, index in _SKIPPED_RE.findall(stdout):
        bit = int(index)
        undriven = module["netnames"][f"{name}_{side}"]["bits"][bit] == "x"
        if undriven and name not in recoded:
            unpaired.setdefault(name, set()).add(bit)

    # equiv_make suffixes the designs' own cells, so these are its assertions.
    comparisons: dict[tuple[tuple[Any, ...], ...], list[dict[str, Any]]] = {}
    for name, cell in module["cells"].items():
        if cell["type"] == "$eqx" and not name.endswith(("_gold", "_gate")):
            ports = cell["connections"]
            key = (tuple(ports["A"]), tuple(ports["B"]))
            comparisons.setdefault(key, []).append(ports)

    for name, bits in unpaired.items():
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
