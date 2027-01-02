"""Python wiring for `native/wave`'s standalone `klt-wave` binary --
Epic #1585 ("`klt wave` -- waveform query surface for functional-
verification traces"), Phase 2c, issue #1601.

Pure library: :func:`run_wave_build`/:func:`run_wave_query` return plain
Python data (a ``dict`` of JSON-serialisable primitives) and never print,
mirroring ``techmap.py``/``synthesize.py``/``equiv.py``.

``native/wave/`` (issues #1599/#1600, `docs/design/waveform-query-contract-
spike.md` sections 4-5) implements both `klt wave` verbs -- `build`
(VCD/FST trace -> indexed FST store) and `query` (one or more query ops
against a built store) -- as a standalone Rust binary (`klt-wave
<build|query> <request.json>`), a plain `cargo build`/`cargo test` binary
crate with no `pyo3` in-process wiring (decision record section 13:
"native-Rust-first... Plain `cargo build`/`cargo test` binary crate").
This module is the production integration that makes both verbs reachable
as `klt wave build`/`klt wave query`: it invokes the real compiled binary
as a subprocess (never re-implements the FST/VCD engine in Python) via
:func:`_binary_path`, the ``techmap.py::_binary_path()`` degrade-cleanly
pattern (decision record section 14), widened by issue #11114 so that a
wheel install has the same surface a checkout has. The binary comes from
one of two places, in this order:

1. a checkout cargo build (``native/wave/target/{release,debug}/klt-wave``,
   wherever cargo's target directory is), only when this module was loaded
   from that checkout's ``src/klayout_tools`` tree;
2. the installed ``klt-wave-native`` wheel: the crate's own
   ``pyproject.toml`` sets maturin ``bindings = "bin"``, so that wheel
   carries no importable module and simply installs the same ``klt-wave``
   executable into the environment's scripts directory
   (:func:`klayout_tools._native.find_installed_binary`). It is published
   by ``.github/workflows/publish-native.yml`` for Linux x86_64 and macOS
   arm64 and is pulled in by the optional ``klayout-tools[wave]`` extra.

A host with neither gets a clear, actionable :class:`WaveError` naming both
remedies -- never an opaque stack trace or a hard install-time failure.
The base install declares nothing wave-related (the contract spike's
section 16 Curator checklist rule), so installing ``klayout-tools`` never
requires a Rust toolchain.

Both verbs' binary output is invoked with the Rust CLI's own
``--format json`` (regardless of what this module's own caller asked
for -- ``klt wave``'s CLI layer, ``cli/wave_cmd.py``, renders ``--format
text`` itself from the parsed dict, the same split `techmap_cmd.py` uses)
so this module always has a real JSON document to parse, never scraping
the binary's human-readable text summary.

The binary has a third mode with no `klt wave` verb: `klt-wave vcd` writes
an FST trace as VCD text (issue #12585). :func:`start_fst_to_vcd` starts it
for ``klt sta``, which reads an FST switching-activity file that way.

**`provenance.klt_version` override.** The Rust binary's own response sets
``provenance.klt_version`` to its own crate version (`CARGO_PKG_VERSION`,
e.g. ``"0.1.0"`` -- an internal, unpublished crate version, not meaningful
to an agent asking "which `klt` build produced this"). This module
overrides that field with the installed `klayout-tools` build identity
(:func:`klayout_tools._provenance.klt_version`) before returning either
response. This includes the commit/dirty suffix or ``+unknown`` when it is
not a confirmed release, matching every shared provenance block.
"""

from __future__ import annotations

import json
import os
import subprocess
from typing import IO, Any

from ._native import find_cargo_binary, find_installed_binary
from ._provenance import klt_version

#: The directory this module was loaded from.
_PACKAGE_DIR = os.path.dirname(os.path.abspath(__file__))

