"""The endpoint-selected timing exceptions of ``klt sta`` (issue #11551):
``constraints.path_delays``, an absolute ``set_max_delay`` / ``set_min_delay``
bound on a named selection with OpenSTA's clock-latency exclusion on request,
and ``constraints.false_paths``, a ``set_false_path`` restricted to the paths
between two named ends.

Both take the ``multicycle_paths`` selector grammar
(:mod:`klayout_tools._sta_path_selectors`): per side exactly one of ``from`` /
``from_port`` (resp. ``to`` / ``to_port``), an optional ``through`` and the
``*_edge`` qualifiers. ``path_delays`` adds ``max`` (required), ``min`` and
``ignore_clock_latency``. A ``multicycle_paths`` multiplier is no substitute
for the first -- it is still relative to the two clock edges -- and
``false_path_from`` cuts every path a port launches, where a reset timed for
recovery/removal in one domain and argued in another needs only the paths to
the other domain's registers cut.

Both blocks join the session after the parasitics and the derived input
delays (:mod:`klayout_tools.post_route_sta_derived_input_delay`) and ahead of
the multicycle measurement, so every exception and every measurement sees the
others. The position matters twice. A port whose only input delay is derived
has no arrival until that block runs, so the ``false_paths`` connectivity
probe -- which must run *before* its cut, because ``find_timing_paths``
returns nothing for a cut path -- would otherwise reject a timed selection;
and ``path_delays`` measures its selection *after* its bound, which is the
slack the bound leaves. A request naming neither field emits nothing, so its
Tcl and its response are byte-identical.

Both fields resolve a register selection to its instances alone -- a
wildcard ``to`` such as ``p_s*`` names the registers' data pins through the
instance and never their clock pins, which the resolver otherwise hands
OpenSTA besides (``register_pins=False``): ``set_max_delay -to <clock pin>``
is OpenSTA's way of bounding the clock network, which a register selection
must not imply.

Rejected selectors end the session with exit 3 as rows of the field's own
marker block (:func:`check_errors`). ``false_paths`` is echoed once
at the top level of both response shapes -- it is the same in every corner
(:mod:`klayout_tools._sta_false_paths`); ``path_delays`` is measured, so its
records go per corner (:func:`path_delay_corner_field`).
"""

from __future__ import annotations

from typing import Any

from ._jsonnum import is_finite_number
from ._sta_multicycle import _MCP_GROUP_PATH_COUNT, MCP_BEGIN
from ._sta_path_selectors import (
    NO_TIMED_PATH,
    SelectionField,
    is_qualified,
    no_timed_path_error,
    resolution_lines,
    selection_request_error,
    selection_words,
    selector_fields,
    validate_selections,
)
from ._sta_request_diag import extract_block as _extract_block
from .post_route_sta_errors import PostRouteStaError
from .post_route_sta_multicycle import _measure_row_problem

#: ``constraints.path_delays`` as a path-selecting request field.
PATH_DELAYS_FIELD = SelectionField(
    name="constraints.path_delays",
    tcl="klt_pd",
    row="PDERR",
    begin="===KLT_STA_PDERR_BEGIN===",
    end="===KLT_STA_PDERR_END===",
    purpose="a path delay bound",
)

#: ``constraints.false_paths`` as a path-selecting request field.
FALSE_PATHS_FIELD = SelectionField(
    name="constraints.false_paths",
    tcl="klt_fp",
    row="FPERR",
    begin="===KLT_STA_FPERR_BEGIN===",
    end="===KLT_STA_FPERR_END===",
    purpose="a false path",
)

#: Brackets the per-entry path-delay measurements: one
#: ``PD\t<index>\t<max|min>\t<slack_ns>\t<endpoint>`` row per timed path end
#: of the selection, or ``PDERR\t<index>\t<side>\t<error>`` when that side's
#: query itself failed.
PD_BEGIN = "===KLT_STA_PD_BEGIN==="
PD_END = "===KLT_STA_PD_END==="

# --------------------------------------------------------------------------- #
# Request validation (pure Python, before any engine runs)
# --------------------------------------------------------------------------- #


def _validate_bound(value: Any, field: str) -> float:
    """One delay bound in ns: a finite, non-negative JSON number. Negative
    values are refused here because OpenSTA's own parser reads a leading
    ``-`` as an unknown keyword, which would fail the session instead of the
    request."""
    if not is_finite_number(value) or value < 0:
        raise PostRouteStaError(
            f"{field} must be a finite non-negative number of nanoseconds "
            f"(got {value!r})"
        )
    return float(value)


