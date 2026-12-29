"""Compare a ``klt sta`` script with a session captured before the register
output-net lookup (issue #10689) or the by-group power report (issue #11113)
existed, before the SPEF correlation and driver connectivity probes gained
their current shape (#11351, #11618), or before the clock-port check (#11853).

Each adds or replaces lines in a session but leaves every other line, and
every captured path row, as it was. The stored captures therefore stay the
sessions that were really run, and the guards that pin them compare the
emitted Tcl without the additions.
"""

from __future__ import annotations

from collections.abc import Sequence

from klayout_tools import post_route_sta as sta
from klayout_tools._sta_driver_evidence import (
    SPEF_LOADLESS_INPUTS_BEGIN,
    SPEF_LOADLESS_INPUTS_END,
)
from klayout_tools._sta_power_report import report_lines
from klayout_tools._sta_request_diag import SPEF_EXEMPT_NETS_END, SPEF_MISSING_NETS_END
from klayout_tools.post_route_sta_port_check import clock_port_check_lines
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


def without_clock_port_check(
    lines: list[str], ports: Sequence[str] = ("clk",)
) -> list[str]:
    """``lines`` (a session script) without exactly the check of the clock
    ``ports`` that precedes the first ``create_clock``."""
    block = clock_port_check_lines(ports)
    at = lines.index(block[0])
    assert lines[at : at + len(block)] == block
    return lines[:at] + lines[at + len(block) :]


def without_post_capture_spef_evidence(lines: list[str]) -> list[str]:
    """Remove the correlation and driver evidence blocks that changed after
    the capture. Their executable Tcl tests cover the current probes."""
    start = next(
        i for i, line in enumerate(lines) if line.startswith("set klt_spef_nets ")
    )
    closers = (SPEF_EXEMPT_NETS_END, SPEF_MISSING_NETS_END)
    stop = max(
        i
        for i, line in enumerate(lines)
        if i > start and any(closer in line for closer in closers)
    )
    kept = lines[:start] + lines[stop + 1 :]
    for begin, end in (
        (sta._FLOATING_DRIVERS_BEGIN, sta._FLOATING_DRIVERS_END),
        (sta._DRIVER_NETS_BEGIN, sta._DRIVER_NETS_END),
        (SPEF_LOADLESS_INPUTS_BEGIN, SPEF_LOADLESS_INPUTS_END),
    ):
        opening = f'puts "{begin}"'
        if begin == SPEF_LOADLESS_INPUTS_BEGIN and opening not in kept:
            continue  # The capture predates this block.
        start = kept.index(opening)
        stop = kept.index(f'puts "{end}"', start)
        del kept[start : stop + 1]
    return kept
