"""What a ``klt equiv`` verdict covered, read off the run's own artifacts
(issue #11252).

An ``status: "equivalent"`` envelope used to say nothing about the compared
set. When stage 1 of the ``"yosys-sequential"`` engine proved everything,
``transition_check`` was ``null`` and the only record of the ``$equiv``
obligations was the stage-1 Yosys log under ``.klt/equiv/``, which is
scratch; ``provenance.input.content_hash`` was one digest over every gold and
gate source, so a committed report could not say which side changed. This
leaf fills both gaps, additively:

- :func:`source_hashes_by_side`: one ``{path, sha256}`` entry per ``sources`` file of
  each side, beside ``content_hash`` in ``provenance.input``.
- :func:`coverage_block`: the ``coverage`` envelope block. ``output_bits``
  is the top-level output bits both engines compare, read from the flattened
  netlist each writes *before* it compares (the ``gold`` module's
  ``output``/``inout`` declarations -- never dropped by stage 1's refinement,
  never left unasserted by ``miter -equiv``), or, when a killed stage 1 left
  no complete module there, off a successful transition proof's own
  comparison circuit. ``equiv_cells`` and
  ``registers`` belong to stage 1 alone and come from
  :func:`stage1_coverage`.
- :func:`stage1_coverage`: the ``$equiv`` counts of ``equiv_status`` and the
  registers whose flip-flop bits ``equiv_make``'s ``$equiv`` cells cover,
  read off the final stage-1 refinement pass's own log.
- :func:`paired_wire_names` and :func:`imported_asserts`: the reset check's
  own pairing and the distinct assertions in its final SAT proof (#12453).

Rule throughout: a value the run did not establish is ``None`` (JSON
``null``), never ``0`` or a guess. A stage 1 that timed out, failed, or never
ran (the combinational engine) establishes no ``$equiv`` count and no
register pairing; a log line this parser cannot read costs the whole value
rather than part of it.

Leaf module of the ``equiv`` group: it imports only ``_digest``,
``equiv_errors``, ``equiv_fsm_encoding``, ``equiv_seq_ports`` and
``equiv_transition_miter``.
"""

from __future__ import annotations

import os
import re
from typing import Any

from ._digest import sha256_file
from .equiv_errors import EquivError
from .equiv_fsm_encoding import yosys_signal_name
from .equiv_seq_ports import (
    _module_scope,
    _parse_module_port_decls,
)
from .equiv_transition_miter import compared_output_ports

#: A top-level Yosys pass header, e.g. ``23. Executing EQUIV_STATUS pass``.
#: A sub-pass header (``20.1. Executing PEEPOPT pass``) does not match: the
#: lines it introduces belong to the top-level pass above it, which is where
#: ``clk2fflogic`` prints its flip-flop replacements.
_TOP_PASS_RE = re.compile(r"^\d+\. Executing (\S+) pass")

#: ``equiv_status``: the cells it found, then its own tally. ``equiv_simple``
#: and ``equiv_induct`` print ``Found N unproven $equiv cells ...`` lines of
#: their own, which is why the pass section is sliced out first.
_EQUIV_CELLS_RE = re.compile(r"^Found (\d+) \$equiv cells in \S+:\s*$")
_EQUIV_COUNTS_RE = re.compile(
    r"^\s*Of those cells (\d+) are proven and (\d+) are unproven\.\s*$"
)

#: ``equiv_make``'s pairing record, one line per paired wire name: the gold
#: wire and the signal it carries (its canonical spelling, which for an alias
#: is the driving register -- ``y_gold (\\r_gold)``), the gate wire and its
#: signal, and the name without the ``_gold``/``_gate`` suffix.
#: ``-blacklist`` leaves a wire out of this list.
_PAIRED_WIRE_RE = re.compile(
    r"^Presumably equivalent wires: (\S+) \((.*)\), (\S+) \(.*\) -> (\S+)\s*$"
)

#: A bit of the preceding pairing that got no ``$equiv`` cell, named after
#: the wire of the side that leaves it undriven.
_SKIPPED_BIT_RE = re.compile(r"^\s*Skipping signal bit \S+ \[(\d+)\]: undriven ")