def _validate_path_delay_extra(entry: dict[str, Any], field: str) -> dict[str, Any]:
    ignore = entry.get("ignore_clock_latency", False)
    if not isinstance(ignore, bool):
        raise PostRouteStaError(
            f"{field}.ignore_clock_latency must be a boolean (got {ignore!r})"
        )
    minimum = entry.get("min")
    return {
        "max": _validate_bound(entry.get("max"), f"{field}.max"),
        "min": None if minimum is None else _validate_bound(minimum, f"{field}.min"),
        "ignore_clock_latency": ignore,
    }


def validate_path_delays(
    constraints: dict[str, Any],
) -> list[dict[str, Any]] | None:
    """``constraints.path_delays``: optional list of ``{from, to, max, min?,
    ignore_clock_latency?, through?, *_edge?}`` entries. Returns the
    normalized entries (each carrying its request ``index``), or ``None``
    when the field is omitted *or* empty -- no Tcl, no response field,
    byte-identical script. Every malformed shape is a request error naming
    the entry index; selector resolution happens in the engine session
    (:func:`path_delay_lines`)."""
    return validate_selections(
        constraints,
        PATH_DELAYS_FIELD,
        extra_keys=("max", "min", "ignore_clock_latency"),
        validate_extra=_validate_path_delay_extra,
    )


def validate_false_paths(constraints: dict[str, Any]) -> list[dict[str, Any]] | None:
    """``constraints.false_paths``: optional list of ``{from, to, through?,
    *_edge?}`` entries, the shared selector keys alone. Returns the
    normalized entries, or ``None`` when the field is omitted *or* empty."""
    return validate_selections(constraints, FALSE_PATHS_FIELD)


# --------------------------------------------------------------------------- #
# The session Tcl
# --------------------------------------------------------------------------- #


def path_delay_lines(entries: list[dict[str, Any]] | None) -> list[str]:
    """The complete ``path_delays`` block for one session:

    1. **Resolve** every entry's selectors (:func:`resolution_lines`); a
       rejected one is a ``PDERR`` row that ends the session with exit 3.
    2. **Apply** each entry as ``set_max_delay <max>`` over its selection and,
       when ``min`` is given, ``set_min_delay <min>`` over the same one, each
       with ``-ignore_clock_latency`` when requested. A side the entry does
       not bound keeps its clock-relative check.
    3. **Measure**: per entry, ``find_timing_paths`` over the identical
       selection, ``max`` and ``min`` separately, one row per endpoint.

    ``None``/``[]`` emit nothing."""
    if not entries:
        return []
    tcl = PATH_DELAYS_FIELD.tcl
    lines = resolution_lines(entries, PATH_DELAYS_FIELD, register_pins=False)
    for entry in entries:
        selection = selection_words(entry, tcl)
        ignore = " -ignore_clock_latency" if entry["ignore_clock_latency"] else ""
        lines.append(f"set_max_delay {entry['max']}{ignore} {selection}")
        if entry["min"] is not None:
            lines.append(f"set_min_delay {entry['min']}{ignore} {selection}")
    lines.append(f'puts "{PD_BEGIN}"')
    for entry in entries:
        index = entry["index"]
        selection = selection_words(entry, tcl)
        for side in ("max", "min"):
            lines += [
                "if {[catch {",
                "    foreach klt_pe [find_timing_paths "
                f"{selection} -path_delay {side} "
                f"-group_path_count {_MCP_GROUP_PATH_COUNT} "
                "-endpoint_path_count 1] {",
                '                puts "PD\\t' + str(index) + f"\\t{side}\\t"
                "[expr {[$klt_pe slack] * 1e9}]\\t"
                '[get_full_name [get_property $klt_pe endpoint]]"',
                "    }",
                "} klt_pd_measure_msg]} {",
                '    puts "PDERR\\t' + str(index) + f"\\t{side}\\t"
                '[string map [list \\n { } \\t { }] $klt_pd_measure_msg]"',
                "}",
            ]
    lines.append(f'puts "{PD_END}"')
    return lines


