"""What a proof that models unknowns must know about the source (issue #11739)
and cannot read from the elaborated netlist, which has already dropped it:

* ``casex``: an ``x`` selector matches any item, so the first matching arm
  wins. Lowering compares the listed values literally, so that order is lost.
  ``casez`` does the same with ``z``. Wildcard labels can also overlap even
  when the selector is fully defined.
* signedness: ``$memrd`` keeps only the address wires, so a negative index
  (``x`` in simulation) reads back as a stored word.
* two-state types: a ``bit`` or ``int`` turns ``x``/``z`` into 0, and Yosys
  lowers it to an ordinary wire that keeps them.
* gate primitives: ``buf`` turns ``z`` into ``x``, and Yosys can lower it to a
  wire that keeps the ``z``.

The checks read the front end's own dump of what it parsed
(``read_verilog -dump_ast1``), so includes and macros are already expanded.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from typing import Any

from ._verilog_params import equiv_source_lines
from .equiv_errors import EquivError
from .equiv_opaque_sources import preprocessed_units, wire_lowered_primitives
from .equiv_opaque_types import overrides_parameters, two_state_type

_NODE_RE = re.compile(r"^(\s*)(AST_[A-Z_]+) <[^>]*>(.*)$")
_LITERAL_BITS = re.compile(r"(?<!\S)bits='([01xz?]+)'")
_FIXED_BITS = str.maketrans("01xz?", "11000")
_ONE_BITS = str.maketrans("01xz?", "01000")
_SIGNED_RE = re.compile(r"(?<!\S)signed(?!\S)")
_WORD_SUFFIX = re.compile(r"\[-?[0-9]+\]$")
_NAME_RE = re.compile(r"(?<!\S)str='([^']*)'")
#: A request override holding an ``x`` or ``z`` digit.
_UNKNOWN_LITERAL_RE = re.compile(r"'[^']*[xXzZ?]")


def accesses_path(netlist_path: str, label: str) -> str:
    """Where a side is dumped as elaborated, beside the netlist."""
    return os.path.join(os.path.dirname(netlist_path), f"equiv_accesses_{label}.json")


@dataclass(frozen=True)
class SourceFacts:
    """``narrow_signed``: some value narrower than an ``integer`` may be signed,
    so an index may be negative although its address wires look unsigned.
    ``timed_out`` says which parse did not finish, so that nothing is known."""

    casex: bool = False
    narrow_signed: bool = False
    casez: bool = False
    two_state: bool = False
    wired_primitive: bool = False
    casez_priority_unknown: bool = False
    unchecked_subscripts: frozenset[str] = frozenset()
    timed_out: str = ""
    elapsed_s: float = 0.0

    def unchecked_array_read(self, name: str, hidden: bool) -> bool:
        """A dynamic read decoder, or a scalarized word whose subscript was
        not a defined literal in the source. Check the latter even when the
        front end folded the subscript and produced no decoder."""
        if hidden and "$mem2reg_rd$" in name:
            return True
        suffix = _WORD_SUFFIX.search(name)
        return bool(
            suffix and _unqualified(name[: suffix.start()]) in self.unchecked_subscripts
        )


def _children(nodes: list[re.Match[str]], index: int) -> Iterator[int]:
    """Positions of the immediate children of a node in the indented dump."""
    depth = len(nodes[index][1])
    for position in range(index + 1, len(nodes)):
        indent = len(nodes[position][1]) - depth
        if indent <= 0:
            break
        if indent == 2:
            yield position


def _integer_typed(nodes: list[re.Match[str]], index: int) -> bool:
    """Whether the declaration at ``index`` is an ``integer`` or ``int``, which
    a parameter shows only on the implicit range among its children. ``byte``
    and ``shortint`` show one too, so its upper bound has to be 31."""
    for position in _children(nodes, index):
        node = nodes[position]
        if node[2] == "AST_RANGE" and _SIGNED_RE.search(node[3]):
            bound = nodes[position + 1 : position + 2]
            return any("int=31" in upper[3].split() for upper in bound)
    return False


def _casez_labels(
    nodes: list[re.Match[str]], arm: int
) -> Iterator[tuple[int, int] | None]:
    """The (mask, value) of each literal label. Only fixed binary bits prove
    disjointness. Aligning their low bits also works across literal widths."""
    for position in _children(nodes, arm):
        _, kind, flags = nodes[position].groups()
        if kind in ("AST_BLOCK", "AST_DEFAULT"):
            continue
        bits = _LITERAL_BITS.search(flags) if kind == "AST_CONSTANT" else None
        if not bits:
            yield None
            continue
        mask = int(bits[1].translate(_FIXED_BITS), 2)
        value = int(bits[1].translate(_ONE_BITS), 2)
        yield mask, value


def _casez_priority_unknown(nodes: list[re.Match[str]], case: int) -> bool:
    """Can two arms match the same selector? proc_mux -ifx can treat those
    arms as parallel. Compare only labels in different arms of the same case.
    Bucket by mask so a table of exact literals takes linear time."""
    seen: dict[int, set[int]] = {}
    for arm in _children(nodes, case):
        if nodes[arm][2] != "AST_CONDZ":
            continue
        current = set()
        for label in _casez_labels(nodes, arm):
            if label is None:
                return True
            mask, value = label
            if value in seen.get(mask, ()):
                return True
            for prior_mask, values in seen.items():
                common = mask & prior_mask
                if prior_mask != mask and any(
                    (v ^ value) & common == 0 for v in values
                ):
                    return True
            current.add(label)
        for mask, value in current:
            seen.setdefault(mask, set()).add(value)
    return False


def _unqualified(name: str) -> str:
    return re.split(r"\.|::|\\", name)[-1]


def _base_name(flags: str) -> str:
    """A node's name without its scope, so every way to refer to it matches."""
    match = _NAME_RE.search(flags)
    return _unqualified(match[1]) if match else ""


