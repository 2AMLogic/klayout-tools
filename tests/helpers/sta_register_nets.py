"""Compare a ``klt sta`` script with a session captured before the register
output-net lookup (issue #10689) or the by-group power report (issue #11113)
existed, or before the SPEF evidence gained its current shape: one bulk
correlation lookup with an exempt-count tail (#11351, #11618) and a
loadless-input block (#11618).

Each adds or replaces lines in a session but leaves every other line, and
every captured path row, as it was. The stored captures therefore stay the
sessions that were really run, and the guards that pin them compare the
emitted Tcl without the additions.
"""

from __future__ import annotations

from klayout_tools._sta_driver_evidence import (
    SPEF_LOADLESS_INPUTS_BEGIN as _LOADLESS_INPUTS_BEGIN,
)
from klayout_tools._sta_driver_evidence import (
    SPEF_LOADLESS_INPUTS_END as _LOADLESS_INPUTS_END,
)
from klayout_tools._sta_power_report import report_lines
from klayout_tools._sta_request_diag import SPEF_EXEMPT_NETS_END, SPEF_MISSING_NETS_END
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


def without_post_capture_spef_evidence(lines: list[str]) -> list[str]:
    """``lines`` (a session script) without the two SPEF-evidence additions
    the stored captures predate: the name-correlation block, from its ``set
    klt_spef_nets`` line through the marker that closes it (the exempt-count
    marker issue #11618 appended, or the missing-nets marker in a capture
    taken before that -- issue #11351 replaced the block's per-name
    ``get_nets`` loop), and the loadless-input block issue #11618 appended to
    the post-``read_spef`` driver diagnostics. Both have their own executable
    tests."""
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
    begins = [i for i, line in enumerate(kept) if _LOADLESS_INPUTS_BEGIN in line]
    if begins:
        stop = next(i for i, line in enumerate(kept) if _LOADLESS_INPUTS_END in line)
        kept = kept[: begins[0]] + kept[stop + 1 :]
    return kept
