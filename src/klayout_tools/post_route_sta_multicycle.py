"""The ``klt sta``-side halves of ``constraints.multicycle_paths`` (issue
#6921): the stdout parsing (:func:`multicycle_request_error`,
:func:`parse_multicycle_measurements`), the ``multicycle_paths`` response
block (:func:`multicycle_response`), and the per-corner driver
(:func:`multicycle_corner_field`) that launches one "without" session per
entry -- the with-run's own script minus that entry's tagged
``set_multicycle_path`` pair, every other entry kept in place (the
unambiguous baseline), so a ``without`` number is never the global WNS and
never a re-run with all exceptions dropped.

Split from :mod:`klayout_tools._sta_multicycle` (which keeps the request
validator, the selector grammar and the paired Tcl emitter -- the halves
``place_and_route`` #6923 reuses) for the per-file size ratchet, the same
way :mod:`klayout_tools.post_route_sta_electrical` and related helpers were.
Request errors use the shared ``PostRouteStaError`` class."""

from __future__ import annotations

import os
from typing import Any

from ._openroad_engine import run_openroad
from ._openroad_io import script_stem, write_script
from ._sta_multicycle import (
    MCP_BEGIN,
    MCP_END,
    MULTICYCLE_FIELD,
    without_script_lines,
)
from ._sta_path_selectors import selector_fields
from ._sta_request_diag import parse_measurement_block
from ._sta_selection_errors import no_timed_path_error as _no_timed_path_error
from ._sta_selection_errors import selection_request_error
from .post_route_sta_errors import PostRouteStaError

# --------------------------------------------------------------------------- #
# Stdout parsing
# --------------------------------------------------------------------------- #


def multicycle_request_error(stdout: str) -> str | None:
    """The request-error message for a session whose selector resolution
    rejected entries (``MCPERR`` rows), or ``None``."""
    return selection_request_error(stdout, MULTICYCLE_FIELD)


def no_timed_path_error(entry: dict[str, Any]) -> str:
    return _no_timed_path_error("constraints.multicycle_paths", entry)


def parse_multicycle_measurements(
    stdout: str, entries: list[dict[str, Any]]
) -> dict[int, dict[str, Any]]:
    """``{index: {"setup": rows, "hold": rows, "reason": str | None}}`` from
    one session's :data:`MCP_BEGIN`/:data:`MCP_END` block, under the row
    rules ``path_delays`` shares
    (:func:`~klayout_tools._sta_request_diag.parse_measurement_block`)."""
    return parse_measurement_block(
        stdout,
        entries,
        begin=MCP_BEGIN,
        end=MCP_END,
        row_tag="MCP",
        error_tag="MCPERR",
        missing_reason="multicycle path measurements absent from engine output",
    )


# --------------------------------------------------------------------------- #
# The response block
# --------------------------------------------------------------------------- #


def _worst_slack(rows: list[tuple[float, str]] | None) -> float | None:
    if not rows:
        return None
    return round(min(slack for slack, _ in rows), 5)


def _distinct_endpoints(measurements: dict[str, Any]) -> int:
    return len(
        {
            endpoint
            for side in ("setup", "hold")
            for _, endpoint in (measurements[side] or ())
        }
    )


def _side_block(
    with_rows: list[tuple[float, str]] | None,
    without_rows: list[tuple[float, str]] | None,
    side: str,
    reasons: list[str],
) -> dict[str, float | None]:
    block: dict[str, float | None] = {}
    for run, run_rows in (("with", with_rows), ("without", without_rows)):
        if run_rows is None:
            reasons.append(f"{side}_slack_ns.{run} unmeasurable")
            block[run] = None
        else:
            block[run] = _worst_slack(run_rows)
            if not run_rows:
                reasons.append(f"{side}_slack_ns.{run}: no timed path")
    return block


def multicycle_response(
    entries: list[dict[str, Any]],
    with_measurements: dict[int, dict[str, Any]],
    without_measurements: dict[int, dict[str, Any]],
) -> list[dict[str, Any]]:
    """The ``multicycle_paths`` response block (issue #6921): one entry per
    request entry, in request order, carrying the selectors and multipliers
    as requested, the with-run's distinct matched endpoint count, and the
    worst setup/hold slack of the **selected paths** with and without this
    entry (the "without" run keeps every other entry in place). A side that
    could not be measured is ``null`` and appends to the entry's ``reason``
    -- never the global WNS and never ``0``."""
    result = []
    for entry in entries:
        index = entry["index"]
        with_rows = with_measurements[index]
        without_rows = without_measurements[index]
        reasons: list[str] = []
        if with_rows["reason"]:
            reasons.append(f"with: {with_rows['reason']}")
        if without_rows["reason"]:
            reasons.append(f"without: {without_rows['reason']}")
        record: dict[str, Any] = {
            "index": index,
            **selector_fields(entry, "from"),
            "through": entry["through"],
            **selector_fields(entry, "to"),
            "setup": entry["setup"],
            "hold": entry["hold"],
            "matched_endpoints": _distinct_endpoints(with_rows),
            "setup_slack_ns": _side_block(
                with_rows["setup"], without_rows["setup"], "setup", reasons
            ),
            "hold_slack_ns": _side_block(
                with_rows["hold"], without_rows["hold"], "hold", reasons
            ),
        }
        if reasons:
            record["reason"] = "; ".join(reasons)
        result.append(record)
    return result