def _inside(nodes: list[re.Match[str]], kinds: tuple[str, ...]) -> list[bool]:
    """For each node, whether an ancestor of it is one of ``kinds``."""
    stack: list[tuple[int, bool]] = []
    found = []
    for match in nodes:
        depth = len(match[1])
        while stack and stack[-1][0] >= depth:
            stack.pop()
        found.append(bool(stack) and stack[-1][1])
        stack.append((depth, found[-1] or match[2] in kinds))
    return found


def _signed_word_index(nodes: list[re.Match[str]]) -> bool:
    """Whether a word of a signed memory is used to index or select."""
    signed = {
        _base_name(match[3])
        for match in nodes
        if match[2] == "AST_MEMORY" and _SIGNED_RE.search(match[3])
    }
    return any(
        in_index and match[2] == "AST_IDENTIFIER" and _base_name(match[3]) in signed
        for match, in_index in zip(
            nodes, _inside(nodes, ("AST_RANGE", "AST_MULTIRANGE")), strict=True
        )
    )


def _literal_subscript(nodes: list[re.Match[str]], index: int) -> bool:
    """A single, defined, nonnegative literal can select a word directly."""
    children = list(_children(nodes, index))
    if nodes[index][2] != "AST_RANGE" or len(children) != 1:
        return False
    _, kind, flags = nodes[children[0]].groups()
    bits = _LITERAL_BITS.search(flags) if kind == "AST_CONSTANT" else None
    return bool(
        bits
        and set(bits[1]) <= {"0", "1"}
        and not (bits[1][0] == "1" and _SIGNED_RE.search(flags))
    )


def _unchecked_subscripts(nodes: list[re.Match[str]]) -> frozenset[str]:
    """Names selected by anything other than a defined literal. A matching
    scalarized array in the netlist has already lost the original index, even
    when elaboration folded it to a constant and generated no address net."""
    return frozenset(
        _base_name(node[3])
        for i, node in enumerate(nodes)
        if node[2] == "AST_IDENTIFIER"
        and any(
            nodes[j][2] in ("AST_RANGE", "AST_MULTIRANGE")
            and not _literal_subscript(nodes, j)
            for j in _children(nodes, i)
        )
    )