def _connected_check(qualified: bool) -> tuple[str, ...]:
    """``resolution_lines``' ``connected_check`` for the ``false_paths`` field:
    run per entry once its selectors resolved, it asks the engine for one
    timed path end over the entry's own selection, either side, and rejects
    the entry (:data:`NO_TIMED_PATH`) when there is none -- so an exception
    never lands on objects no check runs through. The qualified loop names
    each endpoint's own edge-qualified options, so the probe covers the same
    paths the cut does."""
    tcl = FALSE_PATHS_FIELD.tcl
    from_flag, to_flag = ("$klt_fopt", "$klt_topt") if qualified else ("-from", "-to")
    return (
        f"        set klt_args [list {from_flag} ${tcl}_from($klt_i) "
        f"{to_flag} ${tcl}_to($klt_i)]",
        '        if {$klt_thr ne ""} { '
        f"lappend klt_args -through ${tcl}_thr($klt_i) }}",
        "        foreach klt_side {max min} {",
        "            set klt_paths [find_timing_paths {*}$klt_args "
        "-path_delay $klt_side "
        "-group_path_count 1 -endpoint_path_count 1]",
        "        if {[llength $klt_paths]} { break }",
        "    }",
        "    if {![llength $klt_paths]} {",
        f'        error "{NO_TIMED_PATH}"',
        "    }",
    )


def false_path_lines(entries: list[dict[str, Any]] | None) -> list[str]:
    """The complete ``false_paths`` block for one session: resolve every
    entry's selectors, probe each for a timed path **before** cutting it
    (:func:`_connected_check` -- ``find_timing_paths`` returns nothing
    for a cut path, and an exception must select a timed path), then apply
    each as ``set_false_path`` over its resolved objects. A rejected selector
    or an unconnected selection is an ``FPERR`` row that ends the session
    with exit 3. ``None``/``[]`` emit nothing."""
    if not entries:
        return []
    return [
        *resolution_lines(
            entries,
            FALSE_PATHS_FIELD,
            connected_check=_connected_check(is_qualified(entries)),
            register_pins=False,
        ),
        *(
            f"set_false_path {selection_words(entry, FALSE_PATHS_FIELD.tcl)}"
            for entry in entries
        ),
    ]


def session_lines(
    false_paths: list[dict[str, Any]] | None,
    path_delays: list[dict[str, Any]] | None,
) -> list[str]:
    """Both blocks of one session in their order: the cuts first, then the
    bounds (a cut path has no slack for a bound to measure), or ``[]`` when
    the request named neither field."""
    return [*false_path_lines(false_paths), *path_delay_lines(path_delays)]


def insert_exception_lines(session: list[str], block: list[str] | None) -> list[str]:
    """``block`` (the two exception blocks) placed in a session's
    parasitic / derived-delay / multicycle-measurement ``session`` lines:
    after everything already there except the multicycle measurement, which
    follows the marker ``MCP_BEGIN`` and must see these exceptions applied.
    An empty ``block`` returns ``session`` unchanged."""
    if not block:
        return session
    marker = f'puts "{MCP_BEGIN}"'
    at = session.index(marker) if marker in session else len(session)
    return [*session[:at], *block, *session[at:]]


# --------------------------------------------------------------------------- #
# Stdout parsing: request errors and the per-corner measurement
# --------------------------------------------------------------------------- #


def check_errors(
    stdout: str,
    path_delays: list[dict[str, Any]] | None,
    false_paths: list[dict[str, Any]] | None,
) -> None:
    """Raise the request error of a session that stopped on a rejected
    ``path_delays`` or ``false_paths`` selector (or an unconnected
    ``false_paths`` selection); a session without those blocks passes."""
    for entries, field in (
        (path_delays, PATH_DELAYS_FIELD),
        (false_paths, FALSE_PATHS_FIELD),
    ):
        if entries is None:
            continue
        error = selection_request_error(stdout, field)
        if error is not None:
            raise PostRouteStaError(error)


