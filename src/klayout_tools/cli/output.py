"""Shared JSON/text output helper for ``klt`` subcommands.

Every ``*_cmd.py`` module emits through :func:`emit_success` /
:func:`emit_error` instead of hand-rolling ``json.dump``/``print`` — this is
the one place that knows the documented envelope shape (see
``docs/json-contract.md``).

Design notes (additive envelope, not a wrapping one):

- Success payloads stay **flat** at the top level (no ``{"result": {...}}``
  nesting) so existing, already-documented command shapes (e.g. ``klt
  layers``) are unaffected. Commands add their own ``schema_version`` field to
  the payload dict *before* calling :func:`emit_success` — this module does
  not inject it, since the version is owned by the library function that
  builds the payload (see ``layers.py``'s docstring on MCP reuse).
- ``--format json`` output on success goes to **stdout only**; on error, the
  JSON error object goes to **stderr**, and stdout is left empty. This means
  a caller never has to inspect stdout content to distinguish success from
  failure under ``--format json`` — check the exit code. That error stderr
  carries the envelope *alone*: under ``--format json`` klt's human-readable
  warnings are deferred for the invocation and dropped ahead of an
  application error, so parsing the whole stream yields exactly one JSON
  document, while report-producing runs still deliver them to stderr
  (issue #6935, :mod:`klayout_tools._warn`).
- ``--format text`` is a courtesy rendering, not the contract: success calls
  a command-supplied ``text_renderer`` callback, and errors print a plain
  ``klt <command>: <message>`` line to stderr, matching pre-existing
  behaviour.
- Exit code ``1`` is returned by :func:`emit_error` for application-level
  errors. Argparse-level usage errors (exit code ``2``) are raised by
  argparse itself before a command's ``run()`` executes, so they are out of
  scope for this helper by construction. A usage error a command detects
  *itself*, inside ``run()``, is **not** out of scope -- it still owes the
  caller the documented envelope, so :func:`emit_error` takes an optional
  ``exit_code`` for that case (issue #2029). The envelope shape and the exit
  code are independent: this module owns the former, the caller the latter.
"""

from __future__ import annotations

import codecs
import contextlib
import gzip
import io
import json
import os
import stat
import sys
from collections.abc import Callable, Iterator, Sequence
from typing import Any, BinaryIO
from uuid import uuid4

from .. import _warn

#: Application-level error exit code (as opposed to argparse's usage-error 2).
ERROR_EXIT_CODE = 1

#: Usage-error exit code -- matches argparse's own (see docs/json-contract.md).
#: Pass it to :func:`emit_error` as ``exit_code`` when a command detects a
#: usage error itself, inside ``run()``, after argparse has accepted the argv.
EXIT_USAGE_ERROR = 2


@contextlib.contextmanager
def _printable_stdout() -> Iterator[None]:
    """Let a text render survive characters stdout cannot encode (issue #5573).

    A strict legacy stdout (``PYTHONIOENCODING=cp1252``, a Windows console)
    raises ``UnicodeEncodeError`` on a claimant's free text such as the
    ``--attest`` ``description`` -- after the envelope was written, turning a
    passing result into a traceback and exit 1 with a partial report. For the
    render, an unencodable character prints as a ``\\uXXXX`` escape instead
    (the JSON, ASCII-escaped, keeps the original string). A handler the caller
    or runtime already chose (``replace``, ``surrogateescape``) is left alone,
    and the stream's own handler is restored afterwards.

    That policy has a gap a *value* renderer must close itself (issue #9706):
    ``surrogateescape`` -- the runtime's handler under a C locale with UTF-8
    mode off -- encodes only lone-surrogate bytes, so it still raises on an
    ``é`` that an ASCII stream cannot hold, and this context manager
    deliberately does not touch it. A renderer that prints arbitrary payload
    values (``repr()`` keeps printable non-ASCII) therefore passes them through
    :func:`_encodable_on_stdout`, which escapes only what the stream's own
    handler cannot encode. The division of responsibility: this manager owns the
    strict-stream fallback and never overrides a caller-selected handler; the
    per-value helper owns the unencodable characters in the values it prints,
    and likewise leaves the handler -- and everything it can encode -- alone."""
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if reconfigure is None or getattr(sys.stdout, "errors", None) != "strict":
        yield
        return
    reconfigure(errors="backslashreplace")
    try:
        yield
    finally:
        reconfigure(errors="strict")


