"""Text rendering of one ``klt signoff --attest`` check (split out of the CLI
module for the file-size ratchet; issue #4848)."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

from .signoff_attest_command import failed_output_tail
from .signoff_attest_warnings import MEANING
from .signoff_git_source import member_label


def check_label(check: Mapping[str, Any]) -> str:
    """The short name a text line gives a command check."""
    return (
        check.get("target")
        or check.get("name")
        or check.get("testbench")
        or check["role"]
    )


def _what_present(c: dict) -> str:
    if c.get("role") == "testbench_dependency":
        return f"dependency {c['path']} of {c['testbench']} present"
    what = f"{c['role']} {member_label(c['path'])} present"
    benches = c.get("testbenches")
    if benches:
        what += f" (bench: {', '.join(benches)})"
    return what


def _what_stream_readable(c: dict) -> str:
    return f"layout stream readable ({c['content_hash']})"


def _what_top_cell(c: dict) -> str:
    return f"non-empty top cell(s): {', '.join(c['top_cells']) or 'none'}"


def _what_dbu(c: dict) -> str:
    return f"dbu on grid ({c['dbu']})"


def documented_suffix(check: Mapping[str, Any]) -> str:
    """The validation-only marker for a command check that carries a
    ``documented_argv`` (issue #5463): the command that ran only validated the
    bench, and this is the invocation that reproduces it. Empty otherwise."""
    argv = check.get("documented_argv")
    if not argv:
        return ""
    return f" (validates only; documented: {' '.join(argv)})"


_SKEW_REMEDY = (
    "version skew -- written by an older klt than this one recognises; "
    "re-run the cited check under the current klt"
)


def _what_envelope(c: dict) -> str:
    what = f"{c['role']} {c['path']} envelope"
    if c["passed"]:
        return f"{what} ({c['kind']})"
    if c.get("reason") == "envelope_version_skew":  # issue #5986
        return f"{what}: {_SKEW_REMEDY}"
    return f"{what}: not a recognised envelope"


def _what_command(c: dict) -> str:
    label = check_label(c)
    status = c.get("error") or f"exit {c['exit_status']}"
    argv = " ".join(c["argv"])
    duration = c.get("duration_s")
    ran = f" in {duration:.1f}s" if duration is not None else ""
    ledger = _ledger_suffix(c)
    return f"{c['role']} {label}: {argv} ({status}){ran}{ledger}{documented_suffix(c)}"


def _ledger_suffix(c: Mapping[str, Any]) -> str:
    """How the ledger bears on a command check's line, else empty."""
    carried, again = c.get("carried"), c.get("launched_again")
    # Issue #11132: resumed from an earlier run. A `local_only` check copies the
    # committed envelope's own value here, so its shape is not assumed.
    if isinstance(carried, Mapping):
        return f" [carried, recorded {carried.get('recorded_at')}]"
    if again:  # live-only (issue #11132)
        return f" [launched again, earlier pass not carried: {again['reason']}]"
    # Live-only (issue #8481): the check was served from the ledger, not run.
    return " [reused earlier in this job]" if c.get("reused") else ""


def _what_unbenched(c: dict) -> str:
    return f"row {c['row']} has no testbench (issue #{c['issue']})"


def _what_uncited(c: dict) -> str:
    return f"row {c['row']} has no citation yet (issue #{c['issue']})"


def _what_dependency_binding(c: dict) -> str:
    noun = "dependency" if c["declared"] == 1 else "dependencies"
    return f"testbench {c['testbench']}: {c['declared']} {noun} declared"


def _what_citation(c: dict) -> str:
    cited = ", ".join(c["envelopes"]) or "no envelope cited"
    return f"spec row {c['row']}: {cited}"


def _what_recorded_hash(c: dict) -> str:
    what = f"{c['role']} {c['target']} recorded hash"
    if not c["passed"]:
        paths = ", ".join(member_label(m["path"]) for m in c.get("mismatches", []))
        what += f" mismatch: {paths}"
    return what


def _what_metric(c: dict) -> str:
    value = c.get("value")
    what = (
        f"{c['role']} {c['corner']} {c['metric']}: "
        f"{'missing' if value is None else value}"
    )
    other = c.get("element_corner")
    if other is not None:  # issue #12507: a positional field read another corner
        what += (
            f" (field {c['field']} selects the list element labelled {other}, "
            f"not {c['corner']})"
        )
    return what


def _what_unmeasured_metric(c: dict) -> str:
    return f"{c['role']} {c['corner']} {c['metric']}: unmeasured ({c['reason']})"


def _one_ascii_line(text: str) -> str:
    """``text`` as one ASCII-only physical line (issue #9694 review).

    The ``pins`` key of an ``unrecognized`` check is the inventory author's
    own string: a non-ASCII one cannot be encoded by an ASCII stdout whose
    handler is ``surrogateescape`` (the C locale; ``_printable_stdout``
    leaves a runtime-chosen handler alone), and a newline in it would split
    one check over two lines. Python's ``unicode_escape`` shows both as
    ``\\xNN`` / ``\\uNNNN`` / ``\\n`` and doubles a literal backslash so the
    shown text maps back to one key. Plain keys print unchanged; the JSON
    keeps the original string."""
    return text.encode("unicode_escape").decode("ascii")


def _what_pin(c: dict) -> str:
    if c["role"] == "unrecognized":
        return f"pin {_one_ascii_line(c['key'])}: not interpreted by klt"
    if c["role"] == "tool_version":
        what = f"pin {c['tool']} {c['value']}"
        if c.get("unverifiable"):
            return f"{what} (running version unverifiable)"
        if not c["passed"]:
            return f"{what} (running {c['running']})"
        return what
    shown = c["value"] if c["passed"] else c.get("reason", "missing")
    return f"pin {c['role']}: {shown}"


_WHAT_RENDERERS = {
    "present": _what_present,
    "stream_readable": _what_stream_readable,
    "top_cell_non_empty": _what_top_cell,
    "dbu_on_grid": _what_dbu,
    "command": _what_command,
    "unbenched_row": _what_unbenched,
    "uncited_row": _what_uncited,
    "dependency_binding": _what_dependency_binding,
    "citation": _what_citation,
    "envelope": _what_envelope,
    "recorded_hash": _what_recorded_hash,
    "metric": _what_metric,
    "unmeasured_metric": _what_unmeasured_metric,
    "pin": _what_pin,
}


def note_lines(result: Mapping[str, Any]) -> list[str]:
    """``[NOTE]`` text lines for a ``--check`` result's informational
    notes (issue #5862: a yaml entry's raw bytes drifted while its
    canonical hash held). Empty for a result carrying none."""
    return [
        f"[NOTE] {note['path']}: {note['note']}" for note in result.get("notes", [])
    ]


def _marker(check: Mapping[str, Any]) -> str:
    """``SKIP`` for a carried ``local_only`` check, ``NOTE`` for a passing
    check klt reports without grading (``ignored``: an uninterpreted ``pins``
    key, issue #9694 -- a green line would read as klt having checked it),
    else ``PASS`` / ``FAIL``."""
    if check.get("skipped"):
        return "SKIP"
    if not check["passed"]:
        return "FAIL"
    return "NOTE" if check.get("ignored") else "PASS"


def warning_rows(warnings: Sequence[Mapping[str, Any]]) -> list[str]:
    """One row per warning a command printed (issue #10799), under its
    check's line -- a ``[PASS]`` check's too: ``code: file (meaning)``. The
    file is the deck's own string, so it is shown through
    :func:`_one_ascii_line`: a line break in it cannot add a row."""
    rows = []
    for warning in warnings:
        code, file = warning["code"], warning["file"]
        meaning = MEANING.get(code)
        what = f"{code}: {_one_ascii_line(file)}" + (f" ({meaning})" if meaning else "")
        rows.append(f"    warning: {what}")
    return rows


def attestation_check_line(
    check: dict, show: Callable[[str], str] | None = None
) -> str:
    """The text line(s) for one check, one row per line.

    ``show`` (the ``--attest`` text renderers pass ``escaped``: ``--check``,
    issue #10263, and generate mode, issue #10302) fits each row of a check
    whose strings a committed envelope carried. Only ``\\n`` then breaks the
    output tail: any other break character a carried tail holds is a value to
    show, not a row."""
    marker = _marker(check)
    renderer = _WHAT_RENDERERS.get(check["check"])
    if renderer is None:
        raise ValueError(f"unknown attestation check kind: {check['check']!r}")
    rows = [f"[{marker}] {renderer(check)}"]
    if check["check"] == "command":
        rows += warning_rows(check.get("warnings") or ())
        if not check["passed"]:
            tail = check.get("output_tail") or failed_output_tail(check)
            if tail:
                split = tail.splitlines() if show is None else _newline_rows(tail)
                rows += [f"    | {row}" for row in split]
            # Live-only, and only ever present on a generate-mode result: see
            # `signoff_attest_live.attach_record_check_hints` (issue #5538).
            hint = check.get("hint")
            if hint:
                rows.append(f"    hint: {hint}")
    return "\n".join(rows if show is None else map(show, rows))


def _newline_rows(text: str) -> list[str]:
    """``text`` split at ``\\n`` alone; a final ``\\n`` ends the last row."""
    return text.removesuffix("\n").split("\n")