def _run_without_session(
    script_lines: list[str],
    script_path: str,
    metrics_path: str,
    entries: list[dict[str, Any]],
    *,
    has_def: bool,
) -> dict[int, dict[str, Any]]:
    """One "without" session: write ``script_lines`` (the with-run's own
    script minus one entry's tagged pair), run the engine, and parse its
    measurements. The script write and the engine run go through the shared
    ``_openroad_io``/``_openroad_engine`` helpers; only this verb's own error
    formatter is lazy-imported from :mod:`klayout_tools.post_route_sta` --
    only a ``klt sta`` corner session ever reaches here, so nothing that
    imports this module for the validator or the emitter loads the verb
    module (the #6923 P&R reuse contract)."""
    from .post_route_sta import PostRouteStaError, _engine_error_message

    write_script(script_path, script_lines, label="sta", error_cls=PostRouteStaError)
    rerun = run_openroad(script_path, metrics_path, error_cls=PostRouteStaError)
    with rerun.diagnostics(PostRouteStaError):
        errors = multicycle_request_error(rerun.stdout or "")
        if errors is not None:
            raise PostRouteStaError(errors)
        if rerun.returncode != 0:
            raise PostRouteStaError(
                _engine_error_message(rerun, verilog_mode=not has_def)
            )
    return parse_multicycle_measurements(rerun.stdout or "", entries)


def multicycle_corner_field(
    stdout: str,
    entries: list[dict[str, Any]],
    lines: list[str],
    output_dir: str,
    script_tag: str,
    has_def: bool,
) -> list[dict[str, Any]]:
    """The per-corner ``multicycle_paths`` response block, assembling
    everything one with-run measured plus one "without" session per entry:

    1. Parse the with-run's measurements; a selection with **no timed path
       at all** is a request error naming the entry index.
    2. Launch one without-session per entry (:func:`_run_without_session`
       over the with-run's own script minus that entry's tagged
       ``set_multicycle_path`` pair, :func:`without_script_lines`) and parse
       its measurements the same way.
    3. Merge into the response block (:func:`multicycle_response`).
    """
    measurements = parse_multicycle_measurements(stdout, entries)
    for entry in entries:
        index = entry["index"]
        if measurements[index]["setup"] == [] and measurements[index]["hold"] == []:
            raise PostRouteStaError(no_timed_path_error(entry))
    without: dict[int, dict[str, Any]] = {}
    for entry in entries:
        index = entry["index"]
        script_name = f"sta_{script_stem(script_tag)}__mcp{index}.tcl"
        script_path = os.path.join(output_dir, script_name)
        metrics_path = os.path.join(
            output_dir, f"{script_tag}__mcp{index}_metrics.json"
        )
        # The without-session measures every entry (its script is the
        # with-run's own); only this entry's rows are its baseline.
        without[index] = _run_without_session(
            without_script_lines(lines, index),
            script_path,
            metrics_path,
            entries,
            has_def=has_def,
        )[index]
    return multicycle_response(entries, measurements, without)


def check_multicycle_errors(
    stdout: str, multicycle: list[dict[str, Any]] | None
) -> None:
    """Issue #6921: a rejected entry stops the session before any
    timing is reported, like a rejected per-port map key above."""
    if multicycle is None:
        return
    errors = multicycle_request_error(stdout)
    if errors is not None:
        raise PostRouteStaError(errors)


def multicycle_session_fields(
    stdout: str,
    multicycle: list[dict[str, Any]] | None,
    lines: list[str],
    output_dir: str,
    script_tag: str,
    has_def: bool,
) -> dict[str, Any]:
    """Measurements and the total engine sessions used by this corner.

    The with-run plus one comparison per entry contribute to the count.
    A corner without entries adds no fields to the existing response.
    """
    if not multicycle:
        return {}
    return {
        "multicycle_paths": multicycle_corner_field(
            stdout, multicycle, lines, output_dir, script_tag, has_def
        ),
        "multicycle_engine_sessions": 1 + len(multicycle),
    }
