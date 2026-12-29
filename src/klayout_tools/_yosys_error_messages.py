"""Error-message builders for failed ``yosys`` runs, shared by the verbs.

``equiv.py``'s ``yosys_error_message`` and ``synthesize.py``'s
``synthesis_error_message`` lived in their respective verb modules, each
duplicating the other's structure; issue #1755's WASI-sandbox hint had
diverged between them precisely because the detection lived twice. They are
co-located here (with issue #5804's wasm-trap hint and issue #10195's
linked-input sandbox hint) so the hint detection
cannot silently diverge again. Kept out of ``equiv.py``/``synthesize.py``/
``_provenance.py`` because those files are under the per-file size ratchet
(the extraction pattern of e34fedfb1/c07980ca6).
"""

from __future__ import annotations

import contextlib
import os
import re
import subprocess

from . import macros as macro_spec
from ._provenance import wasi_sandbox_hint_if_applicable

# Issue #10195: what Yosys prints when a front end cannot open an input file.
# A WASI-sandboxed build (e.g. ``yowasp-yosys``) prints it for an input
# reached through a symbolic link it does not follow, although the host
# reads the file -- and request validation just did.
_FILE_NOT_FOUND_RE = re.compile(r"File `(.+)' not found or is a directory")

_LINKED_INPUT_SANDBOX_HINT = (
    "; the file '{path}' exists on the host, but a symbolic link sits in its "
    "path and a WASI-sandboxed build (e.g. yowasp-yosys) does not follow it, "
    "so the engine reports the file as missing. Replace the link with a copy "
    "of the file, or point request.yosys_binary (or $KLT_YOSYS_BINARY) at a "
    "native yosys build, which follows links. A link with a relative target "
    "is followed only while its target stays inside the same top-level "
    "directory."
)

# Issue #5804: a WASI yosys (e.g. ``yowasp-yosys``) runs inside a wasm32
# guest whose linear memory is capped at ~4 GiB. A heavy ``sat -seq <depth>``
# query over a large flattened netlist allocates roughly with design size x
# unroll depth and can exceed that ceiling; the guest's allocation failure
# unwinds out of the guest as a bare wasmtime trap -- no yosys ``ERROR:``
# line anywhere -- so the traceback shape below is the only signal. The
# boundary is design-dependent (the same script passes at one design size and
# traps two steps up), so no numeric ceiling is claimed anywhere.
_WASM_TRAP_RE = re.compile(r"wasmtime\._trap\.Trap|thrown Wasm exception")

_WASM_TRAP_HINT = (
    "; yosys died with a WebAssembly trap and no yosys ERROR of its own -- "
    "the 'yosys' on $PATH is a WASI/wasm build (e.g. yowasp-yosys), and the "
    "most likely cause is that the query exceeded the wasm32 guest's ~4 GiB "
    "linear-memory ceiling (e.g. a sat -seq <depth> unroll over a large "
    "flattened netlist). Point request.yosys_binary (or $KLT_YOSYS_BINARY) "
    "at a native yosys build, which has no such ceiling."
)


def wasm_trap_hint_if_applicable(output: str) -> str:
    """The wasm-trap hint if ``output`` carries the wasmtime trap signature
    (``wasmtime._trap.Trap`` or ``thrown Wasm exception``) -- otherwise
    ``""``.

    Shared by ``synthesize.py`` and ``equiv.py`` (issue #5804) so the
    wasm-memory-ceiling detection cannot silently diverge between verbs,
    the same failure mode issue #1755 fixed for
    ``wasi_sandbox_hint_if_applicable``. Callers consult this only in
    their no-``ERROR:`` tail branch: a run that produced a yosys ``ERROR:``
    line keeps that line's message and never sees the hint.

    A WASI yosys runs inside a wasm32 guest whose linear memory is capped
    at ~4 GiB; a query that allocates past the ceiling dies as a bare
    ``thrown Wasm exception`` trap with no yosys-side message, which the
    generic tail-of-output branch would otherwise echo verbatim. The hint
    names the ceiling and the ``request.yosys_binary``/
    ``$KLT_YOSYS_BINARY`` native-build remedy.
    """
    if not _WASM_TRAP_RE.search(output):
        return ""
    return _WASM_TRAP_HINT


