"""Launching and judging a finished ``klayout -b -r`` run on a PDK-native
KLayout DRC deck script (issue #5444).

Split out of :mod:`klayout_tools.drc_klayout_engine` so the verdict run
(:func:`~klayout_tools.drc_klayout_engine.run_drc_klayout_engine`) and the
``--list-rule-categories`` listing
(:func:`~klayout_tools.drc_klayout_list.list_klayout_deck_rule_categories`)
share **one** ``klayout -b -r`` invocation shape rather than two copies that
can drift -- the deck-var ordering, the ``input``/``report`` pair and the
three launch failure modes are a contract, not an implementation detail.
:func:`deck_top_cells` resolves the cell checked and :func:`deck_input` names
the stream the deck reads; :func:`launch_klayout_deck` starts the process;
:func:`_check_klayout_run` judges the result and :func:`_klayout_deck_output`
keeps its scrubbed stdout (issue #8696, the completion half split out of the
engine).
"""

from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from ._c_stdout import output_dbu_problem
from ._layout import select_top_cells
from .decks.asap7_execution import timed_out_execution_fields
from .drc import CODE_KLAYOUT_UNAVAILABLE, CODE_MULTIPLE_TOP_CELLS, DrcError
from .drc_klayout_abort import (
    _KLAYOUT_DECK_ERROR_DETAIL_MAX_LINES,
    _klayout_deck_error_detail,
    _klayout_deck_error_lines,
    deck_aborted_error,
)
from .drc_klayout_artifacts import run_with_raw_logs
from .drc_klayout_progress import DeckWatch, KlayoutDeckTimeout, strip_progress
from .pdk_native_drc import gf180_main_path


def _cleanup_klayout_drc_work_dir(work_dir: str) -> None:
    """Remove a native run's scratch directory (report, input, derived deck)."""
    shutil.rmtree(work_dir, ignore_errors=True)


def deck_top_cells(layout: Any, path: str, top: str | None) -> list:
    """The top cell(s) a deck run of ``path`` covers, resolved before KLayout
    is launched (issue #3788): a deck reads ``$input`` as a single-top layout,
    so several top cells without ``top`` raise :class:`DrcError` here rather
    than let the deck die with a generic message."""
    top_cells = select_top_cells(layout, top, DrcError)
    if top is None and len(top_cells) > 1:
        names = ", ".join(sorted(cell.name for cell in top_cells))
        raise DrcError(
            f"'{path}' has {len(top_cells)} top cells ({names}); the klayout "
            "engine needs a single top cell -- pass --top to select one",
            code=CODE_MULTIPLE_TOP_CELLS,
        )
    return top_cells


def deck_input(
    work_dir: str, path: str, layout: Any, top_cells: list, top: str | None
) -> str:
    """The stream the deck reads for ``path``: the file itself, or -- for a
    ``top`` that is not the stream's sole top cell (one of several tops, or a
    child of a single top) -- a temporary GDS2 stream holding only that
    cell's subtree (issue #3788). The caller's file is untouched.

    Raises :class:`DrcError` before that stream is written for a database
    unit GDS2 cannot carry (issue #10527): KLayout's writer accepts one and
    leaves a stream that reads back at a zero unit, which the deck would
    then check.
    """
    if top is None or [cell.name for cell in layout.top_cells()] == [top]:
        return path
    input_path = os.path.join(work_dir, "input-top.gds")
    problem = output_dbu_problem(input_path, layout.dbu)
    if problem:
        raise DrcError(
            f"cannot write the '{top}' subtree of '{path}' for the deck: "
            f"the database unit ({layout.dbu!r} um) {problem}"
        )
    top_cells[0].write(input_path)
    return input_path


def _run_deck(
    cmd: list[str], raw_log_dir: Path | None, timeout_s: float, watch: DeckWatch
) -> subprocess.CompletedProcess[str]:
    """Run the deck with its output in files ``watch`` can follow: the ones to
    be retained in ``raw_log_dir``, else a scratch pair."""
    if raw_log_dir is not None:
        return run_with_raw_logs(cmd, raw_log_dir, timeout_s, watch)
    with tempfile.TemporaryDirectory(prefix="klt-drc-deck-logs-") as scratch:
        return run_with_raw_logs(cmd, Path(scratch), timeout_s, watch)


