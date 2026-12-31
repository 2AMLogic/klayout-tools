"""The ``structural`` verdict of `klt synthesize` (issue #1588).

Split out of ``synthesize.py`` (issue #10775, following the #4743/#7010
precedent) once the latch count moved off the final ``stat``: from Yosys
0.69 ``dfflibmap`` maps latches itself, so the count is read from the
``stat -json`` taken before that pass, where every inferred latch is still
a Yosys primitive unless ``request.latch_map`` already mapped it.

Since issue #11674 the verdict also carries the open-input findings of the
written netlist (:mod:`klayout_tools.netlist_connectivity_scan`, over the
scan ``synthesize_x_scan.open_input_scan`` performs): an instance input
port nothing connects, or a net cells read and nothing drives, is a design
error in every flow, so it sets ``has_critical`` exactly like a latch or a
loop.
"""

from __future__ import annotations

import re
from typing import Any

#: Matches every gate-level latch primitive Yosys's ``synth`` leaves behind
#: (``$_DLATCH_P_``, ``$_DLATCH_NN0_``, ``$_DLATCHSR_PPP_``, the coarse
#: ``$dlatch``) -- case-insensitive since Yosys's own internal primitives
#: are all-caps. Anchored on Yosys's internal ``$`` prefix so no library
#: latch cell can match: the only ones present when
#: :func:`_compute_structural` counts are those ``request.latch_map`` put
#: there, and those are exempt from the verdict. Used to total
#: ``structural.latches`` from the pre-``dfflibmap`` ``stat -json``'s
#: ``num_cells_by_type``, issue #1588 (narrowed by issue #10775).
_LATCH_CELL_TYPE_RE = re.compile(r"^\$.*dlatch", re.IGNORECASE)

#: The exact header lines Yosys's own ``check`` pass prints for the two
#: structural problems ``structural.comb_loops``/``multi_driven`` report --
#: verified live (Yosys 0.68, issue #1588): ``check`` (run unconditionally,
#: twice, inside every ``synth -top <top>`` invocation's own ``coarse``/
#: ``check`` sub-stages -- ``yosys -p 'help synth'``) prints one such line
#: per distinct problem, each followed by non-``Warning:``-prefixed detail
#: lines this module does not need to parse.
_COMB_LOOP_WARNING_RE = re.compile(r"^Warning: found logic loop in module\b")
_MULTI_DRIVEN_WARNING_RE = re.compile(r"^Warning: multiple conflicting drivers for\b")

#: The four ``structural`` keys the open-input scan fills (issue #11674), as
#: the dotted paths ``klt synthesize --check --rerun`` drops from a fresh
#: report when the committed one predates them.
OPEN_INPUT_FIELDS: tuple[tuple[str, str], ...] = (
    ("structural", "open_input_pins"),
    ("structural", "undriven_nets"),
    ("structural", "unchecked_cells"),
    ("structural", "open_inputs"),
)


def open_input_fields(scan: dict[str, list[Any]]) -> dict[str, Any]:
    """The ``structural`` members issue #11674 adds, from an
    :func:`klayout_tools.netlist_connectivity_scan.scan_open_inputs` result:
    the two counts a caller gates on, the cell types the scan could not
    check, and every finding (pins first, then nets) as the ``open_inputs``
    list."""
    pins = scan["open_input_pins"]
    nets = scan["undriven_nets"]
    return {
        "open_input_pins": len(pins),
        "undriven_nets": len(nets),
        "unchecked_cells": list(scan["unchecked_cells"]),
        "open_inputs": [*pins, *nets],
    }