def linked_input_sandbox_hint_if_applicable(error_line: str) -> str:
    """A sandboxed-build hint if ``error_line`` is Yosys's ``File `<path>'
    not found or is a directory`` shape *and* ``<path>`` is a regular file on
    the host whose ``os.path.realpath`` differs from its ``os.path.abspath``
    -- a symbolic link somewhere in it -- otherwise ``""`` (issue #10195).

    No engine probe, on the same inference as
    :func:`~klayout_tools._provenance.wasi_sandbox_hint_if_applicable`: the
    host can read the file and the engine says it is missing, and a native
    build follows links, so a run reporting this shape for such a path is a
    sandboxed one's. A path that does not exist is a different failure and
    gets nothing; neither does an existing file with no link in it, which a
    sandboxed build reads like any other. ``klt equiv`` resolves its liberty
    inputs where their targets can be represented safely
    (``_verilog_params.engine_liberty_target``), so this can name a Verilog input
    or a liberty input whose link path was retained. The hint names the
    path and the two remedies that work regardless of input kind.
    """
    match = _FILE_NOT_FOUND_RE.search(error_line)
    if not match:
        return ""
    path = match.group(1)
    if not os.path.isfile(path):
        return ""
    if os.path.normcase(os.path.realpath(path)) == os.path.normcase(
        os.path.abspath(path)
    ):
        return ""
    return _LINKED_INPUT_SANDBOX_HINT.format(path=path)


def yosys_error_message(stdout: str, stderr: str, returncode: int | None) -> str:
    """Build an actionable error message from a failed ``yosys -s`` run --
    mirrors ``synthesis_error_message`` below (both live here so their
    hint detection cannot diverge -- the issue #1755 lesson): prefers the
    last ``ERROR:`` line Yosys itself printed, falling back to a short tail
    of captured output.

    When the error line is the ``Can't open script file `<path>' for
    reading: No such file or directory`` shape *and* ``<path>`` verifiably
    exists on the host filesystem, appends a hint that the ``yosys`` on
    ``$PATH`` is likely a WASI-sandboxed build (e.g. ``yowasp-yosys``) whose
    sandbox does not preopen that path -- see issue #1368/#1755; for a path under
    the host temp dir the hint instead names the sandbox's private ``/tmp``
    mount and leads with relocating the request (issue #2453). A script
    path that genuinely does not exist is a different failure and is left
    unchanged.

    In the no-``ERROR:`` tail branch, a run whose captured output carries
    the wasmtime trap signature (``wasmtime._trap.Trap`` /
    ``thrown Wasm exception`` -- a WASI yosys build, e.g. yowasp-yosys,
    exhausting the wasm32 guest's ~4 GiB memory ceiling) appends the
    shared ``wasm_trap_hint_if_applicable`` hint naming the ceiling and
    the ``request.yosys_binary``/``$KLT_YOSYS_BINARY`` native-build remedy
    (issue #5804). Output carrying neither an ``ERROR:`` line nor a trap
    signature keeps today's tail-of-output message verbatim.

    When the error line is the ``File `<path>' not found or is a directory``
    shape *and* ``<path>`` is a regular file on the host reached through a
    symbolic link, appends the shared
    :func:`linked_input_sandbox_hint_if_applicable` hint (issue #10195): a
    WASI-sandboxed build does not follow the link, and the remedies are a
    copy of the file or the native-build override.
    """
    for stream in (stderr, stdout):
        error_lines = [line.strip() for line in stream.splitlines() if "ERROR:" in line]
        if error_lines:
            message = f"yosys equivalence check failed: {error_lines[-1]}"
            message += wasi_sandbox_hint_if_applicable(error_lines[-1])
            message += linked_input_sandbox_hint_if_applicable(error_lines[-1])
            return message

    tail_source = (stderr or stdout).strip().splitlines()
    snippet = " ".join(tail_source[-3:]) if tail_source else "no output captured"
    message = f"yosys exited with code {returncode}: {snippet}"
    return message + wasm_trap_hint_if_applicable(f"{stderr}\n{stdout}")