#: `native/wave/`'s crate directory, relative to this file -- two levels up
#: from `src/klayout_tools/wave.py` is `src/`, three levels up is the repo
#: root -- mirrors `techmap.py::_TECHMAP_CRATE_DIR`'s own computation. Only
#: meaningful when :func:`_loaded_from_checkout`; an installed package uses
#: the wheel lookup below (:data:`_NATIVE_DIST`).
_WAVE_CRATE_DIR = os.path.normpath(
    os.path.join(_PACKAGE_DIR, "..", "..", "native", "wave")
)

#: The PyPI distribution that ships a prebuilt `klt-wave` executable
#: (`native/wave/pyproject.toml`, maturin `bindings = "bin"`), pulled in by
#: the `klayout-tools[wave]` extra (issue #11114). The executable keeps the
#: crate's own `[[bin]]` name.
_NATIVE_DIST = "klt-wave-native"
_BIN_NAME = "klt-wave"

#: Exit code `klt-wave query` uses for "every op ran, at least one declared
#: predicate was not satisfied" (`docs/design/waveform-query-contract-
#: spike.md` section 5, "Exit codes") -- a normal, non-error outcome (this
#: module still returns the parsed response for it), distinct from a run
#: that failed to execute at all.
QUERY_EXIT_UNSATISFIED = 3

#: Exit code `klt-wave` uses for a usage error. A binary built before issue
#: #12585 answers the `vcd` mode with it.
_EXIT_USAGE = 2

#: The first `klt-wave-native` release with the `vcd` mode.
_FST_EXPORT_SINCE = "0.1.1"


class WaveError(Exception):
    """Raised when a `klt wave build`/`klt wave query` run cannot be
    completed at all: no usable `klt-wave` binary -- neither a checkout
    cargo build nor the installed `klt-wave-native` wheel's own (:func:`_binary_path`)
    -- a subprocess launch failure, a non-zero exit that is not `query`'s
    own "unsatisfied predicate" code 3 (`build`'s failure modes: unreadable/
    malformed trace, an unresolvable `trace.format`, a named `clock.signal`/
    `reset.signal`/`signals` entry absent from the trace, an empty
    `signals` array, an unwritable `store.path`; `query`'s failure modes: a
    malformed request, an unreadable/corrupt store, an op naming a signal
    absent from the store, cycle addressing against a store with no clock
    declared, a predicate on an op that does not define one, or an empty
    `ops` array -- see `docs/design/waveform-query-contract-spike.md`
    sections 4-5's own exit-code tables), or non-JSON output from the
    binary.

    The CLI turns this into a clean stderr message + exit code 1, matching
    every other request-taking `klt` verb's "no ran-but-found-problems
    outcome of its own" posture (`techmap_cmd.py`'s identical pattern).
    """


def _loaded_from_checkout() -> bool:
    """Whether this module is the ``src/klayout_tools`` copy of the checkout
    that holds the crate. A manifest nearby is not enough: a package
    installed into a directory inside a checkout (``pip install --target
    ./vendor``) sees that same crate."""
    source_dir = os.path.join(_WAVE_CRATE_DIR, "..", "..", "src", "klayout_tools")
    return os.path.normpath(source_dir) == _PACKAGE_DIR and os.path.isfile(
        os.path.join(_WAVE_CRATE_DIR, "Cargo.toml")
    )


def _binary_path(command: str = "klt wave") -> str:
    """Prefer a Cargo build when this module was loaded from a source
    checkout's ``src/`` tree. An installed package resolves the binary from
    its native wheel even if the caller set ``CARGO_TARGET_DIR`` for another
    project. ``command`` is the verb the error's ``uvx`` remedy re-runs.

    Raises :class:`WaveError` with a clear, actionable message naming both
    remedies if neither exists, or how to repair a wheel install whose own
    executable cannot be identified -- this module never silently shells out to
    `cargo build` from production code (a multi-second first-call latency
    spike a caller of `run_wave_build`/`run_wave_query` would not expect);
    building is a deliberate, explicit step.
    """
    if _loaded_from_checkout():
        found = find_cargo_binary(_WAVE_CRATE_DIR, _BIN_NAME)
        if found is not None:
            return found
    found = find_installed_binary(_NATIVE_DIST, _BIN_NAME, WaveError)
    if found is not None:
        return found
    raise WaveError(
        "the klt-wave binary is not built and the klt-wave-native wheel is "
        "not installed -- installed tool / uvx users: re-run with the extra "
        "(`pip install 'klayout-tools[wave]'`, or `uvx --from "
        f'"klayout-tools[wave]" {command} ...`); prebuilt wheels cover Linux '
        "x86_64 and macOS arm64 only, other platforms build from source. "
        "From a repo checkout, run `cargo build --release` inside "
        "native/wave/ (or `cargo build` for a debug build)"
    )


