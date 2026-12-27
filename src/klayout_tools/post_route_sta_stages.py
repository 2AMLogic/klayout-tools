"""Per-stage delay breakdown of ``klt sta``'s reported worst paths (issue
#5783): the Tcl that makes the engine re-report the one worst path each side
already selected, and the parser that turns that report into the ``stages``
list attached to ``worst_setup_path`` / ``worst_hold_path``.

Split out of :mod:`klayout_tools.post_route_sta` for the same reason
:mod:`klayout_tools.post_route_sta_path_groups` was: that module sits exactly
at its ``file-size-baseline.json`` ceiling, so this feature's additions land
here and ``post_route_sta`` keeps only call-site changes (with
:func:`_worst_path_lines` moved here unchanged and re-imported under the same
name, so ``post_route_sta._worst_path_lines`` references keep working).
``post_route_sta`` re-imports every name it uses.

The engine mechanism, verified live (OpenROAD 26Q3-1510, 2026-11-16): the
worst-path block (:func:`_worst_path_lines`) and the stage query below both
run ``find_timing_paths -path_delay <side> -group_path_count 1
-endpoint_path_count 1`` in the same session with the same constraints, so
re-reducing it to the minimum-slack path end selects the same path the
worst-path record already reports (the attach step re-checks that equality
via the slack-consistency gate rather than assuming it). The per-side stage
report is then ``report_checks`` pinned to *that* path's endpoint, so the
table cannot drift to another path: its rows are cut at the record's own
``startpoint``/``endpoint`` pins, and a table whose arrival/required times do
not reproduce the record's ``slack_ns`` is reported as ``unavailable``,
never attached.
"""

from __future__ import annotations

import re
from typing import Any

from ._sta_request_diag import extract_block as _extract_block
from .post_route_sta_errors import PostRouteStaError as PostRouteStaError
from .post_route_sta_path_groups import (
    _SLACK_CONSISTENCY_TOL_NS,
    _WORST_PATHS_BEGIN,
    _WORST_PATHS_END,
)
from .post_route_sta_register_nets import note_path_pins

#: Issue #5783: brackets the per-side worst-path stage reports
#: (:func:`_worst_path_stage_lines`), emitted only when the request set
#: ``constraints.report_path_stages`` -- so an unrequested session prints
#: nothing between these markers and its stdout is unchanged. Issue #11198:
#: the block also carries the session's unit scales (``UNITS`` row).
_PATH_STAGES_BEGIN = "===KLT_STA_PATH_STAGES_BEGIN==="
_PATH_STAGES_END = "===KLT_STA_PATH_STAGES_END==="

#: Tab-delimited row bracketing one side's ``report_checks`` output inside
#: the stage block: ``PATH_STAGES\t<max|min>\tBEGIN`` / ``...\tEND``.
_PATH_STAGES_ROW = "PATH_STAGES"

#: Issue #11198: the row every stage block opens with, the engine's own
#: unit scales (``::sta::unit_scale``, Farads and seconds) as the two
#: strings that command printed, empty when it is unavailable:
#: ``UNITS\t<capacitance_scale_F>\t<time_scale_s>``.
STAGE_UNITS_ROW = "UNITS"

#: The ``-fields`` every stage query asks ``report_checks`` for (issue
#: #11198): the three extra leading columns ``fanout``, ``capacitance`` and
#: ``slew``. Blank on rows they do not apply to; a blank column is ``null``.
STAGE_FIELDS = "fanout capacitance slew"


def units_lines() -> list[str]:
    """The ``UNITS`` row with the session's unit scales (issue #11198):
    ``::sta::unit_scale`` in Farads and seconds, or empty strings when the
    engine does not expose it -- never a guessed scale."""
    return [
        "if {[catch {::sta::unit_scale capacitance} klt_cap_scale]} { "
        'set klt_cap_scale "" }',
        "if {[catch {::sta::unit_scale time} klt_time_scale]} { "
        'set klt_time_scale "" }',
        'puts "UNITS\\t$klt_cap_scale\\t$klt_time_scale"',
    ]