_SV_SOURCE_ERROR_RE = re.compile(r"(?:^|[\s/\\])\S*\.svh?:\d+:\s*ERROR:")


def _sv_frontend_hint_if_applicable(error_line: str) -> str:
    """Hint appended when Yosys's native ``-sv`` front end rejects a
    SystemVerilog construct (issue #4181).

    Yosys prefixes a parse error with ``<file>:<line>:``, so the source
    extension is read straight off the error line -- a ``.v`` source with
    the same syntax error gets no hint. Conservative table: only the
    unpacked-array-port class (``syntax error, unexpected '['`` while a
    port list is expected) is recognised; anything else returns ``""``.
    """
    if not _SV_SOURCE_ERROR_RE.search(error_line):
        return ""
    if "syntax error, unexpected '['" not in error_line:
        return ""
    return (
        " -- hint: this looks like an unpacked-array port (e.g. "
        "`input logic [31:0] a_i[2]`), a SystemVerilog construct Yosys's "
        "native `read_verilog -sv` front end does not support; rewrite it "
        "as a packed/flattened port or pre-convert the source"
    )


# Issue #11667: ABC's own Liberty reader refusing a library too small for its
# mapper (it prints the reason on stderr, below its `read_lib` banner on
# stdout), and the crash its `&nf` mapper produces instead on a three-class
# library with no buffer (a bare `ERROR: ABC failed with status 8B`).
_ABC_CELL_CLASSES_RE = re.compile(
    r"Library with only (\d+) cell classes cannot be used"
)
_ABC_CRASH_RE = re.compile(r"ERROR: ABC failed with status ([0-9A-Fa-f]+)")
_ABC_ERROR_RE = re.compile(r"^ABC: Error: (.+)$", re.MULTILINE)

_ABC_GENLIB_HINT = (
    " -- hint: set request.synthesis.abc_genlib to true to map through a gate "
    "library generated from this liberty's area/function attributes instead "
    '(klt synthesize docs, "Genlib mapping")'
)


def abc_library_hint_if_applicable(output: str, error_line: str) -> str:
    """Hint when ABC could not map against the Liberty (issue #11667).

    ``output`` is the failed run's captured stdout and stderr. Three shapes,
    in order of how much they know:

    - ABC said ``Library with only N cell classes cannot be used.`` -- quoted
      verbatim, since Yosys's own ``ERROR:`` line hides it, plus the option.
    - Yosys's error line is ``ERROR: ABC failed with status <hex>`` -- ABC
      crashed; the known cause is a library with no buffer or constant gate
      (verified live, ABC 1.01), so the hint names it and the option without
      claiming it is the only possible one.
    - Any other ABC failure with an ``ABC: Error:`` line of its own -- that
      line is quoted, so the reason is no longer left in the log.

    Output matching none of these gets ``""``.
    """
    classes = _ABC_CELL_CLASSES_RE.search(output)
    if classes:
        return (
            f" -- ABC refused the liberty: Library with only {classes.group(1)} "
            "cell classes cannot be used." + _ABC_GENLIB_HINT
        )
    if _ABC_CRASH_RE.search(error_line):
        return (
            " -- ABC crashed while mapping against this liberty, which is what "
            "its mapper does on a library with no buffer or constant gate "
            "rather than refusing it." + _ABC_GENLIB_HINT
        )
    if "ERROR: ABC " in error_line:
        abc_errors = _ABC_ERROR_RE.findall(output)
        if abc_errors:
            return f" -- ABC's own error: {abc_errors[-1]}"
    return ""


