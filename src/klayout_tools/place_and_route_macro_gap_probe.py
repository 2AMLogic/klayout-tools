"""The macro pin gap probe's own OpenROAD process (issue #11124).

The probe of issue #10486 empties the design to build FastRoute's capacity
grid, and some designs end the engine there: a ``CRITICAL`` diagnostic exits
OpenROAD past any Tcl ``catch``. A second invocation reloads the completed
floorplan stage's checkpoint for the probe.
However that process ends, the stage stands and only the measured fields are
lost.

The geometry, the probe script and the report are in
``place_and_route_macro_gaps``.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from functools import partial
from pathlib import Path
from typing import Any

from . import _warn
from ._artifact_envelope import RepoRoot
from ._openroad_engine import OpenRoadResult, run_openroad
from ._openroad_io import write_script
from .place_and_route_base import PlaceAndRouteError, format_warning_line
from .place_and_route_layers import RouteLayerSettings, _signal_layer_range
from .place_and_route_macro_gaps import (
    _block_warnings,
    gap_probe_lines,
    gap_report,
    macro_pin_gaps,
)

#: Ends the probe script's name, which tells its run from the stage's own.
PROBE_SCRIPT_SUFFIX = "_macro_gaps.tcl"
#: Starts every line the probe script itself prints.
_RECORD_PREFIX = "KLT_MACRO_GAP"
#: Longest diagnostic tail quoted in ``reason``, in lines and characters.
_TAIL_LINES = 3
_TAIL_CHARS = 500


def _diagnostic_tail(completed: OpenRoadResult) -> str:
    """The last lines of stderr, else of stdout, for a run that printed no
    error line, such as a native crash. OpenROAD's crash handler follows the
    message with a stack trace, which is cut off so it cannot push the message
    out of the tail. The probe's own records are not diagnostics."""
    for stream in (completed.stderr, completed.stdout):
        lines = [
            line.strip()
            for line in stream.partition("Stack trace:")[0].splitlines()
            if line.strip() and not line.startswith(_RECORD_PREFIX)
        ]
        if lines:
            return " ".join(lines[-_TAIL_LINES:])[-_TAIL_CHARS:]
    return ""


def _exit_reason(completed: OpenRoadResult) -> str:
    """The exit code, with the engine's first ``CRITICAL``/``ERROR`` line, else
    its last bare ``Error:`` line, else the tail of what it printed."""
    reason = f"the probe's OpenROAD run exited with code {completed.returncode}"
    output = f"{completed.stdout}\n{completed.stderr}"
    lines = [line.strip() for line in output.splitlines()]
    tagged = [line for line in lines if "[CRITICAL" in line or "[ERROR" in line]
    bare = [line for line in lines if line.startswith("Error:")]
    cause = "".join(tagged[:1] or bare[-1:]) or _diagnostic_tail(completed)
    return f"{reason}: {cause}" if cause else reason


def _run_probe(
    script: Path,
    build_lines: Callable[[], list[str]],
    *,
    threads: int,
    timeout_s: float | None,
    engine_logs: list[dict[str, Any]],
    repo_root: RepoRoot,
) -> tuple[str, str | None]:
    """The probe's stdout, and why its run did not finish (``None`` when it
    exited ``0``). A run stopped at ``timeout_s`` keeps what it had printed.
    Nothing that stops the run being prepared, launched or finished is raised
    to the caller."""
    try:
        write_script(
            str(script),
            build_lines(),
            label="macro pin gap probe",
            error_cls=PlaceAndRouteError,
        )
        completed = run_openroad(
            str(script),
            str(script.with_suffix(".metrics.json")),
            error_cls=PlaceAndRouteError,
            threads=threads,
            timeout_s=timeout_s,
            engine_logs=engine_logs,
            repo_root=repo_root,
        )
    except (PlaceAndRouteError, OSError, UnicodeError) as exc:
        # An unreadable probe helper or unwritable script, a launch failure or
        # `stage_timeout_s`; `engine_logs` keeps the record of any launch.
        cause = str(exc).partition(" -- openroad invocation: ")[0]
        printed = getattr(exc, "partial_stdout", "")
        return printed, f"the probe's OpenROAD run failed: {cause}"
    failure = None if completed.returncode == 0 else _exit_reason(completed)
    return completed.stdout, failure


def macro_gap_fields(
    stage: str,
    *,
    script_path: str,
    checkpoint: str,
    liberty_paths: list[str],
    macros: list[dict[str, Any]],
    route_layers: RouteLayerSettings | None,
    cell_library: str,
    library: dict[str, Any] | None,
    threads: int,
    timeout_s: float | None,
    engine_logs: list[dict[str, Any]],
    repo_root: RepoRoot,
    unchanged_decks: AbstractContextManager[None] | None = None,
) -> dict[str, Any]:
    """The floorplan stage entry's ``macro_pin_gaps`` field; ``{}`` for every
    other stage. ``null``, with no OpenROAD run, when no macro signal pin sits
    on a footprint edge.

    ``script_path`` is the finished floorplan stage's script, which the
    probe's own is written beside, and ``checkpoint`` the database it wrote.
    ``unchanged_decks`` guards the Liberty files around the probe's run.
    Each warning is written to stderr here, before placement starts: a route
    that fails never assembles a response to carry it.
    """
    if stage != "floorplan":
        return {}
    gaps = macro_pin_gaps(macros)
    if not gaps:
        return {"macro_pin_gaps": None}
    signal_range = _signal_layer_range(cell_library, library)
    if signal_range is None:
        stdout = ""
        failure: str | None = (
            f"no verified signal routing range for cell_library '{cell_library}'"
        )
    else:
        stage_script = Path(script_path)
        with unchanged_decks or nullcontext():
            stdout, failure = _run_probe(
                stage_script.with_name(f"{stage_script.stem}{PROBE_SCRIPT_SUFFIX}"),
                partial(
                    gap_probe_lines,
                    gaps,
                    checkpoint,
                    liberty_paths,
                    route_layers,
                    signal_range,
                ),
                threads=threads,
                timeout_s=timeout_s,
                engine_logs=engine_logs,
                repo_root=repo_root,
            )
    block = gap_report(gaps, stdout, failure)
    for warning in _block_warnings(block):
        _warn.warn(format_warning_line(warning))
    return {"macro_pin_gaps": block}
