"""Post-run scans of a written synthesize netlist -- for the constructs
`klt place-and-route`'s own pre-flight will refuse, so the caller hears it
from the stage that wrote the netlist rather than as a raw syntax error from
a later stage (a surviving bare ``x``-valued constant, issue #5074, and the
behavioural ``reg``/``always`` rendering of a latch the synthesis library had
no cell for, issue #5792), and since issue #11674 for the open inputs that
stage refuses too: an instance input port nothing connects, or a net cells
read and nothing drives (:func:`open_input_scan`, the ``structural`` verdict
rather than a ``warnings`` entry).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from .netlist_connectivity_scan import (
    CellPins,
    cell_pins_from_lef,
    liberty_pin_directions,
    scan_open_inputs,
)
from .netlist_construct_scan import (
    NETLIST_BEHAVIOURAL_LATCH_RE,
    NETLIST_X_CONSTANT_RE,
    blank_verilog_comments,
)

#: Bound on how many offending netlist line numbers
#: :func:`netlist_x_constant_warning` names (issue #5074).
X_CONSTANT_WARNING_MAX_LINES = 5

#: Bound on how many offending netlist line numbers
#: :func:`netlist_behavioural_latch_warning` names (issue #5792).
BEHAVIOURAL_LATCH_WARNING_MAX_LINES = 5


def netlist_x_constant_warning(
    netlist_text: str,
    *,
    cell_library: str | None = None,
    has_tie_cells: bool = True,
) -> dict[str, str]:
    """A ``warnings`` entry (issue #5074) when the written netlist still
    carries a bare ``x``-valued constant (``assign w = 24'hxxxxxx;``).

    ``klt place-and-route`` refuses such a netlist in its pre-flight (same
    regex, shared from :mod:`netlist_construct_scan`), and re-running
    ``klt synthesize`` cannot clear it once ``setundef -zero``/``hilomap``
    have already run -- so the user is told here, before P&R. Names the
    first few 1-based line numbers and the first offending line. Empty when
    the netlist is clean.

    ``has_tie_cells`` says whether this run's ``cell_library`` had a
    verified tie-cell mapping (``synthesize._TIE_CELLS``). It decides the
    **advice**, not the detection: with a mapping the x bits survived
    ``setundef -zero``/``hilomap``, so the RTL is at fault; without one that
    pass never ran at all, and telling the user to change their RTL sends
    them after the wrong cause. ``cell_library`` names the offending key in
    that second case.
    """
    hits = [
        (lineno, line.strip())
        for lineno, line in enumerate(blank_verilog_comments(netlist_text), start=1)
        if NETLIST_X_CONSTANT_RE.search(line)
    ]
    if not hits:
        return {}
    shown = ", ".join(str(n) for n, _ in hits[:X_CONSTANT_WARNING_MAX_LINES])
    more = len(hits) - X_CONSTANT_WARNING_MAX_LINES
    suffix = f" (+{more} more)" if more > 0 else ""
    if has_tie_cells:
        advice = (
            "Remove the undriven/unused source signal in the RTL or drive it "
            "explicitly."
        )
    else:
        named = f" '{cell_library}'" if cell_library else ""
        advice = (
            f"cell_library{named} has no verified tie-cell mapping, so the "
            "`setundef -zero`/`hilomap` pass that would have replaced these x "
            "bits never ran -- see the unsupported_cell_library warning for the "
            "cell_library keys that do have one. Correct the cell_library "
            "before changing the RTL."
        )
    return {
        "netlist_x_constants": (
            f"netlist still has {len(hits)} bare x-valued constant assign(s) at "
            f"line(s) {shown}{suffix}, e.g. '{hits[0][1]}'; `klt place-and-route` "
            f"will refuse this netlist. {advice}"
        )
    }


def netlist_behavioural_latch_warning(netlist_text: str) -> dict[str, str]:
    """A ``warnings`` entry (issue #5792) when the written netlist carries a
    behavioural Verilog statement -- a ``reg`` declaration or ``always``
    block -- instead of gate-level cell instances.

    ``write_verilog`` renders a gate-level latch that survived synthesis
    unmapped this way when nothing maps it onto a library latch cell:
    ``dfflibmap`` leaves latches unmapped before Yosys 0.69 (issue #10775),
    and ``latch_map`` (issue #4458) has no target to give it. OpenSTA's
    structural reader rejects the shape outright, so ``klt place-and-route``
    refuses this netlist in its
    pre-flight (same regex, shared from :mod:`netlist_construct_scan`) --
    the caller is told here, before P&R. Names the first few 1-based line
    numbers and the first offending line. Empty when the netlist is clean
    (which is also the ``latch_map``-mapped shape: the mapped latch is a
    cell instance).
    """
    hits = [
        (lineno, line.strip())
        for lineno, line in enumerate(blank_verilog_comments(netlist_text), start=1)
        if NETLIST_BEHAVIOURAL_LATCH_RE.search(line)
    ]
    if not hits:
        return {}
    shown = ", ".join(str(n) for n, _ in hits[:BEHAVIOURAL_LATCH_WARNING_MAX_LINES])
    more = len(hits) - BEHAVIOURAL_LATCH_WARNING_MAX_LINES
    suffix = f" (+{more} more)" if more > 0 else ""
    return {
        "netlist_behavioural_latch": (
            f"netlist still has {len(hits)} behavioural Verilog statement(s) "
            f"(a `reg` declaration or `always` block) at line(s) {shown}{suffix}, "
            f"e.g. '{hits[0][1]}': an inferred latch survived synthesis "
            "unmapped -- the cell_library has no latch cell to map it onto "
            "(or the `latch_map` entry did not cover it), so `write_verilog` "
            "rendered it behaviourally instead of as a cell instance; see "
            "`structural.unexpected_latches` and `instance_counts_by_type` "
            "`$_DLATCH_*_`. `klt place-and-route` will refuse this netlist. "
            "Use a cell_library that has a latch cell, give `latch_map` a "
            "target, or remove the latch from the RTL."
        )
    }


def netlist_warnings(
    netlist_text: str,
    *,
    cell_library: str | None = None,
    has_tie_cells: bool = True,
) -> dict[str, str]:
    """Both post-run netlist scans in one ``warnings`` splat (issues #5074,
    #5792): :func:`netlist_x_constant_warning` plus
    :func:`netlist_behavioural_latch_warning`, over one read of the written
    netlist. ``run_synthesize`` is the only caller; the two functions stay
    public for their own focused tests.
    """
    warnings = netlist_x_constant_warning(
        netlist_text,
        cell_library=cell_library,
        has_tie_cells=has_tie_cells,
    )
    warnings.update(netlist_behavioural_latch_warning(netlist_text))
    return warnings


def open_input_scan(
    netlist_path: str,
    liberty_path: str,
    macros: Sequence[dict[str, Any]],
    top: str,
) -> dict[str, list[Any]]:
    """The open-input findings of the written netlist at ``netlist_path``
    (issue #11674): :func:`klayout_tools.netlist_connectivity_scan.
    scan_open_inputs` over the modules under ``top`` -- including its
    ``undriven_outputs``, which only the genlib path acts on (issue #11964,
    :func:`klayout_tools.synthesize_genlib_checks.check_undriven_outputs`) --
    with every cell's pin directions resolved the way this run made the cell
    visible to Yosys. Standard cells come from the liberty ``dfflibmap``/``abc``
    mapped against; each declared macro from the validated record's own LEF
    pin list (``macros[].pins``, supply pins excluded), or from its liberty
    when it has no LEF (issue #5612). A macro with neither is left for the
    scan to name in ``unchecked_cells``. The generic target has no standard
    cell library to read.
    """
    try:
        with open(netlist_path, encoding="utf-8", errors="replace") as handle:
            netlist_text = handle.read()
    except OSError:
        return {
            "open_input_pins": [],
            "undriven_nets": [],
            "unchecked_cells": [],
            "undriven_outputs": [],
        }
    pin_directions = dict(liberty_pin_directions(liberty_path)) if liberty_path else {}
    for macro in macros:
        pins: CellPins | None
        if macro.get("lef") is not None:
            pins = cell_pins_from_lef(macro.get("pins") or ())
        elif macro.get("lib") is not None:
            pins = liberty_pin_directions(macro["lib"]).get(macro["cell"])
        else:
            continue
        if pins is not None:
            pin_directions[macro["cell"]] = pins
    return scan_open_inputs(netlist_text, pin_directions=pin_directions, top=top)
