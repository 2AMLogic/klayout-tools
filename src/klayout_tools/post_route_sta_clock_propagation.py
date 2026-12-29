"""Emit OpenSTA clock-propagation queries and parse their count and latency evidence.

A request may declare several port clocks (``constraints.clocks``, issue
#4241); every one of them is marked propagated, so every one of them is
evidenced (issue #10480): :func:`evidence_lines` emits one sink-count query
per port clock and :func:`response_block` reports each clock's own count and
latency under ``clock_propagation.by_clock``, next to the primary clock's
figures in the block's original three fields.

The count is the engine's answer for that clock alone. The latency rows are
whatever ``report_clock_latency`` prints under the clock's section, and on
the pinned build that is not always that clock's own tree: an input delay
relative to one clock on another clock's port makes the engine list the second
clock's sink pins under the first as well. The scalar ``input_delay_ns`` skips
every declared clock port for that reason (issue #10494); an explicit
``input_delays`` entry on a secondary clock port still has this effect.
"""

from __future__ import annotations

import re
from typing import Any

from ._sta_request_diag import extract_block as _extract_block
from ._tcl import tcl_literal as _tcl_literal

#: Issue #2739: brackets the ``report_clock_latency -digits 6`` dump a
#: ``propagated_clock`` request emits after ``set_propagated_clock`` (and,
#: when present, after ``read_spef``) -- evidence of what propagation
#: actually reached. Per clock: a ``Clock <name>`` header line, then one
#: (min-column) and one continuation (max-column) ``network latency <pin>``
#: row for the **min- and max-latency sink of each transition pair** -- the
#: extremes the report names, not one row per sink (issue #7417: on a
#: many-flop tree only those two pins per table ever print, so the rows can
#: never yield the sink count; that comes from
#: :func:`_clock_sink_count_lines`). A header can appear on its own even
#: when the clock reaches register pins.
_CLOCK_LATENCY_BEGIN = "===KLT_STA_CLOCK_LATENCY_BEGIN==="
_CLOCK_LATENCY_END = "===KLT_STA_CLOCK_LATENCY_END==="
#: ``report_clock_latency``'s per-clock section header (``Clock clk``).
_CLOCK_SECTION_RE = re.compile(r"^Clock (\S+)$")
#: One ``network latency <pin>`` row: the min-column value on the row
#: OpenSTA prints for the sink, and the max-column value on the continuation
#: line it indents under the same pin -- one regex captures both.
_NETWORK_LATENCY_RE = re.compile(r"^\s*([-+0-9.eE]+)\s+network latency (.+?)\s*$")
#: Upper bound on how many clock-sink pin names the parsed evidence echoes
#: into ``clock_propagation.clock_sinks_sample`` -- a diagnostic sample of
#: the pins the latency report names, not an exhaustive list (a real CTS
#: tree reaches thousands of clock pins; the exhaustive number is the
#: engine-queried ``clock_sinks``, issue #7417).
_CLOCK_SINK_SAMPLE_LIMIT = 20
#: Issue #7417: brackets :func:`_clock_sink_count_lines` -- the engine
#: query that counts the request clock's sink pins, so
#: ``clock_propagation.clock_sinks`` is the true sink count rather than the
#: number of pins the latency report happens to name.
_CLOCK_SINK_COUNT_BEGIN = "===KLT_STA_CLOCK_SINK_COUNT_BEGIN==="
_CLOCK_SINK_COUNT_END = "===KLT_STA_CLOCK_SINK_COUNT_END==="
#: What every sink-count marker starts with, whichever clock it brackets
#: (:func:`sink_count_markers`): a stdout without it predates the count query.
_CLOCK_SINK_COUNT_STEM = "===KLT_STA_CLOCK_SINK_COUNT"
#: The one parseable row inside the sink-count block: the count itself. An
#: ``KLT_STA_CLOCK_SINK_COUNT_ERROR <msg>`` row (the ``catch`` arm) matches
#: nothing and parses as unknown.
_CLOCK_SINK_COUNT_RE = re.compile(r"^KLT_STA_CLOCK_SINK_COUNT (\d+)$")
#: The two non-``None`` ``clock_skew_basis`` values (issue #11856).
SKEW_IN_SLACKS = "propagated_in_slacks"
SKEW_NOT_IN_SLACKS = "propagated_not_in_slacks"


