"""The two Yosys scripts of the ``"yosys-sequential"`` engine's
register-transition correspondence proof (issue #8185): the analysis export
and the ``sat`` query. :mod:`klayout_tools.equiv_transition` runs them.
"""

from __future__ import annotations

from typing import Any

from ._yosys_script import write_json_lines, yosys_path_token
from .equiv_elaboration import paired_design_lines
from .equiv_transition_miter import MODULE
from .equiv_transition_startup import unmapped_path


def _write_lines(path: str, lines: list[str]) -> None:
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")


def _write_analysis_script(
    path: str,
    *,
    gold: dict[str, Any],
    gate: dict[str, Any],
    port_map: dict[str, str],
    json_path: str,
    elaborated_path: str | None = None,
    coalesce: bool = True,
    keep_counter: bool = False,
) -> None:
    """Stage 1's own preparation of both sides, then ``simplemap`` (one-bit
    flip-flop cells), ``check -assert`` (no combinational loop, no conflicting
    driver, no used-but-undriven wire: a circuit whose functions are not well
    defined is unsupported, never proven) and the JSON export the mapping is
    computed from. Every path is absolute, like stage 1's own scripts. The
    stored analysis also exports the cells before ``simplemap``.
    ``keep_counter`` also logs the auto-name counter, for an export that is
    read back (issue #12355)."""

    lines = paired_design_lines(
        gold, gate, port_map, elaborated_path, coalesce=coalesce
    )
    if not coalesce:
        lines.append(f"write_json {yosys_path_token(unmapped_path(json_path))}")
    lines += ["simplemap", "check -assert"]
    lines += (
        write_json_lines(json_path)
        if keep_counter
        else [f"write_json {yosys_path_token(json_path)}"]
    )
    _write_lines(path, lines)


def _write_proof_script(
    path: str, *, miter_path: str, sat_timeout_s: int, merge_cells: bool = False
) -> None:
    """``-set-def-inputs`` makes every module input -- the shared primary
    inputs *and* the shared state bits -- a defined Boolean, so the proof
    covers every state; ``-show-public`` lists the comparison wires so a found
    model names exactly which bits differ. ``merge_cells`` shares identical
    combinational cells across the sides first, assertions excepted: without
    ``opt -noff`` nothing has, and a wide operator then dominates the run."""

    lines = [f"read_json {yosys_path_token(miter_path)}"]
    if merge_cells:
        lines.append("opt_merge * t:$assert %d")
    lines.append(
        "sat -set-def-inputs -prove-asserts -show-public "
        f"-timeout {sat_timeout_s} {MODULE}"
    )
    _write_lines(path, lines)
