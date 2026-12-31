"""Text rendering for ``klt synthesize``, split out of :mod:`synthesize_cmd`
(size ratchet; the ``pex_text.py`` precedent, issue #5464).

``--format text`` is a courtesy; the JSON envelope is the contract (see
``docs/json-contract.md``). Everything here only formats a report that
:mod:`synthesize_cmd` has already obtained.
"""

from __future__ import annotations

from ..env_provenance import render_path_field
from ..netlist_connectivity_scan import FINDINGS_TEXT_MAX, describe_finding
from .output import render_table


def print_unused_sources(report: dict) -> None:
    """Render the ``sources_unused`` list (issue #10945) -- nothing at all
    when the top used every named source.

    A source the request spelled relatively prints as it was spelled; one
    outside the checkout prints as ``<outside repo>``, through the same
    helper as every other ``{path, scope}`` field. A courtesy rendering of
    the JSON contract, not part of it.
    """
    unused = report.get("sources_unused") or []
    if not unused:
        return
    print(f"sources_unused: {', '.join(render_path_field(entry) for entry in unused)}")


def print_target(target: dict | None) -> None:
    """Render the generic target's ``target`` block (issue #12001) -- nothing
    for a run against a standard-cell library, which has none."""
    if target is None:
        return
    print(f"target: {target['cell_library']} (gates: {' '.join(target['gate_set'])})")
    if target["cells_outside_gate_set"]:
        print(f"  outside gate set: {', '.join(target['cells_outside_gate_set'])}")


def print_sensitivity(block: dict | None) -> None:
    """Render the opt-in ``sensitivity`` block (issue #10226) -- nothing at
    all when the run did not ask for ``--order-sensitivity``.

    The band is the permutations' own ``min``/``median``/``max``; the
    as-written run beside it is the control and is deliberately not folded
    into the band (see ``docs/cli/synthesize.md``, "Declaration-order
    sensitivity"). A variant that failed is named by count here and by
    reason in the JSON block's ``variants[]``.
    """
    if block is None:
        return
    print()
    print(
        f"order_sensitivity: n={block.get('n')} seed={block.get('seed')} "
        f"status={block['status']} "
        f"movable_declarations={block.get('movable_declarations')}"
    )
    if block.get("reason"):
        print(f"  reason: {block['reason']}")
    if block.get("modules_not_permuted"):
        print(f"  modules_not_permuted: {', '.join(block['modules_not_permuted'])}")
    as_written = block.get("as_written") or {}
    for metric in ("instance_count", "area_um2"):
        band = block.get(metric)
        print(
            f"  {metric}: as_written={_cell(as_written.get(metric))} "
            f"band={_band_text(band)}"
        )
    if block.get("failed"):
        variants = block["variants"]
        print(
            f"  variants failed, excluded from the band: {block['failed']} of "
            f"{len(variants)} (see sensitivity.variants[])"
        )


def _band_text(band: dict | None) -> str:
    if band is None:
        return "none"
    return (
        f"[{_cell(band['min'])}, {_cell(band['median'])}, {_cell(band['max'])}] "
        "(min/median/max)"
    )


def _print_arithmetic(arithmetic: dict) -> None:
    """Render the `arithmetic` per-candidate sweep as a text table.

    A courtesy rendering of the JSON contract, not part of it -- see
    ``docs/json-contract.md``.
    """
    print()
    print(
        f"arithmetic: mode={arithmetic['mode']} "
        f"requested={arithmetic['requested']} "
        f"status={arithmetic['status']} "
        f"selected={arithmetic['selected_architecture']}"
    )
    if arithmetic["adder_widths"]:
        widths = ", ".join(str(width) for width in arithmetic["adder_widths"])
        print(f"  substituted $add widths: {widths}")
    if arithmetic["reason"]:
        print(f"  reason: {arithmetic['reason']}")

    rows = []
    for candidate in arithmetic["candidates"]:
        measured = candidate["measured"] or {}
        rows.append(
            (
                candidate["architecture"],
                _cell(candidate["prefix_cells"]),
                _cell(candidate["logic_levels"]),
                _cell(measured.get("instance_count")),
                _cell(measured.get("area_um2")),
                _cell(measured.get("delay_ns")),
                _cell(measured.get("meets_constraint")),
                _cell(measured.get("scope")),
                candidate["disqualified_reason"] or "-",
            )
        )
    render_table(
        (
            "architecture",
            "cells",
            "levels",
            "instances",
            "area_um2",
            "delay_ns",
            "meets",
            "scope",
            "disqualified",
        ),
        rows,
        left_aligned={0, 7, 8},
    )


def _cell(value: object) -> str:
    if value is None:
        return "-"
    if isinstance(value, float):
        return f"{value:.4f}"
    return str(value)


def print_structural(structural: dict) -> None:
    """The ``structural:`` summary line, then (issue #11674) the open-input
    counts, each finding up to ``FINDINGS_TEXT_MAX`` and ``(+N more)``, and
    the cell types the scan could not check."""
    print()
    print(
        f"structural: has_critical={structural['has_critical']} "
        f"latches={structural['latches']} "
        f"(expected={structural['expected_latches']}, "
        f"unexpected={structural['unexpected_latches']}) "
        f"comb_loops={structural['comb_loops']} "
        f"multi_driven={structural['multi_driven']} "
        f"open_input_pins={structural['open_input_pins']} "
        f"undriven_nets={structural['undriven_nets']}"
    )
    findings = structural["open_inputs"]
    for finding in findings[:FINDINGS_TEXT_MAX]:
        print(f"  {describe_finding(finding)}")
    if len(findings) > FINDINGS_TEXT_MAX:
        print(f"  (+{len(findings) - FINDINGS_TEXT_MAX} more)")
    if structural["unchecked_cells"]:
        print(
            "  unchecked cells (pin directions not found, so neither checked "
            f"nor trusted): {', '.join(structural['unchecked_cells'])}"
        )