def parse_path_delay_measurements(
    stdout: str, entries: list[dict[str, Any]]
) -> dict[int, dict[str, Any]]:
    """``{index: {"setup": rows, "hold": rows, "reason": str | None}}`` from
    one session's :data:`PD_BEGIN`/:data:`PD_END` block, where ``rows`` is a
    list of ``(slack_ns, endpoint)`` pairs and ``reason`` is set when a
    side's query failed or returned a malformed row (that side's rows are
    ``None`` then, never ``0`` and never the global WNS). A present-but-empty
    list is "no timed path on this side" -- distinct from a missing block,
    which leaves every side ``None`` with a reason."""
    failed: dict[int, dict[str, str]] = {entry["index"]: {} for entry in entries}
    rows: dict[int, dict[str, list[tuple[float, str]]]] = {
        entry["index"]: {"setup": [], "hold": []} for entry in entries
    }
    block = _extract_block(stdout, PD_BEGIN, PD_END)
    if block is None:
        return {
            index: {
                "setup": None,
                "hold": None,
                "reason": "path delay measurements absent from engine output",
            }
            for index in rows
        }
    for line in block.splitlines():
        _fold_measure_row(line, rows, failed)
    return {
        index: {
            "setup": None if "setup" in failed[index] else sides["setup"],
            "hold": None if "hold" in failed[index] else sides["hold"],
            "reason": "; ".join(
                f"{side}: {why}" for side, why in sorted(failed[index].items())
            )
            or None,
        }
        for index, sides in rows.items()
    }


def _fold_measure_row(
    line: str,
    rows: dict[int, dict[str, list[tuple[float, str]]]],
    failed: dict[int, dict[str, str]],
) -> None:
    """Fold one ``PD``/``PDERR`` row into ``rows``/``failed`` in place,
    ignoring every line that is neither (stray engine warnings) or names an
    unknown entry index."""
    parts = line.split("\t")
    if parts[0] not in ("PD", "PDERR") or len(parts) < 2:
        return
    try:
        index = int(parts[1])
    except ValueError:
        return
    if index not in rows:
        return
    side = {"max": "setup", "min": "hold"}.get(parts[2] if len(parts) > 2 else "")
    if side is None:
        if parts[0] == "PDERR":  # side-less: both sides failed
            reason = "engine query failed: " + "\t".join(parts[3:]).strip()
            failed[index]["setup"] = reason
            failed[index]["hold"] = reason
        return
    if parts[0] == "PDERR":
        failed[index][side] = "engine query failed: " + "\t".join(parts[3:]).strip()
        return
    problem = _measure_row_problem(parts)
    if problem is None:
        rows[index][side].append((float(parts[3]), parts[4]))
    else:
        failed[index][side] = f"{problem}: {line!r}"


# --------------------------------------------------------------------------- #
# The response block
# --------------------------------------------------------------------------- #


def _worst_slack(
    rows: list[tuple[float, str]] | None, side: str, reasons: list[str]
) -> float | None:
    if rows is None:
        reasons.append(f"{side}_slack_ns unmeasurable")
        return None
    if not rows:
        reasons.append(f"{side}_slack_ns: no timed path on this side")
        return None
    return round(min(slack for slack, _ in rows), 5)


def path_delay_corner_field(
    stdout: str, entries: list[dict[str, Any]] | None
) -> dict[str, Any]:
    """The ``path_delays`` response block of one corner: one record per
    request entry, in request order -- its selectors and bounds as requested,
    the count of distinct endpoint pins the bound timed, and the worst
    setup/hold slack of the **selected paths under the bound** (``null`` plus
    a ``reason`` when a side could not be measured -- never the global WNS
    and never ``0``). A selection with **no timed path at all** is a request
    error naming the entry index. ``{}`` when the request named none."""
    if not entries:
        return {}
    measurements = parse_path_delay_measurements(stdout, entries)
    records = []
    for entry in entries:
        measured = measurements[entry["index"]]
        if measured["setup"] == [] and measured["hold"] == []:
            raise PostRouteStaError(no_timed_path_error(PATH_DELAYS_FIELD.name, entry))
        reasons: list[str] = []
        record: dict[str, Any] = {
            "index": entry["index"],
            **selector_fields(entry, "from"),
            "through": entry["through"],
            **selector_fields(entry, "to"),
            "max": entry["max"],
            "min": entry["min"],
            "ignore_clock_latency": entry["ignore_clock_latency"],
            "matched_endpoints": len(
                {
                    endpoint
                    for side in ("setup", "hold")
                    for _, endpoint in (measured[side] or ())
                }
            ),
            "setup_slack_ns": _worst_slack(measured["setup"], "setup", reasons),
            "hold_slack_ns": _worst_slack(measured["hold"], "hold", reasons),
        }
        if reasons:
            record["reason"] = "; ".join(reasons)
        records.append(record)
    return {"path_delays": records}
