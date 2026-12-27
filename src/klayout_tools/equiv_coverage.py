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
  never left unasserted by ``miter -equiv``). ``equiv_cells`` and
  ``registers`` belong to stage 1 alone and come from
  :func:`stage1_coverage`.
- :func:`stage1_coverage`: the ``$equiv`` counts of ``equiv_status`` and the
  registers ``equiv_make`` paired, read off the final stage-1 refinement
  pass's own log.

Rule throughout: a value the run did not establish is ``None`` (JSON
``null``), never ``0`` or a guess. A stage 1 that timed out, failed, or never
ran (the combinational engine) establishes no ``$equiv`` count and no
register pairing; a log line this parser cannot read costs the whole value
rather than part of it.

Leaf module of the ``equiv`` group: it imports only ``_digest``,
``equiv_errors``, ``equiv_fsm_encoding`` and ``equiv_seq_ports``.
"""

from __future__ import annotations

import os
import re
from typing import Any

from ._digest import sha256_file
from .equiv_errors import EquivError
from .equiv_fsm_encoding import yosys_signal_name
from .equiv_seq_ports import _parse_module_port_decls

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

#: ``equiv_make``'s pairing record, one line per paired wire name -- the
#: trailing name is the gold/gate spelling without its ``_gold``/``_gate``
#: suffix. ``-blacklist`` leaves a wire out of this list, so the final
#: refinement pass's pairings are exactly the obligations of that pass.
_PAIRED_WIRE_RE = re.compile(r"^Presumably equivalent wires: .* -> (\S+)\s*$")

#: One ``clk2fflogic`` replacement, e.g. ``Replacing equiv.$procdff$14_gate
#: ($dff): CLK=\\clk_gate, D=$0\\q[1:0]_gate, Q=\\q_gate`` -- the cell type
#: and the Q signal, which is always the last port printed.
_FF_REPLACED_RE = re.compile(r"^Replacing \S+ \((\$\S+)\): .*, Q=(.+)$")

#: A public wire of one side inside a logged signal: ``\\q_gold`` after
#: ``Q=``, or ``{ \\a_gate \\b_gate }`` for a concatenation. A private name
#: (``$0\\q[1:0]_gate``) has no leading backslash and deliberately does not
#: match.
_SIDE_WIRE_RE = re.compile(r"(?:^|[\s{=])\\([^\s{}\\]+?)_(gold|gate)(?=\s|[}\]]|$)")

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


def output_bits(netlist_path: str) -> dict[str, Any] | None:
    """``{"count": N, "ports": [{"name", "width"}, ...]}``: the ``gold``
    module's top-level output bits in the flattened netlist both engines
    write before they compare, by name. Gold and gate share their port names
    by construction (``port_map`` is applied before the netlist is written),
    so this is the output set ``miter -equiv`` asserts on and ``equiv_make``
    pairs -- never blacklisted. ``None`` when the netlist is missing or its
    port declarations cannot be read: the run did not reach the comparison."""
    try:
        decls = _parse_module_port_decls(netlist_path, "gold")
    except (EquivError, OSError, ValueError):
        return None
    ports = [
        {"name": name, "width": decls[name][1]}
        for name in sorted(decls)
        if decls[name][0] in _OUTPUT_DIRECTIONS
    ]
    return {"count": sum(port["width"] for port in ports), "ports": ports}


def coverage_block(
    netlist_path: str, stage_coverage: dict[str, Any] | None
) -> dict[str, Any]:
    """The ``coverage`` envelope block: ``output_bits`` from the netlist,
    and ``equiv_cells``/``registers`` -- ``null`` until a stage supplies them
    (``stage_coverage``, :func:`stage1_coverage`), as for the combinational
    engine, which compares no ``$equiv`` cells and no registers."""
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


def _flip_flop_names(clk2fflogic_lines: list[str] | None) -> dict[str, set[str]] | None:
    """``{"gold": {...}, "gate": {...}}``: every distinct public Q wire name
    of the flip-flops ``clk2fflogic`` replaced on each side. A latch is not a
    register and is skipped; a replacement line this parser cannot read --
    no Q, or a Q that is not a public wire of one side -- makes the whole
    value ``None`` rather than an undercount."""
    if clk2fflogic_lines is None:
        return None
    names: dict[str, set[str]] = {"gold": set(), "gate": set()}
    for line in clk2fflogic_lines:
        if not line.startswith("Replacing "):
            continue
        match = _FF_REPLACED_RE.match(line)
        if match is None:
            return None
        if match.group(1).startswith("$dlatch"):
            continue
        wires = _SIDE_WIRE_RE.findall(match.group(2))
        if not wires:
            return None
        for name, side in wires:
            # The spelling `equiv_make` and the blacklist use: a name
            # starting with a digit or `$` keeps its backslash there.
            names[side].add(yosys_signal_name("\\" + name))
    return names


def _paired_names(equiv_make_lines: list[str] | None) -> set[str] | None:
    """The wire names ``equiv_make`` paired in this pass, or ``None``
    without the pass."""
    if equiv_make_lines is None:
        return None
    paired = set()
    for line in equiv_make_lines:
        match = _PAIRED_WIRE_RE.match(line)
        if match:
            paired.add(match.group(1))
    return paired


def _registers(
    sections: dict[str, list[str]], blacklisted: set[str]
) -> dict[str, Any] | None:
    """``{gold, gate, compared, names}``: the flip-flop count of each side
    by distinct Q wire name, how many of the gold ones ``equiv_make`` paired
    with a same-named gate wire (a paired Q gets an ``$equiv`` cell, so the
    register is compared), and their sorted names. ``None`` when either pass
    is missing from the log or a replacement line could not be read."""
    names = _flip_flop_names(sections.get("CLK2FFLOGIC"))
    paired = _paired_names(sections.get("EQUIV_MAKE"))
    if names is None or paired is None:
        return None
    compared = sorted((names["gold"] & paired) - blacklisted)
    return {
        "gold": len(names["gold"]),
        "gate": len(names["gate"]),
        "compared": len(compared),
        "names": compared,
    }


def stage1_coverage(log_text: str, blacklisted: set[str]) -> dict[str, Any]:
    """``{"equiv_cells": ..., "registers": ...}`` read off one stage-1 pass's
    log (``blacklisted`` = the ``equiv_make -blacklist`` names of that pass).
    ``equiv_cells`` is established by ``equiv_status`` having run to its
    tally, i.e. by stage 1 having completed; ``registers`` by both
    ``equiv_make`` and ``clk2fflogic`` having run. A killed, failed or absent
    stage gives ``None`` for both, as does a log of an unrecognised shape."""
    sections = _pass_sections(log_text)
    return {
        "equiv_cells": _equiv_cells(sections.get("EQUIV_STATUS")),
        "registers": _registers(sections, blacklisted),
    }


def _read_text(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read()
    except OSError:
        return ""


def committed_stage1_coverage(
    log_path: str, blacklist_path: str | None
) -> dict[str, Any]:
    """:func:`stage1_coverage` of the stage-1 log at ``log_path`` and the
    blacklist file at ``blacklist_path`` (``None``: no refinement happened).
    Both are the artifacts the run itself just wrote -- or, on a resumed run,
    the committed ones it adopted -- so a resumed envelope carries the
    coverage of the uninterrupted run without re-running Yosys. An unreadable
    log reads as an empty one: no coverage, never an error."""
    blacklisted: set[str] = set()
    if blacklist_path is not None and os.path.isfile(blacklist_path):
        blacklisted = set(_read_text(blacklist_path).split())
    return stage1_coverage(_read_text(log_path), blacklisted)