def _encodable_on_stdout(text: str) -> str:
    """``text``, with only the characters stdout's own handler cannot encode
    escaped as ``\\xNN`` / ``\\uXXXX`` (issue #9706).

    Text the stream can write as it is -- the whole string on a UTF-8 stdout,
    ``?`` for a ``replace`` handler, a lone surrogate under ``surrogateescape``
    -- is returned unchanged: the caller's handler is neither replaced nor
    second-guessed, and readable Unicode stays readable. A stream with no known
    encoding (``StringIO``) is left alone too. The escape is the codec's own
    ``backslashreplace``, the format :func:`_printable_stdout` gives a strict
    stream, so both fallbacks read the same."""
    stream = sys.stdout
    encoding = getattr(stream, "encoding", None)
    errors = getattr(stream, "errors", None)
    if not encoding or not errors:
        return text
    try:
        text.encode(encoding, errors)
    except UnicodeEncodeError:
        pass
    else:
        return text
    escape = codecs.lookup_error("backslashreplace")
    parts: list[str] = []
    for char in text:
        try:
            char.encode(encoding, errors)
        except UnicodeEncodeError as exc:
            parts.append(
                escape(UnicodeEncodeError(encoding, char, 0, 1, exc.reason))[0]
            )
        else:
            parts.append(char)
    return "".join(parts)


def emit_success(
    payload: dict,
    format: str,
    text_renderer: Callable[[dict], None],
) -> None:
    """Emit a successful command result in the requested ``format``.

    ``format == "json"`` writes ``payload`` as indented JSON to stdout (plus a
    trailing newline). ``format == "text"`` delegates to ``text_renderer``,
    which is responsible for printing whatever human-readable rendering the
    command defines; ``text_renderer`` is not part of the JSON contract. A
    character stdout cannot encode prints as a ``\\uXXXX`` escape rather than
    aborting the render (:func:`_printable_stdout`).
    """
    # Issue #6935: this invocation produced a report, so any warning deferred
    # for it is delivered now -- to stderr, ahead of the payload, leaving
    # both streams exactly as documented (advisory visible, no envelope).
    _warn.flush()
    if format == "json":
        json.dump(payload, sys.stdout, indent=2)
        print()
    else:
        with _printable_stdout():
            text_renderer(payload)


@contextlib.contextmanager
def _report_destination(path: str) -> Iterator[BinaryIO]:
    """Stage regular files next to their target. Keep symlinks and streams usable.

    A failed write re-raises :class:`OSError` carrying the errno text but not
    the ``.klt-<uuid>.tmp`` staging name, which never existed for the caller:
    every verb's error message already names the destination (issue #7658).
    """
    try:
        yield from _stage_report(path)
    except OSError as exc:
        if exc.filename is None:
            raise
        raise OSError(exc.errno, exc.strerror) from exc


def _stage_report(path: str) -> Iterator[BinaryIO]:
    target = os.path.realpath(path) if os.path.islink(path) else path
    try:
        mode = os.stat(target).st_mode
    except FileNotFoundError:
        mode = None
    if mode is not None and not stat.S_ISREG(mode):
        with open(target, "wb") as handle:
            yield handle
        return

    if mode is not None:
        # Directory write access alone must not grant write access to this file.
        os.close(os.open(target, os.O_WRONLY | getattr(os, "O_NONBLOCK", 0)))
    temporary = os.path.join(os.path.dirname(target), f".klt-{uuid4().hex}.tmp")
    # New files inherit the caller's umask. Preserve access to an existing report.
    permissions = 0o666 if mode is None else mode & 0o777
    fd = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, permissions)
    try:
        with os.fdopen(fd, "wb") as handle:
            yield handle
        if mode is not None:
            os.chmod(temporary, permissions)
        os.replace(temporary, target)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)


def write_json_file(payload: dict, path: str) -> None:
    """Write ``payload`` to ``path`` byte-identical to what
    :func:`emit_success` puts on stdout under ``--format json``.

    A ``.gz`` ``path`` is gzip-compressed with ``mtime=0`` and no embedded
    filename, so identical payloads give byte-identical files. Streams via
    ``json.dump`` rather than building a second in-memory copy. Raises
    :class:`OSError` if ``path`` cannot be written.
    """
    with _report_destination(path) as raw:
        stream = (
            gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0)
            if path.endswith(".gz")
            else raw
        )
        with io.TextIOWrapper(stream, encoding="utf-8", newline="") as text:
            json.dump(payload, text, indent=2)
            text.write("\n")


