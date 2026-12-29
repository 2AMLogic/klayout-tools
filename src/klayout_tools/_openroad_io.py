"""The script, metrics, and error-text contract around an OpenROAD run,
shared by ``klt place-and-route`` and ``klt sta`` (issue #8051).

``write_script``, ``read_metrics``, and ``format_engine_error`` were each
duplicated -- verbatim, or modulo the error class and the noun a verb uses
for a run -- in ``place_and_route_script.py``/``place_and_route.py`` and
``post_route_sta.py``. They live here as the single source of truth so the
two verbs cannot drift: every caller passes its own ``error_cls`` and
``label``/``context``, so each error string stays byte-identical to its
pre-sharing form. :func:`klayout_tools._openroad_engine.run_openroad` is the
step between the write and the read; these sit in their own module rather
than beside it because ``_openroad_engine.py`` is at its file-size ceiling
(the ratchet, issue #2766) -- the same precedent as
``_openroad_mount_hint.py`` (issue #5753).
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterable
from typing import Any, AnyStr

from ._openroad_engine import OpenRoadResult, openroad_version
from ._tcl import TCL_METACHARACTERS

#: Bound on the stderr head quoted when OpenROAD rejects its invocation
#: without a diagnostic (issue #9763).
_STDERR_HEAD_LINES = 5
_STDERR_TAIL_LINES = 3


def script_stem(name: str) -> str:
    """``name`` as a generated OpenROAD script may be named after it
    (issue #11679).

    OpenROAD splices its script argument into Tcl source, so a script whose
    own file name holds a Tcl metacharacter never opens -- and the verbs
    name scripts after identifiers a caller controls: ``pnr_<top>_<stage>.tcl``
    after ``hdl_toplevel``, ``sta_<input stem>.tcl`` after the netlist. A
    Yosys ``$paramod\\some_module\\N=8`` escaped identifier is such a top.
    Each character of :data:`~klayout_tools._tcl.TCL_METACHARACTERS` is
    percent-encoded (``$`` as ``%24``, ``\\`` as ``%5C``, a space as
    ``%20``), the way corner names already are. ``%`` itself is encoded too
    (``%25``), so two names never share a script (``a b`` and ``a%20b``); a
    name holding none of these comes back byte-for-byte. Only *script* names
    need this: metrics, SDF and other outputs keep the caller's spelling."""
    return "".join(
        f"%{ord(char):02X}" if char == "%" or char in TCL_METACHARACTERS else char
        for char in name
    )


def stage_script_path(output_dir: str, hdl_toplevel: str, stage: str) -> str:
    """``<output_dir>/pnr_<top>_<stage>.tcl`` with ``hdl_toplevel`` through
    :func:`script_stem` -- the one spelling of a stage script's name, for
    the writer (:mod:`klayout_tools.place_and_route`) and the reader that
    tells whether a stage ran (:mod:`klayout_tools.place_and_route_search_outputs`)."""
    return os.path.join(output_dir, f"pnr_{script_stem(hdl_toplevel)}_{stage}.tcl")


#: One frame of the stack trace OpenROAD's crash handler prints for a run
#: that dies on a signal -- ``<n># <symbol or 0x<address>> in <object>``,
#: numbered from the innermost frame -- and the least number of them in a
#: row that is read as the trace (issue #11572).
_STACK_FRAME_RE = re.compile(r"^\s*\d+#\s")
_CRASH_TRACE_MIN_FRAMES = 2

#: The engine's splash line, ``OpenROAD <version>``, as every script
#: invocation opens its stdout with (issue #10155). ``<version>`` is the
#: build string ``openroad -version`` reports, and the whole line must be
#: that and nothing else. The build must have a real version shape: a tag
#: (an optional ``v`` then a leading digit, e.g. ``26Q3`` or ``v2.0``),
#: optionally ``git describe``'s ``-<commits>-g<hash>`` suffix and a
#: ``-dirty`` mark -- ``26Q3-2056-g41a28926b9`` (live, 2026-12-21),
#: ``v26Q4-1310-g98c6045c72`` and the older ``v2.0-17598-ga008522d8``. A
#: word (``OpenROAD could not open ...``), a path, a cut-off suffix
#: (``26Q3-20``) or a non-ASCII character is not a build string.
_OPENROAD_BANNER_RE = re.compile(
    r"OpenROAD[ \t]+"
    r"(v?[0-9][0-9A-Za-z.]*(?:-[0-9]+-g[0-9a-f]{7,40})?(?:-dirty)?)",
    re.ASCII,
)


def write_script(
    script_path: str, lines: list[str], *, label: str, error_cls: type[Exception]
) -> None:
    """Write the Tcl ``lines`` OpenROAD will run, one per line with a
    trailing newline. A write failure raises ``error_cls`` naming ``label``
    (``"place-and-route"`` / ``"sta"``) so each verb keeps its own error
    type and wording."""
    try:
        with open(script_path, "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
    except OSError as exc:
        raise error_cls(
            f"could not write {label} script '{script_path}': {exc}"
        ) from exc


def format_engine_error(
    completed: OpenRoadResult,
    *,
    context: str,
    hints: Iterable[str | None] = (),
) -> str:
    """The ``openroad <context> failed: <diagnostic>`` message for a failed
    OpenROAD run, each recognized ``hints`` entry appended as a further
    ``--`` clause in the caller's order (``None`` entries are skipped).

    Prefers a bracketed ``[ERROR ...]`` diagnostic OpenROAD itself printed
    -- on either stream, first occurrence -- over a bare ``Error:`` trailer
    line (just ``<script>.tcl, <line> <code>``, no message text) that
    reliably follows it on a Tcl-level failure at ``-exit`` (issue #1079).
    Only when no bracketed diagnostic is present does the last bare
    ``Error:`` line win, on either stream; with neither, the last three
    lines of stderr (or stdout) stand in for the diagnosis.

    A run that died on a signal (a negative ``returncode``) is read first:
    when either stream holds a stack trace, all of it is carried -- the last
    three lines alone name no function of the crash (issue #11572) -- and
    the stderr head is left out, as the trace already shows stderr. With no
    trace to find, a signal death reads like any other undiagnosed exit.

    ``context`` is the caller's own noun for the run -- ``klt
    place-and-route`` passes ``'<stage>' stage``, ``klt sta`` passes ``"sta
    run"`` -- so the two verbs keep their exact pre-sharing wording.
    """
    bracket_lines: list[str] = []
    bare_error_lines: list[str] = []
    for stream in (completed.stdout or "", completed.stderr or ""):
        for line in stream.splitlines():
            stripped = line.strip()
            if "[ERROR" in stripped:
                bracket_lines.append(stripped)
            elif stripped.startswith("Error:"):
                bare_error_lines.append(stripped)

    tail_lines = (completed.stderr or completed.stdout or "").strip().splitlines()
    trace = _crash_trace(completed) if completed.returncode < 0 else None
    if trace is not None:
        message = (
            f"openroad {context} exited with code {completed.returncode}: "
            + " ".join(trace)
        )
        message += _rejected_invocation_clauses(completed, quote_head=False)
    elif bracket_lines:
        message = f"openroad {context} failed: {bracket_lines[0]}"
    elif bare_error_lines:
        message = f"openroad {context} failed: {bare_error_lines[-1]}"
    else:
        tail = (
            " ".join(tail_lines[-_STDERR_TAIL_LINES:])
            if tail_lines
            else "no output captured"
        )
        message = f"openroad {context} exited with code {completed.returncode}: {tail}"
        if completed.returncode not in (0, None):
            message += _rejected_invocation_clauses(completed)
    return message + "".join(f" -- {hint}" for hint in hints if hint is not None)


def _crash_trace(completed: OpenRoadResult) -> list[str] | None:
    """The stack trace in ``completed``'s output: every line from the first
    run of at least :data:`_CRASH_TRACE_MIN_FRAMES` frame lines to the end
    of stderr, else of stdout -- or ``None`` when neither holds one. A line
    between frames is kept too: another thread may print through a trace,
    and the frames after it are still the crash's."""
    for stream in (completed.stderr or "", completed.stdout or ""):
        lines = stream.strip().splitlines()
        start: int | None = None
        for index, line in enumerate([*lines, ""]):
            if _STACK_FRAME_RE.match(line):
                if start is None:
                    start = index
            elif start is not None:
                if index - start >= _CRASH_TRACE_MIN_FRAMES:
                    return lines[start:]
                start = None
    return None


def _rejected_invocation_clauses(
    completed: OpenRoadResult, *, quote_head: bool = True
) -> str:
    """The extra ``--`` clauses for a non-zero exit with no diagnostic: the
    stderr head (unless ``quote_head`` is false, for a message that already
    carries the whole of stderr's crash trace) and the engine version."""
    stderr_lines = (completed.stderr or "").strip().splitlines()
    clauses = ""
    if quote_head and len(stderr_lines) > _STDERR_TAIL_LINES:
        head = " | ".join(line.strip() for line in stderr_lines[:_STDERR_HEAD_LINES])
        clauses += f" -- first stderr lines: {head}"
    version = openroad_version()
    if version is not None:
        clauses += f" -- openroad -version: {version}"
    return clauses


def openroad_banner_version(head: str | bytes) -> str | None:
    """The build string named by the ``OpenROAD <version>`` banner a script
    invocation opens its output with (issue #10155), or ``None``.

    OpenROAD prints its splash before the first script command runs, so
    the first line of every retained ``openroad-logs/<id>/stdout.log``
    reads e.g. ``OpenROAD 26Q3-2056-g41a28926b9`` (verified live against
    a real run's retained log, 2026-12-21). That line names the build that
    actually ran the script -- evidence a one-shot ``openroad -version``
    probe cannot improve on, and the recovery when the probe is too slow
    to answer (a container wrapper pays ``docker run`` startup on every
    invocation, so on a loaded host the probe can exceed its 5 s budget
    while every stage, with its own larger budget, completes).

    Only the first non-blank line counts: an ``OpenROAD <token>``-shaped
    line further down a transcript is an echoed message, not the engine's
    own claim about its build, and must never pass for one. That line must
    be newline-terminated (an unterminated one may be cut off mid-token)
    and must be exactly the banner (:data:`_OPENROAD_BANNER_RE`). ``head``
    may be the raw bytes of a log's head: the banner line is then decoded
    strictly, so undecodable bytes resolve nothing, as the
    ``openroad -version`` probe treats undecodable output. Anything else
    is ``None`` -- never a wrong string.
    """
    if isinstance(head, bytes):
        raw = _first_terminated_line(head.split(b"\n"))
        try:
            line = None if raw is None else raw.decode("utf-8")
        except UnicodeDecodeError:
            return None
    else:
        line = _first_terminated_line(head.split("\n"))
    if line is None:
        return None
    match = _OPENROAD_BANNER_RE.fullmatch(line.strip(" \t\r"))
    return match.group(1) if match else None


def _first_terminated_line(lines: list[AnyStr]) -> AnyStr | None:
    """The first non-blank entry of ``lines`` (a ``split`` on newline), or
    ``None`` when there is none or it is the unterminated last piece."""
    for line in lines[:-1]:
        if line.strip():
            return line
    return None


def read_metrics(
    metrics_path: str,
    *,
    label: str,
    error_cls: type[Exception],
    object_pairs_hook: Any = dict,
) -> dict[str, Any]:
    """Load and validate the ``-metrics`` JSON file a successful OpenROAD
    run leaves at ``metrics_path``. Any problem -- missing, unreadable, not
    JSON, not an object -- raises ``error_cls`` with a message naming
    ``label`` (``"'route' stage"`` / ``"sta"``) so each verb keeps its own
    error type and wording. ``object_pairs_hook`` is forwarded to
    :func:`json.load`."""
    if not os.path.isfile(metrics_path):
        raise error_cls(
            "openroad exited successfully but did not produce the expected "
            f"{label} metrics file '{metrics_path}'"
        )
    try:
        with open(metrics_path, encoding="utf-8") as handle:
            data = json.load(handle, object_pairs_hook=object_pairs_hook)
    except (OSError, UnicodeDecodeError) as exc:
        raise error_cls(
            f"could not read {label} metrics '{metrics_path}': {exc}"
        ) from exc
    except json.JSONDecodeError as exc:
        raise error_cls(
            f"{label} metrics '{metrics_path}' is not valid JSON: {exc}"
        ) from exc
    if not isinstance(data, dict):
        raise error_cls(f"{label} metrics '{metrics_path}' must contain a JSON object")
    return data
