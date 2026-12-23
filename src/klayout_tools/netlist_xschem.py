"""The xschem subprocess behind ``klt netlist``: launch, bound, stop, probe.

Split out of :mod:`klayout_tools.netlist` (issue #8678) so that module stays
under its file-size ratchet; the behaviour is unchanged. Everything that
touches the xschem process lives here -- the forced flag set, the private
process group and its SIGTERM->SIGKILL escalation on timeout (issue #55; see
:mod:`klayout_tools.netlist`'s module docstring for why a hang, not an error,
is the failure this exists for), the command line with its forced ``--tcl``
command, and the ``--version`` probe. Its only dependency inside the
``netlist`` group is :mod:`klayout_tools.netlist_export`, for
:class:`NetlistError`.
"""

from __future__ import annotations

import os
import re
import signal
import subprocess
import time
from collections.abc import Callable

from .netlist_export import NetlistError

#: The flags this wrapper **always** passes, whatever the caller asks for:
#:
#: - ``-n`` netlist the given schematic (the reason we are running at all);
#: - ``-s`` SPICE netlist format (this slice exports SPICE only);
#: - ``-q`` quit once the command line has been processed;
#: - ``-x`` do **not** use X -- the load-bearing one (see
#:   :mod:`klayout_tools.netlist`'s module docstring: omitting it hangs rather
#:   than failing);
#: - ``-r`` do not use readline, so a batch run can never block on an
#:   interactive Tcl prompt.
#:
#: Order is fixed so ``xschem.argv`` in the payload is stable and diffable.
FORCED_XSCHEM_FLAGS = ("-n", "-s", "-q", "-x", "-r")

#: The part of :data:`FORCED_XSCHEM_TCL` that puts the stock ``devices/``
#: library on the search path, so it resolves wherever the *running* xschem
#: keeps it (issue #10029).
#: A symbol reference carries its directory part (``devices/ipin.sym``) and
#: xschem looks it up as ``<search path>/devices/ipin.sym``, so the stock
#: library's parent -- ``$XSCHEM_SHAREDIR/xschem_library`` -- must be on
#: ``XSCHEM_LIBRARY_PATH``. xschem's built-in default instead names its
#: compile-time prefix, which an ``XSCHEM_SHAREDIR`` wrapper or a relocated
#: unpack leaves pointing nowhere, and an rc file that starts with ``set
#: XSCHEM_LIBRARY_PATH {}`` (the usual PDK rc) drops it altogether. The Tcl
#: variable ``XSCHEM_SHAREDIR`` is xschem's own answer -- environment
#: override, source tree, then compile-time prefix, in xschem's order -- so
#: klt never guesses the location. It has to be Tcl: xschem ignores an
#: ``XSCHEM_LIBRARY_PATH`` exported to it. xschem evaluates ``--tcl`` after
#: every rc file. xschem falls back to its working directory after searching
#: configured paths. Append ``.`` before the stock root to preserve that lookup.
STOCK_LIBRARY_TCL = (
    'if {[file isdir "$XSCHEM_SHAREDIR/xschem_library/devices"]} '
    "{append XSCHEM_LIBRARY_PATH $tcl_platform(pathSeparator) . "
    '$tcl_platform(pathSeparator) "$XSCHEM_SHAREDIR/xschem_library"}'
)

#: The start of each line :data:`FORCED_XSCHEM_TCL` prints on stdout:
#: xschem's effective ``XSCHEM_LIBRARY_PATH`` follows it on the line (issue
#: #10845). An ``unresolved_symbol`` error lists those entries, so "fix the
#: symbol path" names the path to fix.
LIBRARY_PATH_MARK = "klt-xschem-library-path:"

#: One report line. An unset ``XSCHEM_LIBRARY_PATH`` is reported as empty
#: rather than failing: xschem keeps running after a failed ``--tcl``, but it
#: runs no further part of the command, and the stock-library append after
#: this one must still run.
_LIBRARY_PATH_REPORT_TCL = (
    f'puts "{LIBRARY_PATH_MARK}'
    '[expr {[info exists XSCHEM_LIBRARY_PATH] ? $XSCHEM_LIBRARY_PATH : {}}]"'
)

#: The complete forced ``--tcl`` value, and the only one: xschem keeps the
#: last ``--tcl`` it is given, so the report and :data:`STOCK_LIBRARY_TCL`
#: share one command. The path is printed before and after the stock library
#: is appended, so the entries that follow the first report's are klt's own.
FORCED_XSCHEM_TCL = "; ".join(
    (
        _LIBRARY_PATH_REPORT_TCL,
        STOCK_LIBRARY_TCL,
        _LIBRARY_PATH_REPORT_TCL,
        "flush stdout",
    )
)

#: Default xschem executable. Overridable (``--xschem-binary``) for a pinned
#: install, a PATH wrapper, or a test stub -- never to change the flag set.
DEFAULT_XSCHEM_BINARY = "xschem"

#: Default wall-clock bound on the xschem run, in seconds. A real batch
#: netlist of a block completes in well under a second (issue #55 measured
#: ~0.1s with ``-x``); this bound exists for the *hang*, so it is generous
#: enough never to cut off honest work and short enough that a wedged run
#: fails inside an agent's attention span rather than after an hour.
DEFAULT_TIMEOUT_S = 120.0

