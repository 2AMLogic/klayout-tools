"""The ``--subcircuit`` flag rejections :func:`klayout_tools.extract.run_extract`
checks (issue #2245): the two that need no layout at all, and the two that
depend on the resolved layout hierarchy.

Moved verbatim out of ``extract.py`` (file-size ratchet, issue #11236). They
raise :class:`~klayout_tools.extract.ExtractError`; nothing here slices a
netlist, which is :mod:`klayout_tools.extract_subcircuit`'s half.
"""

from __future__ import annotations

from .extract_spef import ExtractError


def validate_subcircuit_flags(
    subcircuit_cell: str | None,
    subcircuit_output: str | None,
    abstract_cell_patterns: tuple[str, ...],
) -> None:
    """The ``--subcircuit`` rejections that need no layout at all (issue
    #2245), checked before the extraction engine runs."""
    if subcircuit_output is not None and subcircuit_cell is None:
        raise ExtractError("--subcircuit-output requires --subcircuit")
    if subcircuit_cell is None:
        return
    if abstract_cell_patterns:
        raise ExtractError(
            "--subcircuit cannot be combined with --abstract-cells -- an "
            "abstracted cell becomes a subcircuit *instance* in the flat "
            "netlist, and an instance carries no position to attribute it to "
            "a sub-cell with (unlike a device, issue #1666). Run the two "
            "modes as separate extractions."
        )
    if not subcircuit_cell.strip():
        raise ExtractError("--subcircuit was given an empty cell name")


def validate_subcircuit_placement(
    subcircuit_cell: str | None, top_cell_name: str, placements: int
) -> None:
    """The ``--subcircuit`` rejections that depend on the resolved layout
    hierarchy (issue #2245) -- see ``docs/cli/extract.md``'s "Sub-circuit
    isolation" section for why each is an error rather than a best guess.

    ``placements`` is :func:`~klayout_tools.extract_subcircuit.cell_placement_
    count`'s result, reported back through ``extract_netlist_from_layout``'s
    ``subcircuit_info`` out-parameter.
    """
    if subcircuit_cell is None:
        return
    if subcircuit_cell == top_cell_name:
        raise ExtractError(
            f"--subcircuit {subcircuit_cell!r} names the top cell itself -- "
            "the flat netlist already is that cell's .SUBCKT; pass a cell "
            "instantiated *below* the top cell"
        )
    if placements == 0:
        raise ExtractError(
            f"--subcircuit {subcircuit_cell!r} names no cell placed under top "
            f"cell {top_cell_name!r} -- pass the name of a cell instantiated "
            "in this layout's hierarchy"
        )
    if placements > 1:
        raise ExtractError(
            f"--subcircuit {subcircuit_cell!r} is placed {placements} times "
            f"under top cell {top_cell_name!r} -- a flat extraction records "
            "only the cell *name* each device came from "
            "(devices[].instance_path, issue #1666), never which of two "
            "sibling placements, so slicing would silently merge every copy's "
            "devices into one .SUBCKT. Extract a layout with a single "
            "placement of it instead"
        )