#: One ``clk2fflogic`` replacement, e.g. ``Replacing equiv.$procdff$14_gate
#: ($dff): CLK=\\clk_gate, D=$0\\q[1:0]_gate, Q=\\q_gate`` -- the cell type
#: and the Q signal, which is always the last port printed.
_FF_REPLACED_RE = re.compile(r"^Replacing \S+ \((\$\S+)\): .*, Q=(.+)$")

#: One chunk of a logged signal: a wire or constant, then its bit selection
#: if it is not whole (``\\q_gold [3:2]``). The brackets of a name such as
#: ``\\m[0]_gold`` are part of the token, as no space precedes them.
_CHUNK_RE = re.compile(r"(\S+)(?: \[(\d+)(?::(\d+))?\])?")

#: A public wire of one side. A private name (``$0\\q[1:0]_gate``) has no
#: leading backslash and deliberately does not match.
_SIDE_WIRE_RE = re.compile(r"^\\(\S+)_(gold|gate)$")

#: A logged constant, e.g. ``1'0``: its width comes first.
_CONSTANT_RE = re.compile(r"^(\d+)'")

#: Any net declaration of the flattened netlist, for its width.
_NET_DECL_RE = re.compile(
    r"^\s*(?:input|output|inout|wire|reg)\s+(?:signed\s+)?"
    r"(?:\[(-?\d+):(-?\d+)\]\s+)?(\\\S+|[A-Za-z_][\w$]*)\s*(?:=[^;]*)?;"
)

#: Port directions the engines treat as outputs: ``inout`` is read like
#: ``output`` everywhere in this engine (see ``equiv_seq_ports``).
_OUTPUT_DIRECTIONS = frozenset({"output", "inout"})


def source_hashes(side: dict[str, Any]) -> list[dict[str, Any]]:
    """``[{path, sha256}]`` for ``side``'s resolved ``sources``, in list
    order: the per-file breakdown of ``provenance.input.content_hash``, whose
    recipe is frozen. ``sha256`` is the bare hex digest (the shape of the
    other ``{path, sha256}`` entries in ``klt`` reports), ``None`` for a file
    that cannot be hashed -- the same case that makes ``content_hash``
    itself ``None``."""
    return [{"path": path, "sha256": sha256_file(path)} for path in side["sources"]]


def source_hashes_by_side(gold: dict[str, Any], gate: dict[str, Any]) -> dict[str, Any]:
    """``provenance.input.source_hashes``: :func:`source_hashes` of each side
    under its ``gold``/``gate`` key."""
    return {"gold": source_hashes(gold), "gate": source_hashes(gate)}


def _ports_block(widths: dict[str, int]) -> dict[str, Any]:
    ports = [{"name": name, "width": widths[name]} for name in sorted(widths)]
    return {"count": sum(widths.values()), "ports": ports}


def _output_widths(netlist_path: str, module: str) -> dict[str, int]:
    decls = _parse_module_port_decls(netlist_path, module, require_complete=True)
    return {
        name: width
        for name, (direction, width) in decls.items()
        if direction in _OUTPUT_DIRECTIONS
    }


def output_bits(netlist_path: str) -> dict[str, Any] | None:
    """``{"count": N, "ports": [{"name", "width"}, ...]}``: the top-level
    output bits of the pair, by name, in the flattened netlist both engines
    write before they compare: the ports that are outputs of ``gold`` *and*
    of ``gate`` (``port_map`` is applied before the netlist is written). A
    name ``equiv_make`` pairs that is only an internal wire on one side is no
    output of the pair. ``None`` when the netlist is missing, either module is
    absent or cut short (a killed run's partial write), its port declarations
    cannot be read, or a shared output differs in width between the sides."""
    try:
        gold = _output_widths(netlist_path, "gold")
        gate = _output_widths(netlist_path, "gate")
    except (EquivError, ValueError):
        return None
    shared = gold.keys() & gate.keys()
    if any(gold[name] != gate[name] for name in shared):
        return None
    return _ports_block({name: gold[name] for name in shared})


