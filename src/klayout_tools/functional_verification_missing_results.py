"""The leads a transcript holds for a cocotb run that left no ``results.xml``
(issues #1103, #11266 and #12482).

``_fv._parse_run_results`` raises ``parse_results_xml``'s own "produced no
results file" error for that case with the first lead found here appended --
and nothing appended when the transcripts hold none, so a plain crash keeps
its plain message. Four leads, in this order:

1. **A library the simulator could not load** (issue #11266). cocotb's GPI
   logs ``utils_dyn_open`` failing and then ``gpi_load_users`` giving up
   when the dynamic loader refuses ``libpython`` at startup. Loader errors
   can also come from Python testbench code after startup. The wheel tag
   describes what cocotb was built for, and the runtime probe is inconclusive
   when ``vvp`` cannot start Python (finding 4 in
   ``functional_verification_python_runtime``). Each quoted line can name
   the library and the unresolved symbol, when the loader reports one.
2. **A cocotb discovery exception** (issue #12482). When cocotb fails to
   import a testbench, the exception names the missing module or symbol.
3. **An interpreter-mismatch marker** (issue #1103). A libpython from another
   minor release also breaks Python's own startup, and that traceback blames
   the standard library (finding 5 in ``functional_verification_python_runtime``).
   Any traceback from outside discovery is therefore quoted after this hint,
   not instead of it.
4. **Any other Python traceback**, when there is no marker.

The loader error goes first because a bundled ``vvp`` (OSS CAD Suite's, for
one) prints the benign ``Unexpected sys.executable`` banner on its way to
the loader error, and the banner says nothing about why the run died.

Like the other modules split out of ``functional_verification.py``, names
that stay there are reached as ``_fv.<name>`` at call time, so
monkeypatching them on ``klayout_tools.functional_verification`` still takes
effect. Nothing here raises: a lead is diagnostic-only, and a missing or
unreadable transcript contributes nothing -- the posture ``_fv._log_tail``
takes.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

#: Case-insensitive fragments of library load errors (issue #11266).
#: The third spelling comes from the issue's description.
LIBRARY_LOAD_FAILURE_MARKERS = (
    "unable to open lib",
    "error loading library",
    "failed to open using dlopen",
)

#: Maximum number of distinct loader-error lines to quote.
LIBRARY_LOAD_FAILURE_QUOTE_LIMIT = 6


def _scan_library_load_failures(*log_paths: str) -> list[str]:
    """The distinct lines in ``log_paths`` that report a library the simulator
    process could not load (issue #11266), in first-seen order and at most
    :data:`LIBRARY_LOAD_FAILURE_QUOTE_LIMIT` of them."""
    failures: list[str] = []
    for log_path in log_paths:
        try:
            with open(log_path, encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    stripped = line.strip()
                    folded = stripped.casefold()
                    if (
                        any(marker in folded for marker in LIBRARY_LOAD_FAILURE_MARKERS)
                        and stripped not in failures
                    ):
                        failures.append(stripped)
                        if len(failures) == LIBRARY_LOAD_FAILURE_QUOTE_LIMIT:
                            return failures
        except OSError:
            continue
    return failures


def _library_load_failure_hint(engine: str, failures: list[str]) -> str:
    """The post-run augmentation of a missing ``results.xml`` (issue #11266)
    when a transcript reports a library the simulator could not load: those
    lines, quoted, as the lead.

    The quoted lines can come from simulator startup or testbench code.
    Quotes that mention ``libpython`` get conditional startup advice.
    """
    quoted = "; ".join(repr(line) for line in failures)
    hint = (
        f"probable cause: the {engine} transcript reports a library the "
        f"simulator process could not load: {quoted}. An 'undefined symbol' in a "
        "quoted line means the loader found the library but could not resolve a "
        "symbol. Check that the quoted library exists and that its dependencies "
        "resolve inside the simulator process."
    )
    if any("libpython" in line.casefold() for line in failures):
        hint += (
            " If the simulator failed to load libpython during initialization, "
            "cocotb may have been unable to start. OSS CAD Suite's bin/vvp puts "
            "its own lib/ ahead of the system libraries, so a system libpython "
            "can pick up an older libexpat."
        )
    return hint


_DISCOVERY_FRAME = re.compile(
    r'  File "(?:.*[/\\])?cocotb[/\\]regression\.py", line \d+, in discover_tests'
)

#: The line that ends a traceback: an exception type, alone or before ": " and
#: its message. The message group is empty when the text starts on the next line.
_EXCEPTION_SUMMARY = re.compile(r"([\w.<>]+)(?::(?: (.*))?)?")


def _traceback_exceptions(lines: Iterator[str]) -> Iterator[tuple[str, bool]]:
    """Yield each exception summary and whether its stack includes cocotb discovery.

    Any exception type can end a discovery stack. Elsewhere the type must end in
    ``Error`` or ``Exception``, so stray output is not mistaken for one.
    """
    in_traceback = False
    discovery = False
    for raw in lines:
        line = raw.rstrip()
        # Simulator stdout can leave a partial line before Python writes the header.
        if line.endswith("Traceback (most recent call last):"):
            in_traceback = True
            discovery = False
        elif not in_traceback or not line:
            continue
        elif line[0].isspace():
            if _DISCOVERY_FRAME.fullmatch(line):
                discovery = True
        else:
            in_traceback = False
            summary = _EXCEPTION_SUMMARY.fullmatch(raw.rstrip("\n"))
            if summary and (discovery or summary[1].endswith(("Error", "Exception"))):
                if summary[2] == "":
                    line = f"{line} {next(lines, '').strip()}".rstrip()
                yield line, discovery


def _scan_traceback_exception(*log_paths: str) -> tuple[str | None, bool]:
    """The exception to quote, and whether it ended cocotb discovery.

    A discovery failure beats earlier handled exceptions. Otherwise keep the
    first summary, ahead of any cleanup failure.
    """
    fallback = None
    for log_path in log_paths:
        try:
            with open(log_path, encoding="utf-8", errors="replace") as handle:
                for summary, discovery in _traceback_exceptions(handle):
                    if discovery:
                        return summary, True
                    fallback = fallback or summary
        except OSError:
            continue
    return fallback, False


def _missing_results_hint(engine: str, *log_paths: str) -> str | None:
    """The first lead in the module docstring's order, or ``None``."""
    failures = _scan_library_load_failures(*log_paths)
    if failures:
        return _library_load_failure_hint(engine, failures)
    exception, discovery = _scan_traceback_exception(*log_paths)
    if not discovery:
        diagnostic = _fv._scan_interpreter_mismatch_diagnostics(*log_paths)
        if diagnostic is not None:
            hint = _interpreter_mismatch_hint(engine, diagnostic)
            if exception:
                hint += f" The transcript also contains {exception!r}."
            return hint
    if exception:
        return f"probable cause: the {engine} transcript contains {exception!r}"
    return None


# Both imports can load functional_verification, which imports _missing_results_hint.
from . import functional_verification as _fv  # noqa: E402
from .functional_verification_python_runtime import _interpreter_mismatch_hint  # noqa: E402
