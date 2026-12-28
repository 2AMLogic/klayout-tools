"""Emit OpenSTA's constraint-completeness query and parse its records.

The ``constraint_completeness`` block of a ``klt sta`` response (issue
#2780): one ``sta::check_timing_cmd`` call per check, marker-delimited
output, and the parser that turns it into ``{status, count, sample,
truncated, reason}`` per check. Split out of ``post_route_sta.py`` (per-file
size ratchet) by issue #10193, which added the generated-clock port
exclusion.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from ._sta_request_diag import extract_block as _extract_block
from ._tcl import tcl_literal

#: Issue #2780: brackets the per-session constraint-completeness query
#: (:func:`_constraint_completeness_lines`). One ``CHECK\t<check>\t<total>``
#: row per check, followed by at most :data:`_COMPLETENESS_SAMPLE_LIMIT`
#: ``ITEM\t<check>\t<pin>`` rows naming that check's offending pins, or a
#: single ``ERROR\t<check>\t<message>`` row when the engine query itself
#: failed. Parsed by :func:`_parse_constraint_completeness`.
_COMPLETENESS_BEGIN = "===KLT_STA_CONSTRAINT_COMPLETENESS_BEGIN==="
_COMPLETENESS_END = "===KLT_STA_CONSTRAINT_COMPLETENESS_END==="
#: Upper bound on how many offending pin names each completeness check
#: echoes into its ``sample`` -- the ``count`` is always the engine's full
#: total, and ``truncated`` says when the sample is shorter than it.
_COMPLETENESS_SAMPLE_LIMIT = 20
#: ``check name -> sta::check_timing_cmd`` positional flags, in the engine's
#: own argument order (``no_input_delay no_output_delay reg_multiple_clks
#: reg_no_clks unconstrained_endpoints loops generated_clks``, verified on
#: OpenROAD ``26Q3-1510-g6cb3f2b704``). Exactly one flag is set per call so
#: every returned record belongs to that one check -- the engine's
#: human-readable message (the record's first element) is never parsed;
#: only the pin names after it are used.
_COMPLETENESS_CHECKS = (
    ("unconstrained_endpoints", "0 0 0 0 1 0 0"),
    ("unclocked_registers", "0 0 0 1 0 0 0"),
)


def _constraint_completeness_lines(clock_ports: Sequence[str] = ()) -> list[str]:
    """Per-session constraint-completeness query, marker-delimited (issue
    #2780).

    Calls OpenSTA's own ``sta::check_timing_cmd`` -- the structured engine
    query behind ``check_setup`` -- once per check in
    :data:`_COMPLETENESS_CHECKS`, with exactly that one check enabled. The
    command returns a list of records, each ``{message pin pin ...}``; this
    script discards the message and emits the pin names, so identities come
    from the engine's own object list, never from scraping a warning line.
    ``count`` is the full number of pins the engine returned, less the
    ``clock_ports`` below; only the sample is capped at
    :data:`_COMPLETENESS_SAMPLE_LIMIT`.

    ``clock_ports`` (issue #10193) names the session's generated-clock
    ports. Before ``unconstrained_endpoints`` is counted, each is removed
    from the engine's pin list and named in a ``CLOCK_PORT`` row
    (:func:`_clock_port_filter_lines`), so a forwarded clock needs no
    data-style output delay to count as constrained. No ports, no such
    lines: every other session's Tcl is byte-identical.

    Each check is ``catch``-wrapped on its own: an engine whose
    ``check_timing_cmd`` is missing or takes a different argument list
    yields an ``ERROR`` row for that check (reported as ``status:
    "unavailable"``), never a fabricated zero. Tabs/newlines inside a pin
    name or an error message are flattened to spaces so every row stays one
    tab-separated line."""
    checks = " ".join(f"{name} {{{flags}}}" for name, flags in _COMPLETENESS_CHECKS)
    last = _COMPLETENESS_SAMPLE_LIMIT - 1
    return [
        f'puts "{_COMPLETENESS_BEGIN}"',
        f"foreach {{klt_cc_check klt_cc_flags}} {{{checks}}} {{",
        "    if {[catch {",
        "        set klt_cc_pins {}",
        "        foreach klt_cc_record [sta::check_timing_cmd {*}$klt_cc_flags] {",
        "            lappend klt_cc_pins {*}[lrange $klt_cc_record 1 end]",
        "        }",
        *_clock_port_filter_lines("unconstrained_endpoints", clock_ports),
        '        puts "CHECK\\t$klt_cc_check\\t[llength $klt_cc_pins]"',
        f"        foreach klt_cc_pin [lrange $klt_cc_pins 0 {last}] {{",
        '            puts "ITEM\\t$klt_cc_check\\t'
        '[string map [list \\n { } \\t { }] $klt_cc_pin]"',
        "        }",
        "    } klt_cc_error]} {",
        '        puts "ERROR\\t$klt_cc_check\\t'
        '[string map [list \\n { } \\t { }] $klt_cc_error]"',
        "    }",
        "}",
        f'puts "{_COMPLETENESS_END}"',
    ]


#: One ``CLOCK_PORT\t<check>\t<port>`` row per generated-clock port that the
#: engine listed under ``check`` and the session then removed from it.
_CLOCK_PORT_ROW = "CLOCK_PORT"


def _clock_port_filter_lines(check: str, ports: Sequence[str]) -> list[str]:
    """Tcl, indented for the ``catch`` block of
    :func:`_constraint_completeness_lines`, that removes the generated-clock
    ``ports`` from ``$klt_cc_pins`` of ``check`` before its count and sample
    are printed (issue #10193).

    OpenSTA lists an output port among its unconstrained endpoints whenever
    no output delay bounds it, a port carrying a generated clock included.
    That port is a clock, not a data endpoint; the only delay that clears
    the engine's own check is a data-style output delay on the clock itself,
    which times the clock as data and measures nothing. Each port the engine
    listed is named in a ``CLOCK_PORT`` row, in declaration order, so the
    exclusion is reported and never silent; an ordinary output is never
    matched, and no other check is touched. Plain ``foreach``/``lsearch``
    with one pattern: the engine's Tcl 8.6 ``lsearch`` takes no list of
    patterns. No lines without ports."""
    if not ports:
        return []
    names = " ".join(tcl_literal(port) for port in ports)
    return [
        f'        if {{$klt_cc_check eq "{check}"}} {{',
        # `[list ...]` with bare quoted words: inside braces a backslash
        # would survive, so a bus-bit port (`clk_out\[0\]`) would not match.
        f"            set klt_cc_clock_ports [list {names}]",
        "            foreach klt_cc_port $klt_cc_clock_ports {",
        "                if {[lsearch -exact $klt_cc_pins $klt_cc_port] >= 0} {",
        f'                    puts "{_CLOCK_PORT_ROW}\\t$klt_cc_check\\t$klt_cc_port"',
        "                }",
        "            }",
        "            set klt_cc_kept {}",
        "            foreach klt_cc_pin $klt_cc_pins {",
        "                if {[lsearch -exact $klt_cc_clock_ports $klt_cc_pin] < 0} {",
        "                    lappend klt_cc_kept $klt_cc_pin",
        "                }",
        "            }",
        "            set klt_cc_pins $klt_cc_kept",
        "        }",
    ]


def _excluded_clock_ports(block: str, check: str) -> list[str]:
    """The ports :func:`_clock_port_filter_lines` removed from ``check``, in
    declaration order."""
    return [
        parts[2]
        for line in block.splitlines()
        if len(parts := line.split("\t")) == 3
        and parts[0] == _CLOCK_PORT_ROW
        and parts[1] == check
        and parts[2]
    ]


def _unavailable_completeness_check(reason: str) -> dict[str, Any]:
    return {
        "status": "unavailable",
        "count": None,
        "sample": [],
        "truncated": None,
        "reason": reason,
    }


def _parse_constraint_completeness(stdout: str) -> dict[str, Any]:
    """The ``constraint_completeness`` block for one session (issue #2780),
    parsed from :func:`_constraint_completeness_lines`' marker-delimited
    output.

    Each check in :data:`_COMPLETENESS_CHECKS` becomes
    ``{status, count, sample, truncated, reason}``:

    - ``"ok"`` -- the engine query ran: ``count`` is the engine's full
      total (``0`` only when the engine returned no offending pin),
      ``sample`` the first :data:`_COMPLETENESS_SAMPLE_LIMIT` pin names in
      engine order, ``truncated`` whether ``sample`` is shorter than
      ``count``.
    - ``"unavailable"`` -- the block is absent, the engine query failed
      (``ERROR`` row), or the rows are malformed (missing/duplicate
      ``CHECK`` row, non-integer count, an ``ITEM`` count that disagrees
      with the total and the sample cap). ``count``/``truncated`` are
      ``null`` and ``reason`` says why -- a check that did not run never
      reports ``0``.

    ``unconstrained_endpoints`` also carries ``clock_ports`` (issue
    #10193) whenever the engine listed a declared generated-clock port
    there: those names, removed from ``count`` and ``sample`` by
    :func:`_clock_port_filter_lines`. The key is absent when none was
    removed.

    Lines that are not ``CHECK``/``ITEM``/``ERROR`` rows (stray engine
    warnings interleaved in stdout) are ignored; they can never become an
    identity.

    The roll-up ``status`` is ``"incomplete"`` when any check that ran
    reported at least one offending pin, ``"complete"`` when every check ran
    and reported none, and ``"unknown"`` otherwise (no check found a gap
    but at least one could not run)."""
    names = [name for name, _flags in _COMPLETENESS_CHECKS]
    block = _extract_block(stdout, _COMPLETENESS_BEGIN, _COMPLETENESS_END)
    checks: dict[str, dict[str, Any]]
    if block is None:
        reason = "constraint-completeness records absent from engine output"
        checks = {name: _unavailable_completeness_check(reason) for name in names}
    else:
        checks = {name: _parse_completeness_check(block, name) for name in names}

    statuses = [check["status"] for check in checks.values()]
    if any(check["status"] == "ok" and check["count"] > 0 for check in checks.values()):
        overall = "incomplete"
    elif all(status == "ok" for status in statuses):
        overall = "complete"
    else:
        overall = "unknown"
    return {
        "status": overall,
        **checks,
        "sample_limit": _COMPLETENESS_SAMPLE_LIMIT,
    }


def _completeness_rows(
    block: str, name: str
) -> tuple[list[str], list[str], str | None]:
    """``(totals, items, error)`` -- the ``CHECK`` totals and ``ITEM`` pin
    names the completeness block carries for check ``name``, or a non-null
    ``error`` reason on an engine ``ERROR`` row or a malformed row. Rows of
    any other kind or check are ignored."""
    totals: list[str] = []
    items: list[str] = []
    for line in block.splitlines():
        parts = line.split("\t")
        if len(parts) < 2 or parts[1] != name:
            continue
        if parts[0] == "ERROR":
            message = "\t".join(parts[2:]).strip()
            return totals, items, f"engine {name} query failed: {message}"
        if parts[0] not in ("CHECK", "ITEM"):
            continue
        if len(parts) != 3 or not parts[2]:
            return totals, items, f"malformed {name} record: {line!r}"
        (totals if parts[0] == "CHECK" else items).append(parts[2])
    return totals, items, None


def _parse_completeness_check(block: str, name: str) -> dict[str, Any]:
    """One check's record from the completeness block -- see
    :func:`_parse_constraint_completeness`."""
    totals, items, error = _completeness_rows(block, name)
    if error is not None:
        return _unavailable_completeness_check(error)
    if not totals:
        return _unavailable_completeness_check(f"no {name} total in engine output")
    if len(totals) > 1:
        return _unavailable_completeness_check(
            f"duplicate {name} totals in engine output: {totals!r}"
        )
    total_text = totals[0]
    if re.fullmatch(r"[0-9]+", total_text) is None:
        return _unavailable_completeness_check(
            f"malformed {name} total: {total_text!r}"
        )
    count = int(total_text)
    if len(items) != min(count, _COMPLETENESS_SAMPLE_LIMIT):
        return _unavailable_completeness_check(
            f"{name} sample has {len(items)} pin(s) for a total of {count} "
            f"(sample limit {_COMPLETENESS_SAMPLE_LIMIT})"
        )
    return {
        "status": "ok",
        "count": count,
        "sample": items,
        "truncated": count > len(items),
        "reason": None,
        **(
            {"clock_ports": excluded}
            if (excluded := _excluded_clock_ports(block, name))
            else {}
        ),
    }
