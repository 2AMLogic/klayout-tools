"""What the reset base case of a map-based proof covered (issue #12453): the
``reset_check.coverage`` counts of ``klt equiv``.

``equiv_make -make_assert`` compares every pair of wires that is not an input
with one ``$eqx`` cell and asserts its result. The paired module can hold
other assertions too: those the design's own source makes, and one for each
input of a cell that has the same name on both sides (a labelled source
assertion, for example). Neither covers a pair of its own, so an assertion
counts only through the two wires it compares.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from .equiv_coverage import paired_wires

#: The gold bits and the gate bits of one comparison, as the export numbers them.
Compared = tuple[tuple[int | str, ...], tuple[int | str, ...]]


@dataclass(frozen=True)
class ResetCoverage:
    """The pairs and assertions of the analysis, before SAT imports any."""

    paired: int | None = None
    """How many names ``equiv_make`` paired, input ports included."""
    pairs: Counter[Compared] | None = None
    """What each pair that is not an input port compares. Two names of one net
    compare the same bits, so each needs an assertion of its own."""
    assertions: dict[str, Compared] = field(default_factory=dict)
    """What each unconditional ``$assert`` of a ``$eqx`` compares, by the name
    of the net it asserts, which is how the ``sat`` log names it too."""

    def _covered(self, conditions: Iterable[str]) -> int | None:
        """How many pairs the assertions on ``conditions`` compare."""
        if self.pairs is None:
            return None
        compared = Counter(self.assertions[name] for name in conditions)
        return (self.pairs & compared).total()

    def block(self, imported: set[str] | None) -> dict[str, int | None]:
        """The report's counts, given the conditions the final proof imported
        (:func:`imported_conditions`). ``None`` marks missing evidence."""
        return {
            "paired_signals": self.paired,
            "non_input_pairs": None if self.pairs is None else self.pairs.total(),
            "asserted": self._covered(self.assertions),
            "imported_asserts": None
            if imported is None
            else self._covered(imported & self.assertions.keys()),
        }


def _assertions(module: dict[str, Any]) -> dict[str, Compared]:
    """:attr:`ResetCoverage.assertions` of the paired ``module``."""
    cells = [(cell["type"], cell["connections"]) for cell in module["cells"].values()]
    compared = {
        tuple(nets["Y"]): (tuple(nets["A"]), tuple(nets["B"]))
        for kind, nets in cells
        if kind == "$eqx"
    }
    names = {tuple(net["bits"]): name for name, net in module["netnames"].items()}
    asserted = {
        tuple(nets["A"])
        for kind, nets in cells
        if kind == "$assert" and nets["EN"] == ["1"]
    }
    return {
        names[net]: compared[net] for net in asserted & compared.keys() & names.keys()
    }


def analysis_coverage(module: dict[str, Any], stdout: str) -> ResetCoverage:
    """Read the pairs from the analysis log and everything else from the paired
    ``module`` it exported. A pair the export does not name leaves its counts
    unknown, never the proof."""
    wires = paired_wires(stdout)
    if wires is None:
        return ResetCoverage()
    ports, nets = module["ports"], module["netnames"]
    if any(wire not in nets for pair in wires.values() for wire in pair):
        return ResetCoverage(len(wires))
    pairs = Counter(
        (tuple(nets[gold]["bits"]), tuple(nets[gate]["bits"]))
        for name, (gold, gate) in wires.items()
        if name not in ports or ports[name]["direction"] != "input"
    )
    return ResetCoverage(len(wires), pairs, _assertions(module))


def imported_conditions(proof: str) -> set[str] | None:
    """The condition of every assertion one SAT proof imported, whatever its
    origin and however many steps repeat it. ``None`` when the setup is
    incomplete or an import is unreadable."""
    conditions: set[str] = set()
    for line in proof.splitlines():
        if line.startswith(("Solving problem with ", "SAT proof finished - ")):
            return conditions
        if line.startswith("Import proof for assert"):
            match = re.fullmatch(r"Import proof for assert: (.+) when .+\.", line)
            if match is None:
                return None
            conditions.add(match.group(1))
    return None