def skew_fields(metrics: dict[str, Any], propagated_clock: bool) -> dict[str, Any]:
    """``clock_skew_ns`` and ``clock_skew_basis`` of one session (issue #11856).

    ``report_clock_skew_metric`` computes the figure from arrivals propagated
    through the clock network (gate and wire delays) in either clock mode, so
    under an ideal clock the reported slacks were not timed with it. The basis
    says which case applies; it is ``None`` exactly when the figure is."""
    skew = metrics.get("clock__skew__setup")
    if skew is None:
        return {"clock_skew_ns": None, "clock_skew_basis": None}
    basis = SKEW_IN_SLACKS if propagated_clock else SKEW_NOT_IN_SLACKS
    return {"clock_skew_ns": round(skew, 5), "clock_skew_basis": basis}


def port_clocks(clock_port: str, clock_extras: dict[str, Any] | None) -> list[str]:
    """Every port clock of a request, primary first: the names
    ``clock_targets.clocks[].port`` echoes, and the keys of
    ``clock_propagation.by_clock``. Generated clocks (evidenced in the
    ``generated_clocks`` response block) and virtual clocks (no tree, never
    marked propagated) are not port clocks."""
    return [clock_port, *(c["port"] for c in (clock_extras or {}).get("clocks", []))]


def _propagated_clock_lines(clock_port: str) -> list[str]:
    """Quote the clock name so Tcl preserves literal bus brackets and spaces (#5708)."""
    return [f"set_propagated_clock [get_clocks {_tcl_literal(clock_port)}]"]


def sink_count_markers(index: int) -> tuple[str, str]:
    """The ``(begin, end)`` markers of the sink-count block for the port
    clock at declaration *index* (issue #10480). The primary clock (``0``)
    keeps the issue #7417 markers, so a single-clock session's Tcl and stdout
    are unchanged; a later clock's markers carry its index. The index, not
    the position of a block among the blocks that survived, is what pairs a
    count with its clock -- a lost block can never hand its neighbour's
    count to the wrong clock -- and it keeps caller-supplied clock names
    (brackets and spaces are legal in them) out of the parsed stream."""
    if index == 0:
        return _CLOCK_SINK_COUNT_BEGIN, _CLOCK_SINK_COUNT_END
    return (
        f"{_CLOCK_SINK_COUNT_STEM}_{index}_BEGIN===",
        f"{_CLOCK_SINK_COUNT_STEM}_{index}_END===",
    )


def _clock_latency_lines() -> list[str]:
    """Marker-delimited ``report_clock_latency -digits 6`` (issue #2739) --
    evidence of what propagation actually reached: one ``Clock <name>``
    section per clock, ``network latency <pin>`` rows for the min- and
    max-latency sink of each transition pair (the extremes, not every
    sink -- issue #7417; the sink *count* comes from
    :func:`_clock_sink_count_lines`, which runs right after this block).
    Emitted after any ``read_spef`` and before the timing metrics, so the
    latencies it reports reflect the same parasitics the timing numbers
    do. The separate sink-count query also covers clocks for which the
    latency report prints only a header.
    Wrapped in ``catch`` so an OpenSTA build without the command degrades
    the evidence to ``unknown`` rather than aborting the run (the same
    degradation :func:`_parasitic_annotation_lines` established)."""
    return [
        f'puts "{_CLOCK_LATENCY_BEGIN}"',
        "catch {report_clock_latency -digits 6} klt_clock_latency_msg",
        f'puts "{_CLOCK_LATENCY_END}"',
    ]