def parse_stage_units(text: str) -> tuple[float | None, float | None]:
    """``(capacitance_scale_F, time_scale_s)`` from the first
    :data:`STAGE_UNITS_ROW` row in ``text``, either ``None`` when absent or
    blank."""
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) == 3 and parts[0] == STAGE_UNITS_ROW:
            return _scale_or_none(parts[1]), _scale_or_none(parts[2])
    return None, None


def _scale_or_none(text: str) -> float | None:
    try:
        value = float(text)
    except ValueError:
        return None
    return value if value > 0 and abs(value) != float("inf") else None


def _worst_path_lines() -> list[str]:
    """Per-path-group worst setup (``max``) and hold (``min``) path ends,
    marker-delimited (issue #2740).

    ``find_timing_paths -group_path_count 1 -endpoint_path_count 1`` returns
    the single worst constrained path end of every path group (data clock
    groups, ``asynchronous``, ``gated clock``, ...); every constrained path
    end belongs to exactly one group, so the minimum over these records is
    the same population ``report_worst_slack_metric`` reduces over --
    :func:`_worst_path_record` re-checks that equality per run rather than
    assuming it. ``check_role`` is OpenSTA's own name for the check at the
    endpoint (``setup``, ``recovery``, ``clock gating hold``, ...), so
    recovery/removal are never relabelled as data setup/hold. Output is
    bounded by the number of path groups, not design size. The whole query
    is ``catch``-wrapped: an engine without these commands yields an
    ``ERROR`` row (reported as ``status: "unavailable"``), never a fabricated
    path.

    Moved verbatim out of :mod:`klayout_tools.post_route_sta` (issue #5783)
    to keep that module under its file-size ceiling; ``post_route_sta``
    re-imports this name, so its call sites and tests are unchanged."""
    return [
        f'puts "{_WORST_PATHS_BEGIN}"',
        "if {[catch {",
        "    foreach klt_path_side {max min} {",
        "        foreach klt_pe [find_timing_paths -path_delay $klt_path_side "
        "-group_path_count 1 -endpoint_path_count 1] {",
        '            puts "PATH\\t$klt_path_side\\t[$klt_pe check_role]\\t'
        "[$klt_pe slack]\\t[get_full_name [get_property $klt_pe startpoint]]\\t"
        '[get_full_name [get_property $klt_pe endpoint]]"',
        f"            {note_path_pins('klt_pe')}",
        "        }",
        "    }",
        "} klt_worst_path_error]} {",
        '    puts "ERROR\\t[string map [list \\n { } \\t { }] $klt_worst_path_error]"',
        "}",
        f'puts "{_WORST_PATHS_END}"',
    ]


def _validate_report_path_stages(constraints: dict[str, Any]) -> bool:
    """``constraints.report_path_stages`` (issue #5783): optional boolean;
    ``False`` when omitted, so an unrequested session is byte-identical.

    Moved verbatim out of :mod:`klayout_tools.post_route_sta` (issue
    #10955) to keep that module under its file-size ceiling;
    ``post_route_sta`` re-imports this name, so its call sites and tests
    are unchanged."""
    field = "request.constraints.report_path_stages"
    value = constraints.get("report_path_stages")
    if value is None:
        return False
    if not isinstance(value, bool):
        raise PostRouteStaError(f"{field} must be a boolean")
    return value