#: How long to wait after SIGTERM before escalating to SIGKILL. Short on
#: purpose: a *healthy* xschem never needs it (it has already exited), and the
#: failure this exists for ignores SIGTERM entirely, so waiting longer only
#: delays the error.
SIGTERM_GRACE_S = 2.0

#: Seconds the ``xschem --version`` probe may take. Short on purpose: the probe
#: is a courtesy, and a version that cannot be read quickly is reported as
#: ``null`` rather than waited for.
VERSION_PROBE_TIMEOUT_S = 10.0

_XSCHEM_VERSION_RE = re.compile(r"\d+\.\d+\.\d+")

#: What :func:`_probe_xschem_version` runs ``xschem --version`` through:
#: :func:`_launch_xschem`'s shape, ``(argv, timeout_s) -> (status, out, err, s)``.
_LaunchFn = Callable[[list[str], float], tuple[int, str, str, float]]


def _signal_group(proc: subprocess.Popen, sig: int) -> None:
    """Send ``sig`` to ``proc``'s whole process group, falling back to the
    single process when the group cannot be addressed.

    The group, not the process: xschem's Tk startup can leave helpers behind,
    and signalling only the parent orphans them (issue #55 observed an
    xschem orphaned to launchd for over an hour). Never raises -- this is
    only ever called once a timeout has already been decided, and a signal
    that fails because the process just exited on its own is not a failure
    worth reporting over the timeout itself.

    **Never signals our own group.** ``start_new_session=True`` puts the child
    in its own session, so this cannot normally happen; the guard is here
    because the consequence if it ever did would be killing the ``klt`` run
    (and its parent shell) rather than the child.
    """
    pgid = None
    if hasattr(os, "killpg") and hasattr(os, "getpgid"):
        try:
            pgid = os.getpgid(proc.pid)
        except OSError:
            pgid = None
        if pgid is not None and pgid == os.getpgrp():
            pgid = None
    if pgid is not None:
        try:
            os.killpg(pgid, sig)
            return
        except OSError:
            pass
    try:
        proc.send_signal(sig)
    except (OSError, ValueError):
        pass


def _terminate_escalating(proc: subprocess.Popen) -> bool:
    """SIGTERM ``proc``'s group, then SIGKILL it if it is still alive after
    :data:`SIGTERM_GRACE_S`. Returns ``True`` if SIGKILL was needed.

    The escalation is not defensive boilerplate: issue #55 documents xschem
    wedged inside its own re-entered ``sig_handler``, where SIGTERM routes
    straight back into the wedge and is effectively ignored, so ``kill -9``
    was the only way to clean up. Treating SIGTERM as sufficient here would
    leave the hung process behind and report success at having stopped it.
    """
    _signal_group(proc, signal.SIGTERM)
    try:
        proc.wait(timeout=SIGTERM_GRACE_S)
        return False
    except subprocess.TimeoutExpired:
        pass
    _signal_group(proc, signal.SIGKILL)
    try:
        proc.wait(timeout=SIGTERM_GRACE_S)
    except subprocess.TimeoutExpired:  # pragma: no cover - SIGKILL is uncatchable
        pass
    return True


def _build_argv(
    *,
    xschem_binary: str,
    schematic: str,
    work_dir: str,
    rcfile: str | None,
) -> list[str]:
    """The complete xschem command line, assembled here and nowhere else.

    ``-o work_dir`` always points at a private temp directory, never at the
    caller's output path: the export is judged (and, under ``check``, diffed)
    before anything is written where a consumer could read it, so a hung or
    half-written run can never leave a plausible-looking artifact behind --
    which is exactly how issue #55's gf180-bandgap netlist went silently
    stale.

    ``--tcl FORCED_XSCHEM_TCL`` is as forced as the flag set: whatever rc
    file the caller passes, xschem evaluates it first and this command last,
    so the stock ``devices/`` library is on the search path after every
    entry the rc file set (:data:`STOCK_LIBRARY_TCL`, issue #10029), and the
    path is reported around that append (issue #10845).
    """
    argv = [xschem_binary, *FORCED_XSCHEM_FLAGS]
    if rcfile is not None:
        argv.extend(["--rcfile", rcfile])
    argv.extend(["--tcl", FORCED_XSCHEM_TCL])
    argv.extend(["-o", work_dir, schematic])
    return argv


def library_path_report(stdout: str) -> tuple[list[str], list[str]] | None:
    """The search path xschem reported on ``stdout``, or ``None`` when it
    did not (issue #10845).

    Returns the entries of ``XSCHEM_LIBRARY_PATH`` as the rc files left them
    and as :data:`FORCED_XSCHEM_TCL` left them, each split on
    ``os.pathsep`` -- the separator xschem splits the variable on -- and not
    filtered, so the first list's length is where klt's additions begin in
    the second. ``None`` unless both of the command's report lines are
    there: an xschem that printed no complete report has said nothing about
    the path, and an error must not list a path it cannot read.
    """
    lines = [
        line[len(LIBRARY_PATH_MARK) :]
        for line in stdout.splitlines()
        if line.startswith(LIBRARY_PATH_MARK)
    ]
    if len(lines) < 2:
        return None
    return lines[0].split(os.pathsep), lines[1].split(os.pathsep)