# Issue #12100: which module ABC was mapping, and what it said before failing.
# Yosys prints the banner per module and prefixes ABC's stdout with `ABC: `;
# ABC's stderr reaches the process stderr unprefixed.
_ABC_MODULE_RE = re.compile(r"Extracting gate netlist of module `\\?(.+?)' to ")
_ABC_FAILURE_RE = re.compile(r"ERROR: (?:Can't open )?ABC\b")
_ABC_CAUSE_RE = re.compile(r"(?:ABC: )?(?:Error: |\*\* cmd error: (?!aborting ))")
# Stderr lines that are no diagnostic: Yosys's own, and ABC's boilerplate.
_ABC_STDERR_NOISE_RE = re.compile(
    r"\s*$|ERROR: |Warning: |\*\* cmd error: aborting "
    r"|\(this is likely caused by |without having this file "
)
_ABC_ECHO_RE = re.compile(r"ABC: (?:\+ |abc \d+>)")
_ABC_CONTEXT_LINES = 3
_ABC_CAUSE_LINES = 6


def _abc_command_output(lines: list[str], end: int) -> list[str]:
    """The ABC output lines directly above ``lines[end]``, back to the echo of
    the command that printed them."""
    start = end
    while start > 0 and end - start < _ABC_CONTEXT_LINES:
        line = lines[start - 1]
        if not line.startswith("ABC: ") or _ABC_ECHO_RE.match(line):
            break
        start -= 1
    return lines[start:end]


def _abc_failing_module(transcript: str) -> tuple[str | None, str]:
    """The module of the last extraction banner and the output that follows it
    (the whole ``transcript`` when it has no banner). Yosys maps one module at
    a time, so that output is the failing one's."""
    banners = list(_ABC_MODULE_RE.finditer(transcript))
    if not banners:
        return None, transcript
    return banners[-1].group(1), transcript[banners[-1].end() :]


def abc_failure_context(transcript: str, stderr: str) -> str:
    """`` -- ABC failed ...`` naming the module and ABC's last cause lines
    (issue #12100), or ``""`` if neither can be read.

    ``transcript`` is the output holding Yosys's ``ERROR:`` line -- the tee'd
    ``<top>_abc.log`` of a constrained run, else stdout. Cause lines are ABC's
    stderr diagnostics (not all carry a prefix: ``upsize`` writes a bare
    ``The current network is not mapped.``), then the transcript's ``Error:`` /
    ``** cmd error:`` lines, each with the failing command's output above it
    (``map`` explains itself on stdout); with neither (a crash), the last
    command's output.
    """
    module, section = _abc_failing_module(transcript)
    lines = section.splitlines()

    causes = [
        line for line in stderr.splitlines() if not _ABC_STDERR_NOISE_RE.match(line)
    ]
    for index, line in enumerate(lines):
        if _ABC_CAUSE_RE.match(line):
            causes += [*_abc_command_output(lines, index), line]
    if not causes:
        end = len(lines)
        while end > 0 and not lines[end - 1].startswith("ABC: "):
            end -= 1
        causes = _abc_command_output(lines, end)
    cleaned = (line.removeprefix("ABC: ").strip() for line in causes)
    causes = list(dict.fromkeys(line for line in cleaned if line))

    if module is None and not causes:
        return ""
    where = f" while mapping module '{module}'" if module else ""
    said = f": {' | '.join(causes[-_ABC_CAUSE_LINES:])}" if causes else ""
    return f" -- ABC failed{where}{said}"


def discard_abc_log(abc_log_path: str | None) -> None:
    """Remove an ABC log before the run that ``tee``s it, so that
    :func:`synthesis_error_message` cannot report an earlier run's."""
    if abc_log_path is not None:
        with contextlib.suppress(FileNotFoundError):
            os.remove(abc_log_path)


def _read_abc_log(abc_log_path: str | None) -> str:
    """The tee'd ABC log of a failed run, or ``""`` if it never got one."""
    if abc_log_path is None:
        return ""
    try:
        with open(abc_log_path, encoding="utf-8", errors="replace") as handle:
            return handle.read()
    except OSError:
        return ""