def _net_widths(netlist_path: str) -> dict[str, int]:
    """The declared width of each net of the netlist's ``gold`` module, by
    the name Yosys logs it under; empty when it cannot be read."""
    try:
        _, lines = _module_scope(netlist_path, "gold", require_complete=True)
    except (EquivError, ValueError):
        return {}
    widths = {}
    for line in lines:
        match = _NET_DECL_RE.match(line)
        if match:
            msb, lsb, name = match.groups()
            name = yosys_signal_name("\\" + name.removeprefix("\\"))
            widths[name] = abs(int(msb) - int(lsb)) + 1 if msb else 1
    return widths


def coverage_block(
    netlist_path: str, stage_coverage: dict[str, Any] | None
) -> dict[str, Any]:
    """The ``coverage`` envelope block: ``output_bits`` from the netlist,
    and ``equiv_cells``/``registers`` -- ``null`` until a stage supplies them
    (``stage_coverage``, :func:`committed_stage1_coverage`), as for the
    combinational engine, which compares no ``$equiv`` cells and no
    registers. ``stage_coverage`` may also carry ``output_bits``, for a
    netlist that does not."""
    block: dict[str, Any] = {
        "output_bits": output_bits(netlist_path),
        "equiv_cells": None,
        "registers": None,
    }
    block.update(stage_coverage or {})
    return block


def _pass_sections(log_text: str) -> dict[str, list[str]]:
    """The lines under each top-level ``N. Executing <NAME> pass`` header, by
    pass name. A pass that ran twice keeps only its last run."""
    sections: dict[str, list[str]] = {}
    current: list[str] | None = None
    for line in log_text.splitlines():
        header = _TOP_PASS_RE.match(line)
        if header:
            current = sections[header.group(1)] = []
        elif current is not None:
            current.append(line)
    return sections


def paired_wire_names(log_text: str) -> set[str] | None:
    """Names paired by the reset analysis after equiv_make applies its blacklist."""
    names: set[str] = set()
    for line in _pass_sections(log_text).get("EQUIV_MAKE", []):
        if line.startswith("Presumably equivalent wires"):
            match = _PAIRED_WIRE_RE.match(line)
            if match is None:
                return None
            names.add(match.group(4))
    # A planned reset proof always pairs at least the re-encoded register.
    return names or None


def imported_asserts(proof: str) -> int | None:
    """Distinct (condition, enable) imports across steps of one SAT proof.
    An incomplete setup or unreadable import gives no count."""
    imports: set[str] = set()
    for line in proof.splitlines():
        if line.startswith(("Solving problem with ", "SAT proof finished - ")):
            return len(imports)
        if line.startswith("Import proof for assert"):
            match = re.fullmatch(r"Import proof for assert: (.+ when .+)\.", line)
            if match is None:
                return None
            imports.add(match.group(1))
    return None


def _equiv_cells(status_lines: list[str] | None) -> dict[str, int] | None:
    """``{total, proven, unproven}`` as ``equiv_status`` reported them, or
    ``None`` without the pass or either of its two tally lines."""
    if status_lines is None:
        return None
    found = counts = None
    for line in status_lines:
        if found is None:
            found = _EQUIV_CELLS_RE.match(line)
        if counts is None:
            counts = _EQUIV_COUNTS_RE.match(line)
    if found is None or counts is None:
        return None
    proven, unproven = (int(count) for count in counts.groups())
    return {"total": int(found.group(1)), "proven": proven, "unproven": unproven}


#: The bits of a wire a signal reads: a set of bit offsets, or ``None`` for
#: the whole wire, whose width the log does not print.
_Bits = dict[str, "set[int] | None"]


def _chunks(signal: str) -> list[tuple[str, range | None]]:
    """``[(token, selected_offsets_or_None), ...]`` of a logged signal,
    LSB first (a ``{ ... }`` concatenation is printed MSB first)."""
    chunks: list[tuple[str, range | None]] = []
    for token, high, low in _CHUNK_RE.findall(signal.strip("{} ")):
        chosen = range(int(low or high), int(high) + 1) if high else None
        chunks.append((token, chosen))
    return chunks[::-1]


def _side_wire(token: str) -> tuple[str, str] | None:
    """``(name, side)`` of a public wire of one side, in the spelling
    ``equiv_make`` and the blacklist use (a name starting with a digit or
    ``$`` keeps its backslash there), else ``None``."""
    match = _SIDE_WIRE_RE.match(token)
    if match is None:
        return None
    return yosys_signal_name("\\" + match.group(1)), match.group(2)