def without_library_path_report(stdout: str) -> str:
    """``stdout`` without the report lines :data:`FORCED_XSCHEM_TCL` prints.

    They are klt's own transport, read by :func:`library_path_report`, not
    xschem's output, so the payload's ``diagnostics`` does not carry them.
    """
    return "".join(
        line
        for line in stdout.splitlines(keepends=True)
        if not line.startswith(LIBRARY_PATH_MARK)
    )


def _launch_xschem(
    argv: list[str],
    timeout_s: float,
    env: dict[str, str] | None = None,
) -> tuple[int, str, str, float]:
    """Run ``argv`` under a ``timeout_s`` wall-clock bound.

    ``env`` replaces the child's environment when given; ``None`` inherits
    klt's own.

    Returns ``(exit_status, stdout, stderr, duration_s)``. The exit status is
    returned for the record, **not** as a verdict -- see the module docstring's
    point 2 and :func:`klayout_tools.netlist_export._resolve_produced_netlist`.

    Raises :class:`NetlistError` if the binary is missing, or if the bound is
    exceeded (after :func:`_terminate_escalating` has cleaned the process up).
    """
    started = time.monotonic()
    try:
        proc = subprocess.Popen(
            argv,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
            # The child gets its own session (and therefore its own process group) so
            # `_signal_group` has a group handle to kill -- see its docstring.
            start_new_session=True,
        )
    except FileNotFoundError as exc:
        raise NetlistError(
            f"could not launch xschem: {argv[0]!r} not found on PATH. Install "
            "xschem (https://xschem.sourceforge.io/) or pass "
            f"--xschem-binary with a path to it. ({exc})"
        ) from exc
    except OSError as exc:
        raise NetlistError(f"could not launch xschem ({argv[0]!r}): {exc}") from exc

    try:
        stdout, stderr = proc.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired as timeout_exc:
        killed = _terminate_escalating(proc)
        # Reap, and collect whatever the child managed to say before wedging.
        try:
            stdout, stderr = proc.communicate(timeout=SIGTERM_GRACE_S)
        except subprocess.TimeoutExpired:  # pragma: no cover - pipes are closed by now
            stdout, stderr = "", ""
        raise NetlistError(
            _timeout_message(argv, timeout_s, killed, stdout, stderr)
        ) from timeout_exc

    return proc.returncode, stdout or "", stderr or "", time.monotonic() - started


def _timeout_message(
    argv: list[str],
    timeout_s: float,
    killed: bool,
    stdout: str,
    stderr: str,
) -> str:
    """The actionable form of "xschem hung" (issue #55).

    Says the bound, says which signal actually stopped it, and names the one
    cause that produces this symptom in practice -- a GUI-initialising run
    stuck in the Tk event loop -- because the failure itself prints nothing
    and is not discoverable from the process state.
    """
    escalation = (
        "SIGTERM was ignored, so it was SIGKILLed" if killed else "it exited on SIGTERM"
    )
    detail = (stdout or stderr or "").strip()
    suffix = f" xschem's own output before the hang:\n{detail}" if detail else ""
    return (
        f"xschem did not complete within {timeout_s}s and was stopped "
        f"({escalation}); its whole process group was signalled, so nothing "
        "was left running. A batch netlist normally takes well under a "
        "second, so this is a hang rather than slow work: xschem wedges "
        "indefinitely when it initialises its GUI, and can then re-enter its "
        "own signal handler and stop responding to SIGTERM (issue #55). "
        f"`klt netlist` always passes {' '.join(FORCED_XSCHEM_FLAGS)}, so a "
        "missing -x is not the cause here -- check that the schematic's "
        "xschemrc does not launch anything interactive, then raise "
        f"--timeout-s if the design genuinely needs longer. No netlist was "
        f"written. Command: {' '.join(argv)}.{suffix}"
    )


def _probe_xschem_version(
    xschem_binary: str,
    *,
    timeout_s: float = VERSION_PROBE_TIMEOUT_S,
    launch_fn: _LaunchFn = _launch_xschem,
) -> str | None:
    """xschem's version (``"3.4.7"``), or ``None`` when it cannot be read.

    Runs through ``launch_fn`` (:func:`_launch_xschem`: own process group,
    bounded, SIGKILL escalation) because xschem can hang. Any failure --
    missing binary, timeout, unparseable output -- is ``None``, never an
    error. ``run_netlist`` passes its own module-level
    :data:`VERSION_PROBE_TIMEOUT_S` and :func:`_launch_xschem` explicitly, so
    a caller's monkeypatch of either on :mod:`klayout_tools.netlist` is
    honoured here too.
    """
    try:
        _, stdout, stderr, _ = launch_fn([xschem_binary, "--version"], timeout_s)
    except NetlistError:
        return None
    match = _XSCHEM_VERSION_RE.search(stdout or stderr)
    return match.group(0) if match else None
