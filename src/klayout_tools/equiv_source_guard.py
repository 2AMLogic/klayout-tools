"""What a proof that models unknowns must know about the source (issue #11739)
and cannot read from the elaborated netlist, which has already dropped it:

* ``casex``: an ``x`` selector matches any item, so the first matching arm
  wins. Lowering compares the listed values literally, so that order is lost.
  ``casez`` does the same with ``z``, which an undriven net is in simulation.
* signedness: ``$memrd`` keeps only the address wires, so a negative index
  (``x`` in simulation) reads back as a stored word.

Both are read from the front end's own dump of what it parsed
(``read_verilog -dump_ast1``), so includes and macros are already expanded.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

from ._verilog_params import equiv_source_lines
from .equiv_errors import EquivError

_NODE_RE = re.compile(r"^(\s*)(AST_[A-Z_]+) <[^>]*>(.*)$")
_SIGNED_RE = re.compile(r"(?<!\S)signed(?!\S)")


def accesses_path(netlist_path: str, label: str) -> str:
    """Where a side is dumped as elaborated, beside the netlist."""
    return os.path.join(os.path.dirname(netlist_path), f"equiv_accesses_{label}.json")


@dataclass(frozen=True)
class SourceFacts:
    """``narrow_signed``: some value narrower than an ``integer`` may be signed,
    so an index may be negative although its address wires look unsigned."""

    casex: bool = False
    narrow_signed: bool = False
    casez: bool = False


def _integer_typed(nodes: list[re.Match[str]], index: int) -> bool:
    """Whether the declaration at ``index`` is an ``integer`` or ``int``, which
    a parameter shows only on the implicit range among its children. ``byte``
    and ``shortint`` show one too, so its upper bound has to be 31."""
    depth = len(nodes[index][1])
    for position, node in enumerate(nodes[index + 1 :], start=index + 1):
        if len(node[1]) <= depth:
            break
        if (
            len(node[1]) == depth + 2
            and node[2] == "AST_RANGE"
            and _SIGNED_RE.search(node[3])
        ):
            bound = nodes[position + 1 : position + 2]
            return any("int=31" in upper[3].split() for upper in bound)
    return False


def read_source_facts(dump: str) -> SourceFacts:
    """The facts in one side's AST dump. Any node marked ``signed`` counts,
    unless it is known to be harmless: a 32-bit value (``integer``, ``int``, a
    decimal literal), which an address keeps whole, so its sign bits show; or
    a memory, whose ``signed`` describes the stored words."""
    nodes = [match for line in dump.splitlines() if (match := _NODE_RE.match(line))]
    if not any(match[2] == "AST_MODULE" for match in nodes):
        raise EquivError("could not read the syntax tree yosys parsed")
    casex = casez = narrow_signed = False
    for index, match in enumerate(nodes):
        kind, flags = match[2], match[3]
        casex = casex or kind == "AST_CONDX"
        casez = casez or kind == "AST_CONDZ"
        if kind == "AST_TO_SIGNED":
            narrow_signed = True
        elif _SIGNED_RE.search(flags) and kind not in ("AST_MEMORY", "AST_RANGE"):
            full_width = "range=[31:0]" in flags or (
                kind == "AST_CONSTANT" and "(32)" in flags
            )
            narrow_signed = narrow_signed or not (
                full_width or _integer_typed(nodes, index)
            )
    return SourceFacts(casex, narrow_signed, casez)


def scan_sources(
    sides: tuple[dict[str, Any], ...],
    *,
    output_dir: str,
    timeout_s: float,
    yosys_binary: str,
    run_yosys: Callable[..., Any],
) -> SourceFacts:
    """Parse each side's sources once more and merge what they hold."""
    found: list[SourceFacts] = []
    for label, side in zip(("gold", "gate"), sides, strict=True):
        script_path = os.path.join(output_dir, f"equiv_source_{label}.ys")
        lines = [
            line.replace("read_verilog ", "read_verilog -dump_ast1 -no_dump_ptr ", 1)
            for line in equiv_source_lines(side)
        ]
        try:
            with open(script_path, "w", encoding="utf-8") as handle:
                handle.write("\n".join(lines) + "\n")
        except OSError as exc:
            raise EquivError(
                f"could not write equiv script '{script_path}': {exc}"
            ) from exc
        run = run_yosys(script_path, timeout_s, yosys_binary)
        if run.timed_out or run.returncode != 0:
            raise EquivError(f"yosys could not parse the {label} sources again")
        facts = read_source_facts(run.stdout)
        # An override is not in the source text: `2'sb11` is signed and narrow.
        overrides = (side.get("parameters") or {}).values()
        if any("'s" in str(value).lower() for value in overrides):
            facts = replace(facts, narrow_signed=True)
        found.append(facts)
    return SourceFacts(
        any(facts.casex for facts in found),
        any(facts.narrow_signed for facts in found),
        any(facts.casez for facts in found),
    )