def _clock_sink_count_lines(clock_port: str, index: int = 0) -> list[str]:
    """Marker-delimited count of *clock_port*'s sink pins (issue #7417) --
    OpenSTA's own ``all_registers -clock [get_clocks <clock_port>]
    -clock_pins`` enumeration, so ``clock_propagation.clock_sinks`` is the
    true number of register clock pins the clock network drives (through
    the CTS buffers), never the count of pins ``report_clock_latency``
    happens to name (its per-transition tables print only the min- and
    max-latency sink, so that count under-reports every real tree --
    live-verified on the pinned build: 4 flops behind buffers -> count 4
    while the latency report named no pin at all; a clock reaching no flop
    -> count 0).

    The ``get_clocks`` result is checked to be exactly one clock first: a
    miss warns (STA-0351) and returns an *empty* collection, and
    ``all_registers -clock {}`` silently drops the filter and would count
    every register in the design -- so the guard turns that into the
    ``catch`` arm's ``KLT_STA_CLOCK_SINK_COUNT_ERROR`` row
    (:func:`_parse_clock_sink_count` -> unknown) instead of a wrong
    number. Error text is flattened to one line (the
    :func:`_constraint_completeness_lines` convention) so a newline in an
    engine message can never inject a parseable count row.

    *index* is the clock's position among the request's port clocks; it
    selects the block's markers (:func:`sink_count_markers`) and nothing
    else."""
    begin, end = sink_count_markers(index)
    return [
        f'puts "{begin}"',
        "if {[catch {",
        f"        set klt_sink_clks [get_clocks {_tcl_literal(clock_port)}]",
        "        if {[llength $klt_sink_clks] != 1} {",
        '            error "get_clocks did not name exactly one clock"',
        "        }",
        "        llength [all_registers -clock $klt_sink_clks -clock_pins]",
        "    } klt_sink_msg]} {",
        '        puts "KLT_STA_CLOCK_SINK_COUNT_ERROR '
        '[string map [list \\n { } \\t { }] $klt_sink_msg]"',
        "    } else {",
        '        puts "KLT_STA_CLOCK_SINK_COUNT $klt_sink_msg"',
        "    }",
        f'puts "{end}"',
    ]


def evidence_lines(clock_ports: list[str]) -> list[str]:
    """The propagated-clock evidence of one session: the latency dump (which
    already carries a section per clock), then one sink-count query per port
    clock in declaration order, each under its own index."""
    lines = _clock_latency_lines()
    for index, clock_port in enumerate(clock_ports):
        lines += _clock_sink_count_lines(clock_port, index)
    return lines


def response_block(stdout: str, clock_ports: list[str]) -> dict[str, Any]:
    """The response's ``clock_propagation`` block for *clock_ports* (primary
    first, issue #10480): ``by_clock`` maps every port clock to its own
    :func:`_parse_clock_latency` evidence, ``clock`` names the primary clock,
    and the three original fields repeat ``by_clock[clock]`` -- what they
    have always described. Reordering the request's clocks changes ``clock``
    and those three fields, never a ``by_clock`` entry of a session that ran
    the count queries; on a stdout with none, only the primary clock keeps
    the marker-less zero (:func:`_parse_clock_latency`)."""
    by_clock = {
        name: _parse_clock_latency(stdout, name, index)
        for index, name in enumerate(clock_ports)
    }
    primary = by_clock[clock_ports[0]]
    return {
        "clock": clock_ports[0],
        **primary,
        "clock_sinks_sample": list(primary["clock_sinks_sample"]),
        "by_clock": by_clock,
    }