def _add_bits(bits: _Bits, name: str, chosen: range | set[int] | None) -> None:
    held = bits.get(name, set())
    bits[name] = None if held is None or chosen is None else held | set(chosen)


def _flip_flop_bits(
    clk2fflogic_lines: list[str] | None,
) -> dict[str, _Bits] | None:
    """``{"gold": {...}, "gate": {...}}``: the public Q wire bits of the
    flip-flops ``clk2fflogic`` replaced on each side. A latch is not a
    register and is skipped; a replacement line this parser cannot read --
    no Q, or a Q that is not all public wires of one side -- makes the whole
    value ``None`` rather than an undercount."""
    if clk2fflogic_lines is None:
        return None
    bits: dict[str, _Bits] = {"gold": {}, "gate": {}}
    for line in clk2fflogic_lines:
        if not line.startswith("Replacing "):
            continue
        match = _FF_REPLACED_RE.match(line)
        if match is None:
            return None
        if match.group(1).startswith("$dlatch"):
            continue
        for token, chosen in _chunks(match.group(2)):
            wire = _side_wire(token)
            if wire is None:
                return None
            _add_bits(bits[wire[1]], wire[0], chosen)
    return bits


def _signal_bits(
    signal: str, widths: dict[str, int]
) -> list[tuple[str, int] | None] | None:
    """``signal`` bit by bit, LSB first: ``(gold wire, offset)``, or ``None``
    for a bit that is no gold wire's. ``None`` for the whole list when a
    chunk's width is unknown, so later positions cannot be told."""
    bits: list[tuple[str, int] | None] = []
    for token, chosen in _chunks(signal):
        wire = _side_wire(token)
        name = wire[0] if wire and wire[1] == "gold" else None
        constant = _CONSTANT_RE.match(token)
        if chosen is None and constant:
            chosen = range(int(constant.group(1)))
        elif chosen is None:
            if wire is None or wire[0] not in widths:
                return None
            chosen = range(widths[wire[0]])
        bits.extend((name, offset) if name else None for offset in chosen)
    return bits


def _pairings(
    equiv_make_lines: list[str], blacklisted: set[str]
) -> list[tuple[str, str, set[int]]]:
    """``(gold wire token, gold signal, skipped bit positions)`` of each
    pairing whose name was not blacklisted."""
    pairings: list[tuple[str, str, set[int]]] = []
    skipped: set[int] | None = None
    for line in equiv_make_lines:
        match = _PAIRED_WIRE_RE.match(line)
        if match:
            skipped = None
            if match.group(4) not in blacklisted:
                skipped = set()
                # The wire name is logged without its leading backslash,
                # except where Yosys keeps it (``\\0sig``).
                wire = "\\" + match.group(1).removeprefix("\\")
                pairings.append((wire, match.group(2), skipped))
            continue
        bit = _SKIPPED_BIT_RE.match(line)
        if bit and skipped is not None:
            skipped.add(int(bit.group(1)))
    return pairings


def _gold_wires(signal: str) -> list[tuple[str, range | None]]:
    """``(name, selected_offsets_or_None)`` of each gold wire ``signal``
    reads."""
    found = []
    for token, chosen in _chunks(signal):
        wire = _side_wire(token)
        if wire and wire[1] == "gold":
            found.append((wire[0], chosen))
    return found


def _cover(
    covered: _Bits,
    signal: str,
    skipped: set[int],
    registers: _Bits,
    widths: dict[str, int],
) -> bool:
    """Add the gold wire bits ``signal`` reads to ``covered``, less those at
    the ``skipped`` positions. ``False`` when a skipped bit cannot be placed
    in a signal that reads a register."""
    if not skipped:
        for name, chosen in _gold_wires(signal):
            _add_bits(covered, name, chosen)
        return True
    bits = _signal_bits(signal, widths)
    if bits is None:
        return not any(name in registers for name, _ in _gold_wires(signal))
    for position, bit in enumerate(bits):
        if bit is not None and position not in skipped:
            _add_bits(covered, bit[0], {bit[1]})
    return True