def _worst_path_stage_lines(report_path_stages: bool) -> list[str]:
    """Marker-delimited per-stage ``report_checks`` for the one worst path
    each side already selected (issue #5783); **no lines at all** without
    ``report_path_stages``, so an unrequested session is byte-identical.

    For each side (``max`` then ``min``): the same
    ``find_timing_paths -group_path_count 1 -endpoint_path_count 1`` query
    :func:`_worst_path_lines` runs (same session, same constraints -- the
    same path-end population the worst-path records reduce), the
    minimum-slack path end of that population (the one
    ``_worst_path_record`` reports), then ``report_checks -to <its
    endpoint>`` for that side, so the printed table is that path's own
    per-stage delay report, not a separately chosen path. ``-digits 6`` is
    the resolution the stage parser's consistency checks need. A side with
    no constrained path prints no region at all -- the ``no_paths`` worst
    -path record is where that fact is reported. The whole block is
    ``catch``-wrapped: a failed query yields a single ``ERROR`` row
    (reported as ``status: "unavailable"`` on both records), never a
    fabricated table.

    Issue #11198: the query also asks for :data:`STAGE_FIELDS`, and the
    block opens with the session's unit scales (:func:`units_lines`) that
    ``cap_pf`` is derived from."""
    if not report_path_stages:
        return []
    return [
        f'puts "{_PATH_STAGES_BEGIN}"',
        *units_lines(),
        "if {[catch {",
        "    foreach klt_stage_side {max min} {",
        "        set klt_stage_pes [find_timing_paths -path_delay "
        "$klt_stage_side -group_path_count 1 -endpoint_path_count 1]",
        "        if {[llength $klt_stage_pes] > 0} {",
        '            set klt_stage_worst ""',
        "            set klt_stage_slack 0",
        "            foreach klt_stage_pe $klt_stage_pes {",
        "                set klt_stage_s [$klt_stage_pe slack]",
        '                if {$klt_stage_worst eq "" '
        "|| $klt_stage_s < $klt_stage_slack} {",
        "                    set klt_stage_worst $klt_stage_pe",
        "                    set klt_stage_slack $klt_stage_s",
        "                }",
        "            }",
        "            set klt_stage_end [get_full_name "
        "[get_property $klt_stage_worst endpoint]]",
        '            puts "' + _PATH_STAGES_ROW + '\\t$klt_stage_side\\tBEGIN"',
        "            report_checks -to $klt_stage_end " + STAGE_REPORT_CHECKS,
        '            puts "' + _PATH_STAGES_ROW + '\\t$klt_stage_side\\tEND"',
        "        }",
        "    }",
        "} klt_stage_error]} {",
        '    puts "ERROR\\t[string map [list \\n { } \\t { }] $klt_stage_error]"',
        "}",
        f'puts "{_PATH_STAGES_END}"',
    ]


#: The ``report_checks`` options every stage table is printed with (issue
#: #5783's query, and issue #11198's per-path one): the side and bound the
#: caller prefixes, the full format at the resolution the consistency gates
#: need, and the ``-fields`` columns.
STAGE_REPORT_CHECKS = (
    "-path_delay $klt_stage_side -group_path_count 1 -endpoint_path_count 1 "
    "-format full -digits 6 "
    f"-fields {{{STAGE_FIELDS}}}"
)


# -- parsing ---------------------------------------------------------------- #

#: One ``report_checks -format full`` stage row:
#: ``[<fanout> <cap> <slew>] <incr> <path> [<edges>] <pin> (<cell>)`` -- the
#: two numbers are mandatory, which is what separates data rows from the
#: table's one-number description rows (``data arrival time``) and its
#: one-number capture rows (``^ ff_b/CLK (...)`` has no ``Delay`` column
#: value). The edge field is optional for compatibility (all rows observed
#: live carry ``^``/``v``), but must be a separate whitespace-delimited token
#: so a pin beginning with ``v`` or ``^`` is preserved when the edge field is
#: absent. Issue #11198: ``head`` is the leading ``-fields`` columns, whose
#: token count varies by row because a blank column prints nothing -- it is
#: read by column position (:func:`_row_fields`), never by count, and the
#: engine's shortest-match parse of the tail is unambiguous because the
#: ``Delay``/``Time`` pair is always printed. ``_stage_rows`` bounds the stage
#: window by exact startpoint/endpoint matches. Description rows that share
#: this shape (``clock clk (rise edge)``, ``clock network delay (ideal)``)
#: sit outside that window; matching the endpoints alone does not validate
#: intermediate pin names.
_STAGE_ROW_RE = re.compile(
    r"^(?:(?P<head>.*?)\s+)?(?P<incr>-?\d+\.\d+)\s+(?P<path>-?\d+\.\d+)\s+"
    r"(?:(?P<edges>[\^v]{1,2})\s+)?"
    r"(?P<pin>\S+)\s+\((?P<cell>[^)]+)\)$"
)

