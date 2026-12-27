"""Compare a ``klt sta`` script with a session captured before the register
output-net lookup (issue #10689) or the by-group power report (issue #11113)
existed.

Each adds lines to a session but leaves every other line, and every captured
path row, as it was. The stored captures therefore stay the sessions that were
really run, and the guards that pin them compare the emitted Tcl without the
additions.
"""

from __future__ import annotations

from klayout_tools._sta_power_report import report_lines
from klayout_tools.post_route_sta_register_nets import (
    note_path_pins,
    path_pin_note_setup_lines,
    register_net_lines,
)


def without_register_net_lookup(lines: list[str]) -> list[str]:
    """``lines`` (a session script or one query's fragment) without exactly
    the lines the lookup emits. Anything else it might have changed stays in,
    so the caller's comparison still fails on it."""
    note = note_path_pins("")
    kept = [line for line in lines if not line.strip().startswith(note)]
    assert kept != lines, "the lookup notes no path end in these lines"
    for block in (path_pin_note_setup_lines(), register_net_lines()):
        if block[0] in kept:
            at = kept.index(block[0])
            assert kept[at : at + len(block)] == block
            del kept[at : at + len(block)]
    return kept


def without_group_report(lines: list[str]) -> list[str]:
    """``lines`` (a session script) without exactly the by-group block that
    follows ``report_power_metric``."""
    block = report_lines()
    at = lines.index(block[0])
    assert lines[at : at + len(block)] == block
    return lines[: at + 1] + lines[at + len(block) :]