def render_table(
    headers: tuple[str, ...],
    rows: Sequence[tuple[str, ...]],
    left_aligned: set[int],
) -> None:
    """Print an aligned, ``--`` text-table rendering of ``rows`` under ``headers``.

    Column widths are computed from the header and every row's cell in that
    column (so the table is always at least as wide as its header). Columns
    whose index is in ``left_aligned`` are left-justified (e.g. names, free
    text); every other column is right-justified (numeric-ish data). Prints
    nothing if ``rows`` is empty -- callers decide whether an empty table is
    worth a header-only print.

    ``rows`` is a :class:`~collections.abc.Sequence` rather than ``list``
    because the renderer only reads it, and ``list`` is invariant: a
    ``list[tuple[str, str]]`` is not a ``list[tuple[str, ...]]`` (issue #8543).

    This is a courtesy rendering for ``--format text``, not part of the JSON
    contract -- see this module's docstring.
    """
    if not rows:
        return

    widths = [
        max(len(headers[col]), max(len(row[col]) for row in rows))
        for col in range(len(headers))
    ]

    def fmt(row: tuple[str, ...]) -> str:
        return "  ".join(
            row[col].ljust(widths[col])
            if col in left_aligned
            else row[col].rjust(widths[col])
            for col in range(len(headers))
        )

    print()
    print(fmt(headers))
    print("  ".join("-" * widths[col] for col in range(len(headers))))
    for row in rows:
        print(fmt(row))


def _drift_check_label(entry: dict) -> str:
    """``"  [role identity...]"`` naming the attestation check a ``drift[]``
    entry is about, or ``""`` when the entry carries no ``check`` (issue
    #5460).

    ``klt signoff --attest ... --check`` annotates every ``drift[]`` entry
    that points at one ``attestation.checks[<i>]`` entry with an additive
    ``check`` object holding that check's identity -- its ``role``, then the
    check's own kind (its ``check`` value, e.g. ``present``/``command``),
    then whichever of ``path``/``target``/``name``/``testbench``/``row``/
    ``corner``/``metric`` the check kind carries (see
    ``signoff_attest_drift.check_identity``, which owns both the key set and
    the order). Rendering it is a plain join of those values in that order,
    so the label reads ``[evidence present evidence/sim_tt.json]``; this
    module -- a leaf that every ``klt`` verb and two library modules
    import -- stays free of a dependency on the signoff stack, and the
    producer stays the single place that decides what identifies a check.

    Every other ``drift[]`` entry has no ``check`` key -- a whole-list
    ``attestation.checks`` entry, a ``status`` entry, and all of
    ``drc``/``extract``/``lvs``/``signoff --check``'s drift -- and renders
    byte-identically to what it did before this existed.
    """
    check = entry.get("check")
    if not isinstance(check, dict) or not check:
        return ""
    return "  [" + " ".join(str(value) for value in check.values()) + "]"


def _print_shape_mismatch(mismatch: dict | None) -> None:
    """Print the item-1 binding keys and the same guidance as the JSON report."""
    if not isinstance(mismatch, dict):
        return
    committed_keys = ", ".join(mismatch.get("keys_committed") or [])
    fresh_keys = ", ".join(mismatch.get("keys_fresh") or [])
    print(
        f"shape_mismatch: {mismatch.get('field', 'provenance.input')} binds "
        f"{committed_keys} committed vs {fresh_keys} fresh across releases. "
        f"{mismatch['note']}"
    )