#: The table's header row: ``[Fanout  Cap  Slew]  Delay  Time  Description``.
_HEADER_RE = re.compile(
    r"^\s*(?:(?P<fields>Fanout\s+Cap\s+Slew)\s+)?Delay\s+Time\s+Description\s*$"
)
#: Header word -> its width; a numeric column is right-aligned to the end of
#: its header word (verified live, OpenROAD 26Q3-1510, sky130A and sg13g2).
_HEADER_WORDS = (("Fanout", 6), ("Cap", 3), ("Slew", 4), ("Delay", 5), ("Time", 4))

#: The table's own arrival/required summary rows; the first match of each
#: is the table-internal value (``data required time`` repeats in the
#: closing summary with the same value, and ``data arrival time``'s
#: closing-summary repeat is sign-flipped, so the first occurrence is the
#: one to read).
_ARRIVAL_RE = re.compile(r"^\s*(-?\d+\.\d+)\s+data arrival time\s*$")
_REQUIRED_RE = re.compile(r"^\s*(-?\d+\.\d+)\s+data required time\s*$")


def _unavailable_stage_block(reason: str) -> dict[str, Any]:
    return {"status": "unavailable", "reason": reason, "stages": None}


def _parse_path_stage_block(
    stdout: str,
) -> tuple[dict[str, list[str]] | None, str | None]:
    """``({side: [lines]}, None)`` from :func:`_worst_path_stage_lines`'s
    block -- each side's ``report_checks`` output verbatim -- or
    ``(None, reason)`` when the block is absent or reports an engine error
    (the same contract as ``_parse_worst_path_rows``). Lines outside any
    ``BEGIN``/``END`` region (stray engine warnings) are ignored; a side
    the emitter printed no region for maps to no entry."""
    block = _extract_block(stdout, _PATH_STAGES_BEGIN, _PATH_STAGES_END)
    if block is None:
        return None, "path-stage reports absent from engine output"
    regions: dict[str, list[str]] = {}
    current: str | None = None
    for line in block.splitlines():
        if line.startswith("ERROR\t"):
            return None, (
                "engine path-stage introspection failed: "
                + line[len("ERROR\t") :].strip()
            )
        parts = line.split("\t")
        if (
            len(parts) == 3
            and parts[0] == _PATH_STAGES_ROW
            and parts[1] in ("max", "min")
            and parts[2] in ("BEGIN", "END")
        ):
            if parts[2] == "BEGIN":
                current = parts[1]
                regions[current] = []
            else:
                current = None
            continue
        if current is not None:
            regions[current].append(line)
    return regions, None


def _column_ends(region: list[str]) -> dict[str, int] | None:
    """``{header word: column end}`` from the table's header row, or
    ``None`` when the region has none. ``Fanout``/``Cap``/``Slew`` are
    present only for a ``-fields`` table (issue #11198)."""
    for line in region:
        if _HEADER_RE.match(line):
            return {
                word: line.index(word) + width
                for word, width in _HEADER_WORDS
                if word in line
            }
    return None


def _row_fields(line: str, ends: dict[str, int] | None) -> dict[str, Any]:
    """The three ``-fields`` columns of one raw stage row by their header
    positions (issue #11198): ``{fanout, cap, slew}`` as the engine printed
    them, each ``None`` where the column is blank or the table has no
    ``-fields`` header. A slice that is not a clean number is ``None`` too --
    a column is never guessed."""
    blank: dict[str, Any] = {"fanout": None, "cap": None, "slew": None}
    if ends is None or not {"Fanout", "Cap", "Slew"} <= ends.keys():
        return blank
    fields: dict[str, Any] = {}
    for name, start, stop in (
        ("fanout", 0, ends["Fanout"]),
        ("cap", ends["Fanout"], ends["Cap"]),
        ("slew", ends["Cap"], ends["Slew"]),
    ):
        text = line[start:stop].strip()
        try:
            fields[name] = float(text) if text else None
        except ValueError:
            fields[name] = None
    if fields["fanout"] is not None:
        fields["fanout"] = int(fields["fanout"])
    return fields


