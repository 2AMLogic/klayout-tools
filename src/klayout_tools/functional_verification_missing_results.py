"""The leads a transcript holds for a cocotb run that left no ``results.xml``
(issues #1103 and #11266).

``_fv._parse_run_results`` raises ``parse_results_xml``'s own "produced no
results file" error for that case with the first lead found here appended --
and nothing appended when the transcripts hold none, so a plain crash keeps
its plain message. Two leads, in this order:

1. **A library the simulator could not load** (issue #11266). cocotb's GPI
   logs ``utils_dyn_open`` failing and then ``gpi_load_users`` giving up
   when the dynamic loader refuses ``libpython``, so embedded Python never
   starts and no test runs. Neither pre-flight reports it: the wheel tag
   only asks what cocotb was built for, and the runtime probe is
   inconclusive by design when ``vvp`` cannot start Python (finding 4 in
   ``functional_verification_python_runtime``) -- its own transcript dies
   with its scratch directory. Each line is kept whole, because it names
   the library and, when the loader gave one, the unresolved symbol: that
   is what tells a libpython whose dependencies did not resolve from one
   that is missing.
2. **An interpreter-mismatch marker** (issue #1103): ``_fv``'s own scan and
   wording, unchanged.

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

from .functional_verification_python_runtime import _interpreter_mismatch_hint

#: Lower-cased fragments of the lines cocotb's GPI logs when the dynamic
#: loader refuses a library inside the simulator (issue #11266). A line is
#: compared case-insensitively: the third spelling is taken from the issue,
#: not from a transcript.
LIBRARY_LOAD_FAILURE_MARKERS = (
    "unable to open lib",
    "error loading library",
    "failed to open using dlopen",
)

#: How many distinct loader-error lines one error message quotes. The quote
#: is a lead, not the transcript; cocotb loads a handful of libraries at most.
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
        except OSError:
            continue
    return failures[:LIBRARY_LOAD_FAILURE_QUOTE_LIMIT]


def _library_load_failure_hint(engine: str, failures: list[str]) -> str:
    """The post-run augmentation of a missing ``results.xml`` (issue #11266)
    when a transcript reports a library the simulator could not load: those
    lines, quoted, as the lead.

    Its own wording, not :func:`_interpreter_mismatch_hint`: nothing here is
    about *which* CPython was loaded. The loader refused a library cocotb
    asked for inside the simulator, so embedded Python never started and no
    test ran. The lines carry the evidence -- the library path, and the
    ``undefined symbol`` when the loader gave one -- so klt adds only what a
    wrapper launcher does to the library search path.
    """
    quoted = "; ".join(repr(line) for line in failures)
    return (
        f"probable cause: the {engine} transcript reports a library the "
        f"simulator process could not load: {quoted} -- the dynamic loader "
        "refused a library cocotb asked for inside the simulator, so embedded "
        "Python never started and no test ran. An 'undefined symbol' in a "
        "quoted line means the library was found but one of its dependencies "
        "did not resolve: a launcher that is a wrapper script (OSS CAD "
        "Suite's bin/vvp, for one) puts its own lib/ ahead of the system "
        "libraries for everything the simulator loads afterwards, so a system "
        "libpython can pick up an older libexpat. Check that the quoted "
        "library exists and that its dependencies resolve inside the "
        "simulator's process."
    )


def _missing_results_hint(engine: str, *log_paths: str) -> str | None:
    """The lead for a run whose ``results.xml`` is missing: the loader errors
    a transcript in ``log_paths`` reports (issue #11266), else the
    interpreter-mismatch augmentation (issue #1103), else ``None``."""
    failures = _scan_library_load_failures(*log_paths)
    if failures:
        return _library_load_failure_hint(engine, failures)
    diagnostic = _fv._scan_interpreter_mismatch_diagnostics(*log_paths)
    if diagnostic is None:
        return None
    return _interpreter_mismatch_hint(engine, diagnostic)


# Imported last so that whichever module is imported first, the other finds
# every name it needs already defined (no load-time cycle).
from . import functional_verification as _fv  # noqa: E402