def render_rerun_drift(result: dict) -> None:
    """Print the ``--format text`` rendering of a ``--rerun`` drift report.

    Shared across ``klt drc``, ``klt extract``, and ``klt lvs`` --check
    --rerun (issue #1785): all three commands report the same ``--rerun``
    envelope shape -- ``result["report"]``, ``result["status"]``, and
    ``result["drift"]`` as a list of ``{"field", "committed", "fresh"}``
    entries -- so this renderer is not verb-specific formatting that happens
    to coincide, but one shared drift-report shape across the three verbs.

    ``klt signoff --check`` additionally carries ``doc_drift``/
    ``doc_drift_fields`` (issue #2526) -- fields that moved but do not bear
    on the verdict, so ``status`` can stay ``"match"`` while the caller is
    still told the checklist's wording moved. It also carries ``build_skew``
    (issues #5868, #5852): one line when the excluded ``build`` block
    differs -- or when its identity cannot be verified at all -- rendered
    only when present, so every other verb's output is byte-identical to
    what it was, and rendered as field *names* only: the values are whole
    paragraphs of checklist prose, which is precisely what a consumer asked
    not to have dumped into its gate output.

    ``klt signoff --attest ... --check`` additionally annotates a ``drift[]``
    entry that points at one ``attestation.checks[<i>]`` entry with an
    additive ``check`` identity object (issue #5460), rendered as a bracketed
    label after the pointer so the drifted file is named without a second
    lookup -- the same "print it only when present" pattern as ``doc_drift``
    above. See :func:`_drift_check_label`.

    Every verb's payload may additionally carry a ``not_compared`` list
    (issue #5866): provenance fields present in the committed report and
    absent from the fresh one -- not comparable, so excluded from the
    verdict. Rendered as field *names* only (the committed value is
    provenance chatter a gate does not need), so a non-zero exit always
    means "something that could be compared did not match". Absent key ->
    byte-identical output, as with ``doc_drift``.

    The ``committed``/``fresh`` values print as ``repr()``, which keeps
    printable non-ASCII; each is fitted to the stream by
    :func:`_encodable_on_stdout` so a stdout whose handler cannot encode it
    (ASCII + ``surrogateescape``) still gets the whole report (issue #9706).
    The JSON report keeps the original strings.
    """
    print(f"report: {result['report']}")
    print(f"status: {result['status']}")
    if "doc_drift" in result:
        print(f"doc_drift: {str(result['doc_drift']).lower()}")
    _print_shape_mismatch(result.get("shape_mismatch"))
    drift = result["drift"]
    if drift:
        print()
        print("drift:")
        for entry in drift:
            print(f"  {entry['field']}{_drift_check_label(entry)}:")
            # ``repr()`` keeps printable non-ASCII (also nested in a list or
            # mapping), so each value is fitted to stdout (issue #9706).
            print(f"      committed: {_encodable_on_stdout(repr(entry['committed']))}")
            print(f"      fresh:     {_encodable_on_stdout(repr(entry['fresh']))}")
    not_compared = result.get("not_compared") or []
    if not_compared:
        print()
        print("not compared (provenance fields absent from the fresh report):")
        for entry in not_compared:
            print(f"  {entry['field']}")
    _print_build_skew(result.get("build_skew"))
    doc_drift_fields = result.get("doc_drift_fields") or []
    if doc_drift_fields:
        print()
        print("doc drift (checklist wording -- excluded from the verdict):")
        for entry in doc_drift_fields:
            print(f"  {entry['field']}")


def _print_build_skew(skew: dict | None) -> None:
    """The one ``build_skew:`` line of a signoff ``--check`` text render
    (issues #5868, #5852), only when the excluded ``build`` block actually
    differs -- or its identity cannot be verified at all."""
    if not isinstance(skew, dict) or skew.get("state") not in (
        "build_only",
        "ruleset",
        "unverifiable",
    ):
        return
    names = ", ".join(entry["field"] for entry in skew.get("fields") or [])
    if skew["state"] == "ruleset":
        what = "graded under a different ruleset (build.grading_ruleset_id moved)"
    elif skew["state"] == "build_only":
        what = "rendered by a different klt build (grading ruleset unchanged)"
    else:
        what = "build identity unverifiable (a +unknown install records no git facts)"
    if names:
        print(f"build_skew: {what} -- excluded from the verdict: {names}")
    else:
        print(f"build_skew: {what} -- excluded from the verdict")


def _hash_check_label(check: dict) -> str:
    if check.get("status") in ("unverifiable", "not_recorded"):
        return check["status"].replace("_", " ").upper()
    return "OK" if check["match"] else "DRIFTED"


def _print_check_file(check: dict) -> None:
    """Issues #8424/#9551: name the recorded file a failing check covers (``klt
    lvs``'s per-include ``layout_netlist_closure`` / ``reference_netlist_closure``
    entries); silent without ``file``."""
    if check.get("file"):
        print(f"      file:     {check['file']}")