def _stage_fields(
    fields: dict[str, Any], units: tuple[float | None, float | None]
) -> dict[str, Any]:
    """The three stage fields as reported (issue #11198): ``fanout`` is the
    engine's own count; ``cap_pf`` scales the engine's column, which is in
    its Liberty's capacitance unit, to pF through the session's unit scale
    and is ``null`` when that scale is unknown; ``slew_ns`` scales the time
    column the same way, and without a scale is read as ns exactly as
    ``incr_ns`` / ``path_ns`` are. A blank column stays ``null``, never 0."""
    cap_scale, time_scale = units
    return {
        "fanout": fields["fanout"],
        "cap_pf": (
            round(fields["cap"] * cap_scale / 1e-12, 6)
            if fields["cap"] is not None and cap_scale is not None
            else None
        ),
        "slew_ns": (
            round(fields["slew"] * (time_scale or 1e-9) / 1e-9, 6)
            if fields["slew"] is not None
            else None
        ),
    }


def _stage_rows(
    region: list[str],
    startpoint: str,
    endpoint: str,
    units: tuple[float | None, float | None] = (None, None),
) -> tuple[list[dict[str, Any]] | None, str | None]:
    """``([stage rows], None)`` from one side's ``report_checks`` output, or
    ``(None, reason)`` when the report names no path, does not contain the
    record's own path end pins, or is malformed.

    Only rows between the ``startpoint`` pin row and the ``endpoint`` pin
    row become stages -- the same rows, in launch-to-capture order, the
    table prints its ``Delay``/``Time`` columns for. Everything before the
    startpoint row is the launch clock network and I/O delay (whose delay
    the table has *already accumulated* into the startpoint row's ``Time``,
    so the window's increments never re-sum to the final ``path_ns``);
    everything after the endpoint row is the capture-side check summary.
    ``cell`` is the engine's parenthesised description: the liberty cell
    name, or ``in``/``out`` for a top-level port pin (verified live,
    OpenROAD 26Q3-1510). ``fanout``/``cap_pf``/``slew_ns`` come from the
    row's ``-fields`` columns by position (:func:`_row_fields`), scaled by
    ``units`` (issue #11198)."""
    ends = _column_ends(region)
    rows: list[dict[str, Any]] = []
    started = False
    for line in region:
        match = _STAGE_ROW_RE.match(line.strip())
        if match is None:
            continue
        pin = match.group("pin")
        if not started:
            if pin != startpoint:
                continue
            started = True
        rows.append(
            {
                "pin": pin,
                "cell": match.group("cell"),
                "incr_ns": float(match.group("incr")),
                "path_ns": float(match.group("path")),
                **_stage_fields(_row_fields(line, ends), units),
            }
        )
        if pin == endpoint:
            break
    if not started:
        return None, f"stage report has no {startpoint!r} startpoint row"
    if rows[-1]["pin"] != endpoint:
        return None, f"stage report has no {endpoint!r} endpoint row"
    return rows, None