def read_source_facts(dump: str) -> SourceFacts:
    """The facts in one side's AST dump. Any node marked ``signed`` counts,
    unless it is known to be harmless: a 32-bit value (``integer``, ``int``, a
    decimal literal), which an address keeps whole, so its sign bits show; or
    a memory, whose ``signed`` describes the stored words and so counts only
    where a word is used as an index. A size cast counts too: ``2'(-1)`` is
    signed and narrow although no node of it says so."""
    nodes = [match for line in dump.splitlines() if (match := _NODE_RE.match(line))]
    if not any(match[2] == "AST_MODULE" for match in nodes):
        raise EquivError("could not read the syntax tree yosys parsed")
    casex = casez = narrow_signed = False
    for index, match in enumerate(nodes):
        kind, flags = match[2], match[3]
        casex = casex or kind == "AST_CONDX"
        casez = casez or kind == "AST_CONDZ"
        if kind in ("AST_TO_SIGNED", "AST_CAST_SIZE"):
            narrow_signed = True
        elif _SIGNED_RE.search(flags) and kind not in ("AST_MEMORY", "AST_RANGE"):
            full_width = "range=[31:0]" in flags or (
                kind == "AST_CONSTANT" and "(32)" in flags
            )
            narrow_signed = narrow_signed or not (
                full_width or _integer_typed(nodes, index)
            )
    narrow_signed = narrow_signed or _signed_word_index(nodes)
    wired = next(wire_lowered_primitives(dump), None) is not None
    ambiguous = casez and any(
        _casez_priority_unknown(nodes, i)
        for i, node in enumerate(nodes)
        if node[2] == "AST_CASE"
    )
    return SourceFacts(
        casex=casex,
        narrow_signed=narrow_signed,
        casez=casez,
        wired_primitive=wired,
        casez_priority_unknown=ambiguous,
        unchecked_subscripts=_unchecked_subscripts(nodes),
    )


def _two_state(lines: list[str], output: str, overrides: list[str], label: str) -> bool:
    """Whether one side's SystemVerilog sources declare or cast to a two-state
    type. A two-state constant converts nothing where its value is certainly
    defined: set to a defined literal that nothing can override. So
    ``parameter int W = 8`` passes; a computed value does not."""
    reads = [line for line in lines if line.startswith("read_verilog ")]
    units = preprocessed_units(output)
    if len(units) != len(reads):
        raise EquivError(f"could not isolate the preprocessed {label} sources")
    overridden = any(map(overrides_parameters, units)) or any(
        _UNKNOWN_LITERAL_RE.search(value) for value in overrides
    )
    return any(
        two_state_type(unit, exempt_constants=not overridden, literal_constants=True)
        is not None
        for read, unit in zip(reads, units, strict=True)
        # Without -sv these keywords are ordinary identifiers.
        if "-sv" in read.split()[1:-1]
    )


def scan_sources(
    sides: tuple[dict[str, Any], ...],
    *,
    output_dir: str,
    timeout_s: float,
    yosys_binary: str,
    run_yosys: Callable[..., Any],
) -> SourceFacts:
    """Parse each side's sources once more and merge what they hold. A parse
    that runs out of time ends the scan; ``elapsed_s`` counts every run."""
    found: list[SourceFacts] = []
    elapsed_s = 0.0
    dump_on = "read_verilog -dump_ast1 -no_dump_ptr -ppdump "
    for label, side in zip(("gold", "gate"), sides, strict=True):
        script_path = os.path.join(output_dir, f"equiv_source_{label}.ys")
        lines = [
            line.replace("read_verilog ", dump_on, 1)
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
        elapsed_s += run.elapsed_s
        if run.timed_out:
            message = (
                f"yosys did not complete within {timeout_s}s while parsing the "
                f"{label} sources again (process killed) -- proof is "
                "inconclusive, not 'equivalent'"
            )
            return SourceFacts(timed_out=message, elapsed_s=elapsed_s)
        if run.returncode != 0:
            raise EquivError(f"yosys could not parse the {label} sources again")
        facts = read_source_facts(run.stdout)
        # An override is not in the source text: `2'sb11` is signed and narrow.
        overrides = [str(v) for v in (side.get("parameters") or {}).values()]
        if any("'s" in value.lower() for value in overrides):
            facts = replace(facts, narrow_signed=True)
        two_state = _two_state(lines, run.stdout, overrides, label)
        found.append(replace(facts, two_state=two_state))
    return SourceFacts(
        casex=any(facts.casex for facts in found),
        narrow_signed=any(facts.narrow_signed for facts in found),
        casez=any(facts.casez for facts in found),
        casez_priority_unknown=any(facts.casez_priority_unknown for facts in found),
        two_state=any(facts.two_state for facts in found),
        wired_primitive=any(facts.wired_primitive for facts in found),
        unchecked_subscripts=frozenset().union(
            *(f.unchecked_subscripts for f in found)
        ),
        elapsed_s=elapsed_s,
    )