def _parse_clock_latency(
    stdout: str, clock_name: str, index: int = 0
) -> dict[str, Any]:
    """One clock's ``clock_propagation`` evidence (issue #2739), parsed from
    one session's :data:`_CLOCK_LATENCY_BEGIN`/:data:`_CLOCK_LATENCY_END`
    ``report_clock_latency`` dump and the sink-count query the script ran for
    the port clock at declaration *index* (:func:`sink_count_markers`; the
    primary clock by default):

    - ``clock_sinks`` -- the number of clock sink pins the engine's own
      ``all_registers -clock ... -clock_pins`` enumeration returned (issue
      #7417: the latency report names only the min-/max-latency pin per
      transition table, so its distinct-pin count under-reports every
      real tree and is never used for this field). ``0`` is the explicit
      "propagation could not be established" signal -- the count query
      returned zero (a clock reaching no clock pin), or, on a
      count-marker-less stdout (an older capture), the primary clock's
      section header printed with no ``network latency`` row under it.
      ``None`` means unknown. A failed or incomplete count query yields
      ``None`` even when the latency section consists only of its header,
      and so does a later clock (*index* > 0) on a marker-less stdout: the
      engine can print a bare header for a clock that does reach registers.
    - ``max_network_latency_ns`` -- the worst ``network latency`` value the
      section reports (the max-column continuation values included);
      ``None`` when there are no sinks (or the section is absent).
    - ``clock_sinks_sample`` -- the pin names the latency report names
      (the per-transition min/max extremes), capped at
      :data:`_CLOCK_SINK_SAMPLE_LIMIT` (a diagnostic sample, mirroring the
      SPEF missing-nets sample, not an exhaustive list and not every
      sink).

    A request clock whose section is absent is ``unknown``, never ``0``:
    ``create_clock`` already failed the session for a missing clock port,
    so absence here means the evidence command itself did not run -- not
    that the tree is empty.
    """
    block = _extract_block(stdout, _CLOCK_LATENCY_BEGIN, _CLOCK_LATENCY_END)
    section_seen, rows = (
        _clock_latency_rows(block, clock_name) if block is not None else (False, [])
    )
    seen: set[str] = set()
    sample: list[str] = []
    for _latency_s, pin in rows:
        if pin not in seen:
            seen.add(pin)
            if len(sample) < _CLOCK_SINK_SAMPLE_LIMIT:
                sample.append(pin)
    max_latency = _max_network_latency(rows)
    clock_sinks = _parse_clock_sink_count(stdout, index)
    # The marker-less fallback is the primary clock's reading of a stdout
    # with no count query at all. Such a session never counted a later
    # clock, and one that counted any clock leaves an uncounted clock unknown.
    if (
        clock_sinks is None
        and index == 0
        and section_seen
        and not rows
        and _CLOCK_SINK_COUNT_STEM not in stdout
    ):
        clock_sinks = 0
    return {
        "clock_sinks": clock_sinks,
        "max_network_latency_ns": (
            round(max_latency, 6) if max_latency is not None else None
        ),
        "clock_sinks_sample": sample,
    }


def _parse_clock_sink_count(stdout: str, index: int = 0) -> int | None:
    """The sink count of the port clock at declaration *index* from its
    :func:`_clock_sink_count_lines` marker block: the integer on the
    ``KLT_STA_CLOCK_SINK_COUNT <n>`` row, or ``None`` when the block is
    absent (a marker-less stdout from an older stub/capture, or a session
    that never reached this clock's query), carries only the ``catch`` arm's
    ``KLT_STA_CLOCK_SINK_COUNT_ERROR`` row, or holds no parseable count --
    unknown, never a guess and never another clock's count."""
    block = _extract_block(stdout, *sink_count_markers(index))
    if block is None:
        return None
    for line in block.splitlines():
        count = _CLOCK_SINK_COUNT_RE.match(line.rstrip())
        if count is not None:
            return int(count.group(1))
    return None


def _clock_latency_rows(
    block: str, clock_name: str
) -> tuple[bool, list[tuple[str, str]]]:
    """``(section_seen, rows)`` for *clock_name* in a ``report_clock_latency``
    block: whether the clock's section header appeared at all, and the
    ``(latency, pin)`` string pairs of every ``network latency`` row under
    it, in report order (duplicates across rise/fall tables kept)."""
    rows: list[tuple[str, str]] = []
    section_seen = False
    current_section: str | None = None
    for line in block.splitlines():
        header = _CLOCK_SECTION_RE.match(line.rstrip())
        if header:
            current_section = header.group(1)
            section_seen = section_seen or current_section == clock_name
            continue
        if current_section != clock_name:
            continue
        row = _NETWORK_LATENCY_RE.match(line.rstrip())
        if row is not None:
            latency_s, pin = row.groups()
            rows.append((latency_s, pin))
    return section_seen, rows


def _max_network_latency(rows: list[tuple[str, str]]) -> float | None:
    """The largest parseable latency among *rows* (see
    :func:`_clock_latency_rows`), or ``None`` when none parses."""
    max_latency: float | None = None
    for latency_s, _pin in rows:
        try:
            latency = float(latency_s)
        except ValueError:
            continue
        if max_latency is None or latency > max_latency:
            max_latency = latency
    return max_latency