def launch_klayout_deck(
    klayout_exe: str,
    deck_file: str,
    *,
    input_path: str,
    report_path: str,
    deck_vars: dict[str, str] | None = None,
    timeout_s: float,
    prelude_files: tuple[str, ...] = (),
    raw_log_dir: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run ``klayout -b -r <deck_file> -rd input=... -rd report=...`` and
    return the finished process. Each prelude loads via ``-rm`` before ``-r``.

    ``deck_vars`` (issue #1302, CLI ``--deck-var name=value``) appends extra
    ``-rd`` script globals *after* the ``input``/``report`` pair, in
    insertion order.

    Raises :class:`DrcError` for the three ways the launch itself fails --
    a missing binary (``code="klayout_unavailable"``), any other ``OSError``
    starting it (same code), and a wall-clock overrun. Judging the *result*
    is :func:`_check_klayout_run`'s job (below): this helper never inspects
    the exit status or the report file.
    """
    cmd = [klayout_exe, "-b"]
    for prelude in prelude_files:
        cmd.extend(["-rm", prelude])
    cmd.extend(
        [
            "-r",
            # GF180 loads sibling Ruby files relative to this exact script path.
            gf180_main_path(deck_file) or deck_file,
            "-rd",
            f"input={input_path}",
            "-rd",
            f"report={report_path}",
        ]
    )
    for name, value in (deck_vars or {}).items():
        cmd.extend(["-rd", f"{name}={value}"])
    watch = DeckWatch()
    try:
        return _run_deck(cmd, raw_log_dir, timeout_s, watch)
    except FileNotFoundError as exc:
        raise DrcError(
            "could not launch klayout: binary not found on PATH. "
            "Install KLayout (https://www.klayout.de/build.html) or "
            "omit --engine klayout to use the curated deck instead. "
            f"({exc})",
            code=CODE_KLAYOUT_UNAVAILABLE,
        ) from exc
    except OSError as exc:
        raise DrcError(
            f"could not launch klayout: {exc}. Check that a system "
            "KLayout (https://www.klayout.de/build.html) is installed "
            "and executable, or omit --engine klayout to use the "
            "curated deck instead.",
            code=CODE_KLAYOUT_UNAVAILABLE,
        ) from exc
    except subprocess.TimeoutExpired as exc:
        # Both spellings (issue #11420): with a request document -- the only
        # form a batch job runs -- the flag is refused as mutually exclusive.
        raise KlayoutDeckTimeout(
            f"klayout did not complete within {timeout_s}s (raise "
            "--timeout-s, or timeout_s in the request document, to allow "
            "more time)",
            watch,  # issues #12297, #12373
            timed_out_execution_fields(
                deck_file, deck_vars, [name for name, _ in watch.markers]
            ),
        ) from exc


#: KLayout died by a signal before writing a report (issue #11340): a crash
#: in the klayout application, not a deck-script error, and the one
#: ``--engine klayout`` failure a caller may reasonably rerun unchanged.
CODE_KLAYOUT_CRASHED = "klayout_crashed"

#: Appended to every crash message (issue #11340). The report's backtrace sat
#: in a worker thread of a deep-mode boolean operation and the identical
#: invocation succeeded on a retry, so a rerun and a lower deck thread count
#: are each worth trying. Both stay hedged: the race is an inference from that
#: backtrace, not a diagnosis, and the thread-count global belongs to the deck
#: (``$thr`` in ``sky130A_mr.drc``, ``threads`` in gf180mcu's, hardcoded
#: ``threads(4)`` in ``sky130A.lydrc``), so klt names neither the variable
#: nor a cause, and never claims a value took effect.
_KLAYOUT_CRASH_HINT = (
    "Such a crash can be intermittent, so the same invocation may succeed "
    "on a rerun. If it repeats, one lever to try is a lower thread count "
    "for the deck's DRC operations, passed with --deck-var under the deck's "
    "own global name. That name is the deck's to choose -- some decks "
    "hardcode the count -- so klt names neither the variable nor a "
    "confirmed cause, and does not confirm that a value took effect (see "
    "docs/cli/drc.md, 'Machine-readable failure codes')."
)

_SIGNAL_NUMBER_RE = re.compile(
    r"^ERROR: Signal number:[ \t]+([0-9]+)[ \t]*$", re.MULTILINE
)


def _klayout_crash_signal(returncode: int, output: str) -> str | None:
    """Name the signal that killed klayout, or None when it did not crash.

    POSIX reports death by signal as a negative return code; klayout's own
    crash handler can instead print the line ``ERROR: Signal number: N`` and
    exit normally.
    """
    number = -returncode if returncode < 0 else None
    if number is None:
        match = _SIGNAL_NUMBER_RE.search(output)
        number = int(match.group(1)) if match else None
    if number is None:
        return None
    try:
        return signal.Signals(number).name
    except ValueError:
        return f"signal {number}"


_DECK_OUTPUT_WORKDIR_PLACEHOLDER = "<klt-drc-klayout-workdir>"


def _klayout_deck_output(stdout: str | None, work_dir: str) -> dict[str, Any]:
    """Keep the deck's stdout as evidence, replacing the temporary work path.

    Progress marker lines (issue #12297) are dropped first. Preserve short logs
    verbatim after scrubbing. For longer logs, retain the tail (including any
    final summary) and report the line count.
    """
    text = strip_progress(stdout or "").replace(
        work_dir, _DECK_OUTPUT_WORKDIR_PLACEHOLDER
    )
    lines = text.splitlines()
    if len(lines) <= _KLAYOUT_DECK_ERROR_DETAIL_MAX_LINES:
        return {"stdout": text, "truncated": False, "line_count": len(lines)}
    return {
        "stdout": "\n".join(lines[-_KLAYOUT_DECK_ERROR_DETAIL_MAX_LINES:]),
        "truncated": True,
        "line_count": len(lines),
    }


def _check_klayout_run(
    completed: subprocess.CompletedProcess[str],
    report_path: str,
    *,
    allow_deck_errors: bool,
) -> tuple[list[str], bool]:
    """Judge a finished ``klayout -b -r`` run; raise :class:`DrcError` when its
    report cannot be trusted, else return ``(error_lines, deck_errored)``.

    ``deck_errored`` is true only when the run failed but ``allow_deck_errors``
    let the partial report through.

    A klayout that died by signal with no report at all is coded
    :data:`CODE_KLAYOUT_CRASHED` (issue #11340). A run that left a report
    file is judged by the deck-abort checks below.
    """
    if not os.path.isfile(report_path):
        # klayout -b -r can exit 0 even when the deck script errored out
        # before reaching report(...) -- never trust the exit code alone
        # (see :func:`run_drc_klayout_engine`'s docstring). No report file at
        # all means no trustworthy verdict is possible; surface klayout's own
        # stdout/stderr rather than a bare "no report" message. Not
        # tolerable via allow_deck_errors: there is no partial report to
        # accept here, only nothing at all.
        output = "\n".join(filter(None, (completed.stdout, completed.stderr))).strip()
        crash = _klayout_crash_signal(completed.returncode, output)
        if crash is not None:
            # A crash (#3811) is a klayout/deck bug, not a deck script
            # error: name it so it is not mistaken for a mistyped deck, and
            # code it (#11340) so a caller can tell it from a deck error, a
            # timeout or bad input without parsing the message.
            raise DrcError(
                f"klayout crashed ({crash}) before producing a report "
                f"file. {_KLAYOUT_CRASH_HINT} klayout's own output:\n{output}",
                code=CODE_KLAYOUT_CRASHED,
            )
        raise DrcError(
            "klayout did not produce a report file -- the deck script "
            "likely failed before completing. klayout's own output:\n" + output
        )

    # ...and the report file's presence is not a completion signal either
    # (issue #1941): a deck that called report(...) early and then aborted
    # leaves a partial report behind. Either of klayout's own failure
    # signals -- a non-zero exit status, or an ERROR-prefixed line in its
    # output -- means the rules after the abort never ran, so the partial
    # report's zero violations must not be reported as "clean".
    error_lines = _klayout_deck_error_lines(completed.stdout, completed.stderr)
    deck_errored = completed.returncode != 0 or bool(error_lines)
    if deck_errored and not allow_deck_errors:
        # Issue #2333: the *whole* captured output, not `error_lines`
        # alone -- the causal line is routinely not ERROR-prefixed.
        detail = _klayout_deck_error_detail(
            completed.stdout, completed.stderr, error_lines
        )
        raise deck_aborted_error(completed, error_lines, detail)
    return error_lines, deck_errored