def synthesis_error_message(
    completed: subprocess.CompletedProcess, abc_log_path: str | None = None
) -> str:
    """Build an actionable error message from a failed ``yosys -s`` run.

    Prefers the last ``ERROR:`` line Yosys itself printed (its own error
    lines go to stderr -- verified live, Yosys survey worked example), on
    either stream; falls back to a generic exit-code message with a short
    tail of captured output when no ``ERROR:`` line is found.

    When the error line is the ``Can't open script file `<path>' for
    reading: No such file or directory`` shape *and* ``<path>`` verifiably
    exists on the host filesystem, appends a hint that the ``yosys`` on
    ``$PATH`` is likely a WASI-sandboxed build (e.g. ``yowasp-yosys``) whose
    sandbox does not preopen that path -- see issue #1368; for a path under
    the host temp dir the hint instead names the sandbox's private ``/tmp``
    mount and leads with relocating the request (issue #2453). A script path
    that genuinely does not exist is a different failure and is left
    unchanged.

    In the no-``ERROR:`` tail branch, a run whose captured output carries
    the wasmtime trap signature (``wasmtime._trap.Trap`` /
    ``thrown Wasm exception`` -- a WASI yosys build, e.g. yowasp-yosys,
    exhausting the wasm32 guest's ~4 GiB memory ceiling) appends the
    shared ``wasm_trap_hint_if_applicable`` hint naming the ceiling and
    the ``request.yosys_binary``/``$KLT_YOSYS_BINARY`` native-build remedy
    (issue #5804). Output carrying neither an ``ERROR:`` line nor a trap
    signature keeps today's tail-of-output message verbatim.

    When the ``ERROR:`` line is ABC's -- its reader refused the Liberty
    (``Library with only N cell classes cannot be used.``), or its mapper
    crashed -- the shared :func:`abc_library_hint_if_applicable` hint quotes
    ABC's own reason and names ``request.synthesis.abc_genlib`` (issue
    #11667); any other ABC failure quotes ABC's own ``Error:`` line.

    ``abc_log_path`` is this run's tee'd ``<top>_abc.log``, if it has one.
    ``tee -q`` keeps an ``abc`` pass's ``ERROR:`` line off both streams, so
    the log is searched after them. An ABC failure also gets
    :func:`abc_failure_context`'s module and cause lines (issue #12100).
    """
    stdout, stderr = completed.stdout or "", completed.stderr or ""
    abc_log = _read_abc_log(abc_log_path)
    for stream in (stderr, stdout, abc_log):
        error_lines = [line.strip() for line in stream.splitlines() if "ERROR:" in line]
        if error_lines:
            message = f"yosys synthesis failed: {error_lines[-1]}"
            message += wasi_sandbox_hint_if_applicable(error_lines[-1])
            # Issue #2635: `Module `\<cell>' ... is not part of the design`
            # is what a hard macro with no `request.macros` entry looks
            # like, and the raw line says nothing about which request field
            # fixes it. Appended as a further `--` clause, the same
            # recognized-hint structure the WASI hint above already uses.
            macro_hint = macro_spec.undeclared_module_hint(error_lines[-1])
            if macro_hint is not None:
                message = f"{message} -- {macro_hint}"
            message += _sv_frontend_hint_if_applicable(error_lines[-1])
            # The log's earlier modules mapped: nothing in them is a cause.
            output = f"{stderr}\n{stdout}\n{_abc_failing_module(abc_log)[1]}"
            message += abc_library_hint_if_applicable(output, error_lines[-1])
            # An `ERROR:` in the tee'd log was raised inside the `abc` pass.
            # A log at all means that pass ran: its banners are the ones to read,
            # not stdout's from the earlier passes that succeeded.
            if stream is abc_log or _ABC_FAILURE_RE.search(error_lines[-1]):
                message += abc_failure_context(abc_log or stdout, stderr)
            return message

    tail_source = (stderr or stdout).strip().splitlines()
    snippet = " ".join(tail_source[-3:]) if tail_source else "no output captured"
    message = f"yosys exited with code {completed.returncode}: {snippet}"
    return message + wasm_trap_hint_if_applicable(f"{stderr}\n{stdout}")