def start_fst_to_vcd(
    trace: IO[bytes], stderr: IO[bytes], command: str = "klt wave"
) -> subprocess.Popen[bytes]:
    """Start ``klt-wave vcd -`` (issue #12585): the FST file open as ``trace``
    as VCD text on the returned process's ``stdout`` pipe, for a caller that
    reads VCD (``klt sta``'s activity file). ``klt wave`` itself has no export
    verb. The process's own error goes to ``stderr`` as the JSON envelope
    :func:`fst_to_vcd_failure` reads.

    The process gets the open file, not its path, so it reads the very file
    the caller has. It moves ``trace``'s file position.

    Raises :class:`WaveError` when there is no binary (naming both remedies,
    for a ``command`` run) or it cannot be launched.
    """
    binary = _binary_path(command)
    argv = [binary, "vcd", "-", "--format", "json"]
    try:
        return subprocess.Popen(
            argv, stdin=trace, stdout=subprocess.PIPE, stderr=stderr
        )
    except OSError as exc:
        raise WaveError(f"could not launch klt-wave: {exc}") from exc


def fst_to_vcd_failure(returncode: int, stderr: str) -> str:
    """Why a :func:`start_fst_to_vcd` process that exited with a non-zero
    ``returncode`` failed, given what it wrote to ``stderr``."""
    if returncode == _EXIT_USAGE:
        return (
            "the klt-wave binary found is too old to convert an FST file (it "
            f"needs klt-wave-native {_FST_EXPORT_SINCE} or later): upgrade it "
            "(`pip install --upgrade 'klayout-tools[wave]'`) or, from a repo "
            "checkout, rebuild it with `cargo build --release` inside "
            "native/wave/"
        )
    if returncode < 0:
        return f"klt-wave was stopped by signal {-returncode} while reading the file"
    return _error_detail(subprocess.CompletedProcess([], returncode, "", stderr))


def _invoke(
    binary: str, mode: str, request_path: str
) -> subprocess.CompletedProcess[str]:
    """Run `klt-wave <mode> <request_path> --format json`, raising
    :class:`WaveError` if the process cannot even be launched (mirrors
    `techmap.py`'s identical `OSError` handling around `subprocess.run`)."""
    try:
        return subprocess.run(
            [binary, mode, os.path.abspath(request_path), "--format", "json"],
            capture_output=True,
            text=True,
        )
    except OSError as exc:
        raise WaveError(f"could not launch klt-wave: {exc}") from exc


def _error_detail(completed: subprocess.CompletedProcess[str]) -> str:
    """The best available human-readable detail for a failed `klt-wave`
    run: the `message` field of its own `{"schema_version", "error":
    {"command", "message"}}` JSON error envelope on stderr
    (`docs/design/waveform-query-contract-spike.md` section 2) when
    present and parseable, otherwise the raw stderr/stdout text."""
    stderr = (completed.stderr or "").strip()
    try:
        payload = json.loads(stderr)
        message = payload["error"]["message"]
        if isinstance(message, str) and message:
            return message
    except (json.JSONDecodeError, KeyError, TypeError):
        pass
    return stderr or (completed.stdout or "").strip() or "no output captured"