def _compute_structural(
    pre_map_stats: dict[str, Any],
    log_text: str,
    expected_latches: int,
    *,
    open_inputs: dict[str, Any],
) -> dict[str, Any]:
    """Build the response's ``structural`` field (issue #1588) -- an
    always-present verdict over the unambiguously-wrong design conditions
    the run can see, from the same ``synthesize`` run already performs (no
    extra Yosys invocation):

    - **Inferred latches.** ``pre_map_stats`` is the ``stat -json`` block
      captured immediately **before** ``dfflibmap`` -- after ``synth`` and
      the request's own ``latch_map`` techmap (issue #4458) -- where every
      latch the design infers is still a Yosys internal ``$_DLATCH_*_``
      primitive unless the request already mapped it onto a library cell.
      Its ``num_cells_by_type`` (parsed by ``synthesize._read_stats``) is
      scanned for those primitives, which :data:`_LATCH_CELL_TYPE_RE`
      matches. The final ``stat -liberty`` cannot supply this number (issue
      #10775): from Yosys 0.69 ``dfflibmap`` maps latches to library cells
      itself, and the cell it picks need not carry ``dlatch`` in its name --
      with no exclusions, ``sky130_fd_sc_hd__lpflow_inputisolatch_1`` for
      ``$_DLATCH_P_`` in sky130, verified live on 0.72.
      ``expected_latches`` (``request.structural.expected_latches``,
      via ``synthesize._resolve_expected_latches``) is subtracted, floored
      at ``0``, to produce ``unexpected_latches``.
    - **Combinational loops / multiply-driven nets.** Parsed from
      ``log_text`` (the captured Yosys run log ``synthesize._run_yosys``
      returns) -- ``synth -top <top>``'s own internal ``check`` sub-stages
      (``yosys -p 'help synth'``'s documented ``coarse``/``check`` stages)
      run unconditionally and print one ``Warning: found logic loop`` /
      ``Warning: multiple conflicting drivers`` line per distinct problem
      **before** ABC's own loop-breaking heuristic can silently sever a real
      combinational loop -- verified live that an *additional* ``check``
      step run after ``synth`` completes finds zero problems on a design
      ``synth``'s own internal check already flagged, because by then the
      loop no longer structurally exists. Counted as the number of
      **distinct** matching lines (a `set`, not a raw line count): a
      persisting problem's identical warning text is reprinted at more than
      one of ``synth``'s internal ``check`` calls -- verified live, a real
      multi-driver conflict prints twice for one problem -- so a naive line
      count would double-count.
    - **Open inputs.** ``open_inputs`` is :func:`open_input_fields` over the
      scan of the written netlist (issue #11674): ``open_input_pins``
      instance input ports nothing connects, ``undriven_nets`` nets cells
      read and nothing drives, each by name in ``open_inputs``.

    ``has_critical`` is ``true`` iff any of ``comb_loops``,
    ``multi_driven``, ``unexpected_latches``, ``open_input_pins`` or
    ``undriven_nets`` is above zero -- the response-level, exit-code-3
    verdict (see ``docs/cli/synthesize.md``'s "Exit codes" section).
    """
    counts_by_type = pre_map_stats.get("num_cells_by_type") or {}
    latches = sum(
        count
        for cell_type, count in counts_by_type.items()
        if isinstance(count, int) and _LATCH_CELL_TYPE_RE.search(cell_type)
    )
    unexpected_latches = max(0, latches - expected_latches)

    warning_lines = {
        line for line in log_text.splitlines() if line.startswith("Warning: ")
    }
    comb_loops = sum(1 for line in warning_lines if _COMB_LOOP_WARNING_RE.match(line))
    multi_driven = sum(
        1 for line in warning_lines if _MULTI_DRIVEN_WARNING_RE.match(line)
    )

    return {
        "latches": latches,
        "expected_latches": expected_latches,
        "unexpected_latches": unexpected_latches,
        "comb_loops": comb_loops,
        "multi_driven": multi_driven,
        **open_inputs,
        "has_critical": (
            comb_loops > 0
            or multi_driven > 0
            or unexpected_latches > 0
            or open_inputs["open_input_pins"] > 0
            or open_inputs["undriven_nets"] > 0
        ),
    }


def compute_structural(
    pre_map_stats: dict[str, Any],
    log_text: str,
    expected_latches: int,
    open_inputs_scan: dict[str, list[Any]],
) -> dict[str, Any]:
    """``_compute_structural`` over the result of
    :func:`synthesize_x_scan.open_input_scan` -- the one call
    ``synthesize.run_synthesize`` makes (issue #11674)."""
    return _compute_structural(
        pre_map_stats,
        log_text,
        expected_latches,
        open_inputs=open_input_fields(open_inputs_scan),
    )


__all__ = [
    "compute_structural",
    "OPEN_INPUT_FIELDS",
    "_compute_structural",
    "open_input_fields",
]