def _parse_path_stage_region(
    region: list[str],
    record: dict[str, Any],
    side: str,
    units: tuple[float | None, float | None] = (None, None),
) -> dict[str, Any]:
    """The ``stages`` block for one side's record (issue #5783):
    ``{status, reason, stages}`` where ``stages`` is the
    ``{pin, cell, incr_ns, path_ns, fanout, cap_pf, slew_ns}`` list in
    launch-to-capture order, or ``None`` with a stated ``reason``. ``units``
    is :func:`parse_stage_units`' pair for the ``-fields`` columns (issue
    #11198).

    Two consistency gates, both against the record the stages are attached
    to, decide ``ok`` vs ``unavailable`` (never a silent mismatch):

    - each stage's ``path_ns`` equals the previous stage's ``path_ns`` plus
      its own ``incr_ns`` (the engine's ``Delay``/``Time`` columns are
      internally consistent; the *first* stage is exempt -- its window
      opens after the launch clock network / external delay, whose delay
      the table has already accumulated into the first stage's ``path_ns``),
    - the table's ``data arrival time`` minus ``data required time`` must
      reproduce the record's ``slack_ns`` with the sign the side mandates,
      both verified live (OpenROAD 26Q3-1510, 2026-11-16, the boundary
      fixture session): a setup (``max``) check prints
      ``slack = required - arrival``, so ``arrival - required ==
      -slack_ns``; a hold/removal (``min``) check prints
      ``slack = arrival - required``, so ``arrival - required ==
      slack_ns``. Either form uses the fixed absolute
      :data:`_SLACK_CONSISTENCY_TOL_NS` tolerance (both sides are
      path-precision values; the worst-path record's cross-check against
      the lower-precision session aggregate uses it only as a floor,
      issue #8324). This is what binds the
      table to *that* path: any other path's arrival/required pair fails
      it, and a failed gate is reported as ``unavailable`` with the
      numbers in ``reason``, never as a table for the wrong path."""
    status = record["status"]
    if status != "ok":
        reason = f"worst path status is {status}"
        if record["reason"]:
            reason += f": {record['reason']}"
        return _unavailable_stage_block(reason)
    rows, stage_reason = _stage_rows(
        region, record["startpoint"], record["endpoint"], units
    )
    if rows is None:
        return _unavailable_stage_block(stage_reason or "stage report unparseable")
    arrival = _first_number(region, _ARRIVAL_RE)
    required = _first_number(region, _REQUIRED_RE)
    if arrival is None or required is None:
        return _unavailable_stage_block(
            "stage report is missing its data arrival/required time"
        )
    for row in rows:
        row["incr_ns"] = round(row["incr_ns"], 6)
        row["path_ns"] = round(row["path_ns"], 6)
    for prev, row in zip(rows, rows[1:], strict=False):
        if abs(prev["path_ns"] + row["incr_ns"] - row["path_ns"]) > (
            _SLACK_CONSISTENCY_TOL_NS
        ):
            return _unavailable_stage_block(
                f"stage row {row['pin']!r} adds {row['incr_ns']} ns to "
                f"{prev['path_ns']} ns but its path time is "
                f"{row['path_ns']} ns"
            )
    arrival_minus_required = arrival - required
    expected = -record["slack_ns"] if side == "max" else record["slack_ns"]
    slack_ns = record["slack_ns"]
    if abs(arrival_minus_required - expected) > _SLACK_CONSISTENCY_TOL_NS:
        return _unavailable_stage_block(
            f"stage report arrival {arrival} ns minus required {required} ns "
            f"({arrival_minus_required} ns) disagrees with the worst path "
            f"slack {slack_ns} ns"
        )
    return {"status": "ok", "reason": None, "stages": rows}


def _first_number(region: list[str], pattern: re.Pattern[str]) -> float | None:
    """The first ``float`` ``pattern`` extracts from the region's lines, or
    ``None`` when no line matches."""
    for line in region:
        match = pattern.match(line)
        if match is not None:
            return float(match.group(1))
    return None


def _attach_worst_path_stages(
    stdout: str,
    setup_record: dict[str, Any],
    hold_record: dict[str, Any],
    enabled: bool = True,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Attach each record's ``stages`` block in place (issue #5783) and
    return ``(setup_record, hold_record)``. ``enabled`` is the request's
    ``constraints.report_path_stages`` -- when false the records are
    returned untouched, so the caller can stay unconditional; when true
    the records gain the field, never lose it."""
    if not enabled:
        return setup_record, hold_record
    units = parse_stage_units(stdout)
    regions, reason = _parse_path_stage_block(stdout)
    if regions is None:
        setup_record["stages"] = _unavailable_stage_block(
            reason or "path-stage reports unparseable"
        )
        hold_record["stages"] = _unavailable_stage_block(
            reason or "path-stage reports unparseable"
        )
        return setup_record, hold_record
    for record, side in ((setup_record, "max"), (hold_record, "min")):
        if side not in regions:
            record["stages"] = _unavailable_stage_block(
                f"no path-stage report for the {side} side"
            )
            continue
        record["stages"] = _parse_path_stage_region(regions[side], record, side, units)
    return setup_record, hold_record