def _covered_bits(
    equiv_make_lines: list[str] | None,
    blacklisted: set[str],
    registers: _Bits,
    widths: dict[str, int],
) -> _Bits | None:
    """The gold wire bits under a ``$equiv`` cell of this pass: each paired
    wire and the signal it carries, less the bits ``equiv_make`` skipped.
    ``None`` without the pass, or when a skipped bit cannot be placed."""
    if equiv_make_lines is None:
        return None
    covered: _Bits = {}
    for wire_token, signal, skipped in _pairings(equiv_make_lines, blacklisted):
        for text in (wire_token, signal):
            if not _cover(covered, text, skipped, registers, widths):
                return None
    return covered


def _registers(
    sections: dict[str, list[str]], blacklisted: set[str], widths: dict[str, int]
) -> dict[str, Any] | None:
    """``{gold, gate, compared, names}``: the flip-flop count of each side
    by distinct Q wire name, how many of the gold ones have every flip-flop
    bit under a ``$equiv`` cell -- through their own name or through any
    paired signal that carries them -- and their sorted names. ``None`` when
    either pass is missing from the log, a replacement line could not be
    read, or a partly covered register's width is unknown."""
    bits = _flip_flop_bits(sections.get("CLK2FFLOGIC"))
    if bits is None:
        return None
    covered = _covered_bits(
        sections.get("EQUIV_MAKE"), blacklisted, bits["gold"], widths
    )
    if covered is None:
        return None
    compared = []
    for name, wanted in sorted(bits["gold"].items()):
        held = covered.get(name, set())
        if held is not None:
            if not held:
                continue
            if wanted is None:
                if name not in widths:
                    return None
                wanted = set(range(widths[name]))
            if not wanted <= held:
                continue
        compared.append(name)
    return {
        "gold": len(bits["gold"]),
        "gate": len(bits["gate"]),
        "compared": len(compared),
        "names": compared,
    }


def stage1_coverage(
    log_text: str, blacklisted: set[str], widths: dict[str, int] | None = None
) -> dict[str, Any]:
    """``{"equiv_cells": ..., "registers": ...}`` read off one stage-1 pass's
    log (``blacklisted`` = the ``equiv_make -blacklist`` names of that pass,
    ``widths`` = its gold nets' declared widths).
    ``equiv_cells`` is established by ``equiv_status`` having run to its
    tally, i.e. by stage 1 having completed; ``registers`` by both
    ``equiv_make`` and ``clk2fflogic`` having run. A killed, failed or absent
    stage gives ``None`` for both, as does a log of an unrecognised shape."""
    sections = _pass_sections(log_text)
    return {
        "equiv_cells": _equiv_cells(sections.get("EQUIV_STATUS")),
        "registers": _registers(sections, blacklisted, widths or {}),
    }


def _read_text(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read()
    except OSError:
        return ""


def committed_stage1_coverage(
    log_path: str | None,
    blacklist_path: str | None,
    netlist_path: str,
    transition: Any = None,
) -> dict[str, Any]:
    """:func:`stage1_coverage` of the stage-1 log at ``log_path`` and the
    blacklist file at ``blacklist_path`` (``None``: no refinement happened).
    ``log_path`` is ``None`` when stage 1 did not complete (killed, or Yosys
    failed): whatever its log already holds is then no evidence. These are
    the artifacts the run itself just wrote -- or, on a resumed run, the
    committed ones it adopted -- so a resumed envelope carries the coverage
    of the uninterrupted run without re-running Yosys. An unreadable log
    reads as an empty one: no coverage, never an error. When the netlist at
    ``netlist_path`` cannot give ``output_bits`` and ``transition`` (the
    register-transition outcome) proved, its comparison circuit does."""
    blacklisted: set[str] = set()
    if blacklist_path is not None and os.path.isfile(blacklist_path):
        blacklisted = set(_read_text(blacklist_path).split())
    log_text = _read_text(log_path) if log_path is not None else ""
    block = stage1_coverage(log_text, blacklisted, _net_widths(netlist_path))
    proven = transition is not None and transition.status == "proven"
    if proven and output_bits(netlist_path) is None:
        widths = compared_output_ports(transition.miter_path)
        block["output_bits"] = None if widths is None else _ports_block(widths)
    return block