def _parse_response(
    completed: subprocess.CompletedProcess[str], command: str
) -> dict[str, Any]:
    """Decode `completed.stdout` as the command's own JSON response,
    raising :class:`WaveError` (mirroring `techmap.py`'s identical
    `json.JSONDecodeError` handling) if it is not valid JSON -- should not
    happen for a `klt-wave` run that reached exit 0/3 and was invoked with
    `--format json`, but this module never trusts a subprocess's stdout
    blindly."""
    try:
        response = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise WaveError(
            f"klt-wave {command} produced output that is not valid JSON: {exc}"
        ) from exc
    _override_klt_version(response)
    return response


def _override_klt_version(response: dict[str, Any]) -> None:
    """Replace `response["provenance"]["klt_version"]` (the `klt-wave`
    binary's own `CARGO_PKG_VERSION`) with the installed `klayout-tools`
    build identity -- see this module's own
    docstring, "`provenance.klt_version` override"."""
    provenance = response.get("provenance")
    if not isinstance(provenance, dict):
        return
    package_version = klt_version()
    if package_version:
        provenance["klt_version"] = package_version


def run_wave_build(request_path: str) -> dict[str, Any]:
    """Run `klt wave build` against the `klt.wave_build.request/1` document
    at ``request_path`` (`docs/design/waveform-query-contract-spike.md`
    section 4: `trace`, optional `clock`/`reset`, optional `signals`
    allow-list, `store`).

    Invokes the real, compiled `klt-wave` binary (:func:`_binary_path`) as
    a subprocess -- never re-implements the VCD/FST ingest in Python.
    Returns the binary's own `klt.wave_build.response/1` JSON verbatim
    (`trace`, `store`, `clock`, `reset`, `timescale`, `time_range`,
    `signal_count`, `value_change_count`, `provenance`), with
    `provenance.klt_version` overridden (see this module's own docstring).

    Raises :class:`WaveError` for any run that did not build a store at
    all (exit 1 or 2 -- `build` has no pass/fail concept of its own beyond
    "did a queryable store come out", contract section 4's own "No exit
    code 3" note) or produced unparseable output.
    """
    binary = _binary_path()
    completed = _invoke(binary, "build", request_path)
    if completed.returncode != 0:
        raise WaveError(
            f"klt-wave build exited with code {completed.returncode}: "
            f"{_error_detail(completed)}"
        )
    return _parse_response(completed, "build")


def run_wave_query(request_path: str) -> dict[str, Any]:
    """Run `klt wave query` against the `klt.wave_query.request/1` document
    at ``request_path`` (`docs/design/waveform-query-contract-spike.md`
    section 5: `store`, one or more `ops`).

    Invokes the real, compiled `klt-wave` binary (:func:`_binary_path`) as
    a subprocess -- never re-implements the query engine in Python.
    Returns the binary's own `klt.wave_query.response/1` JSON verbatim
    (`store`, `status`, `results`, `provenance`), with
    `provenance.klt_version` overridden (see this module's own docstring),
    for **both** a fully-satisfied run (exit 0, `status: "ok"`) and one
    where every op ran but at least one declared `predicate` was not
    satisfied (exit :data:`QUERY_EXIT_UNSATISFIED`, `status:
    "unsatisfied"`) -- the latter is a normal, informative outcome (the
    same way `klt drc` finding violations is a successful run), not an
    error; callers that want a hard pass/fail gate should check
    `response["status"]` themselves, mirroring `klt drc_cmd.py`'s own
    `EXIT_VIOLATIONS` split.

    Raises :class:`WaveError` for any run that failed to execute at all
    (exit 1 or 2 -- a malformed request, an unreadable/corrupt store, an
    op naming a signal absent from the store, cycle addressing against a
    store built with no clock declared, a predicate on an op that does not
    define one, or an empty `ops` array; see contract section 5's own
    partial-failure design -- one bad op fails the whole batch, never a
    silent per-op skip) or produced unparseable output.
    """
    binary = _binary_path()
    completed = _invoke(binary, "query", request_path)
    if completed.returncode not in (0, QUERY_EXIT_UNSATISFIED):
        raise WaveError(
            f"klt-wave query exited with code {completed.returncode}: "
            f"{_error_detail(completed)}"
        )
    return _parse_response(completed, "query")