def render_check_text(result: dict) -> None:
    """Print the ``--format text`` rendering of a cheap-mode ``--check`` result.

    Shared across the ``klt`` verbs that verify a stored report (issue #4139);
    the ``input_not_found`` and ``advisories`` branches only fire when those
    keys are present, so verbs without them print the plain hash-check list.
    """
    print(f"report: {result['report']}")
    print(f"status: {result['status']}")
    for check in result["checks"]:
        mark = _hash_check_label(check)
        print(f"  [{mark}] {check['field']}")
        if not check["match"]:
            _print_check_file(check)
            print(f"      expected: {check['expected']}")
            # Issue #2595: an echoed `layout`/`reference` that resolves to no
            # existing file re-hashes to `null`, which on its own reads as
            # "the recorded hash moved". Say what actually happened, and --
            # for the common cause, a committed request/report pair whose
            # relative paths were written against the report's own directory
            # -- where the input really is.
            missing = check.get("input_not_found")
            deck_missing = check.get("deck_not_found")
            if deck_missing is not None:
                # A --deck-file miss has no packaged name to name; the
                # entry's hint says the override was the thing looked for.
                detail = f"deck not found: {deck_missing['resolved']}"
                if deck_missing["name"] is not None:
                    detail += (
                        f"; packaged name {deck_missing['name']!r} not in "
                        f"{deck_missing['packaged_dir']}"
                    )
                print(f"      actual:   None ({detail})")
                print(f"      note:     {deck_missing['hint']}")
            elif missing is None:
                print(f"      actual:   {check['actual']}")
            else:
                print(f"      actual:   None (input not found: {missing['resolved']})")
                if missing["found_relative_to_report"] is not None:
                    print(
                        "      note:     it exists relative to the report's own "
                        f"directory ({missing['found_relative_to_report']}); "
                        "--check resolves relative paths against the current "
                        "working directory -- re-run from there"
                    )
                # Issue #5845: a repo-scoped echo names the repo root --check
                # anchored its recorded path on (absent for a cwd-anchored or
                # absolute echo, so every other output is unchanged).
                if missing.get("resolved_repo_root") is not None:
                    print(f"      repo root: {missing['resolved_repo_root']}")
    for skipped in result.get("skipped", ()):
        print(f"  [SKIPPED] {skipped['field']}: {skipped['reason']}")
    # Issue #1373: engine-version drift is a non-fatal advisory, never folded
    # into the `[OK]`/`[DRIFTED]` hash-integrity list above -- it does not
    # affect `status`/exit code, so a scripted gate parsing that list alone
    # never sees it.
    for advisory in result.get("advisories", ()):
        print(
            f"  [DRIFT] {advisory['field']}: {advisory['report']} (report) "
            f"vs {advisory['current']} (current)"
        )


def emit_error(
    command: str,
    message: str,
    format: str,
    exit_code: int = ERROR_EXIT_CODE,
    code: str | None = None,
    details: dict[str, Any] | None = None,
) -> int:
    """Emit an error envelope and return the exit code to use.

    ``format == "json"`` writes the documented error envelope to stderr:
    ``{"schema_version": 1, "error": {"command": ..., "message": ...}}``.
    ``format == "text"`` writes the pre-existing plain-text stderr line,
    ``klt <command>: <message>``.

    Returns ``exit_code``, which defaults to :data:`ERROR_EXIT_CODE` (``1``)
    for an application-level error, so a command's ``run()`` can simply
    ``return emit_error(...)``. A command that detects a **usage** error
    itself -- after argparse has accepted the argv, so argparse will not
    report it -- passes :data:`EXIT_USAGE_ERROR` (``2``) explicitly rather
    than hand-rolling a plain-text ``print`` that would bypass the envelope
    under ``--format json`` (issue #2029).

    ``code`` is an optional machine-readable classification (issue #2721),
    emitted as ``error.code`` **only when set** -- the envelope of every
    error without one is byte-for-byte unchanged. It does not appear in the
    ``--format text`` line, which stays the plain message.

    ``details`` is an optional mapping of extra structured fields merged into
    ``error`` (after the standard keys, which it cannot override); like
    ``code`` it appears only in the JSON envelope and only when set.
    """
    if format == "json":
        # Issue #6935: stderr belongs to this one document -- warnings
        # deferred for the invocation are dropped, never prefixed to it.
        _warn.discard()
        error: dict[str, Any] = {"command": command, "message": message}
        if code is not None:
            error["code"] = code
        for key, value in (details or {}).items():
            error.setdefault(key, value)
        error_payload = {"schema_version": 1, "error": error}
        json.dump(error_payload, sys.stderr, indent=2)
        print(file=sys.stderr)
    else:
        # Text is not the contract, but the advisory stays visible ahead of
        # the plain-text error line (issue #6935).
        _warn.flush()
        print(f"klt {command}: {message}", file=sys.stderr)
    return exit_code


def fail_on_unmodelled_exit(report: dict[str, Any], args: Any) -> int | None:
    """``klt extract --fail-on-unmodelled`` (issue #5388).

    Returns the error exit code when the flag is set and the report's
    structured ``unmodelled_poly[]`` (the single source of truth for both
    ``unmarked`` and ``marked_unrecognised`` shapes) is non-empty; ``None``
    otherwise, so the caller proceeds with the normal success path.
    """
    unmodelled = report.get("unmodelled_poly") or []
    if not (getattr(args, "fail_on_unmodelled", False) and unmodelled):
        return None
    return emit_error(
        "extract",
        f"{len(unmodelled)} unmodelled poly shape(s) extracted as no "
        "device; see unmodelled_poly[] (--fail-on-unmodelled)",
        args.format,
        details={"unmodelled_poly_count": len(unmodelled)},
    )
