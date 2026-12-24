"""xschem output capture, the opt-in ``klt netlist --erc`` gate (issue #4953),
and the post-export SPICE content gates.

Every local-backend payload carries a ``diagnostics`` block: xschem's
stdout/stderr, each capped to the last :data:`DIAGNOSTICS_TAIL_BYTES` bytes.
With ``erc=True`` the run additionally fails with
``error.code: "erc_findings"`` when xschem printed ``Error:`` lines (its
netlister's own ERC findings, e.g. ``Error: undriven node: #net1``), before
anything is written. Without ``erc`` behaviour and netlist bytes are unchanged.

Two content gates then read the exported SPICE itself, because xschem writes
a plausible-looking file in both failure cases: :func:`_check_no_unevaluated_expr`
(issue #3482; downgraded to a ``warnings`` entry by
``--allow-unevaluated-expr``, issue #4305) and
:func:`_check_no_unresolved_symbol` (issue #3964). A custom format can hide
that SPICE marker, so :func:`_check_no_symbol_lookup_failure` then reads
stderr for the run as a whole. That report also fails a run whose only user
of the symbol is an instance xschem leaves out of the netlist
(``spice_ignore``); the function's docstring says why.

A symbol may name a file through ``$netlist_dir``, the directory xschem
writes into (``.include $netlist_dir/amp.txt``). ``klt netlist`` points that
at a private temporary directory and removes it before returning, so the
deck would name a directory that does not exist, on a path that is new on
every run. xschem also reads that include while netlisting, to take the
symbol's pin order from its ``.subckt`` line, and the directory is empty, so
the order comes from the symbol instead. Two gates refuse the export (issue
#10777): :func:`_check_no_netlist_dir_leak` reads each delivered deck, and
:func:`_check_no_netlist_dir_lookup` reads xschem's report of the include it
could not open, which with ``-o`` is the only trace in a split sibling the
delivery omits. Each raises :class:`NetlistError` with a machine-readable
``code``.

One gate reads the schematics instead, because the export carries no trace
of the failure: :func:`check_no_empty_symbol_reference` (issue #10545).

Kept out of :mod:`klayout_tools.netlist` to hold that file at its size
ceiling. :class:`NetlistError` is imported at top level from
:mod:`klayout_tools.netlist_export`, where it is defined -- the former lazy
import from ``.netlist`` existed only to dodge a cycle (issue #8678).
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterable, Iterator
from typing import Any

from .netlist_export import NetlistError
from .netlist_pdk import _pdk_env_note

#: ``error.code`` of the ``--erc`` gate.
ERC_FINDINGS_CODE = "erc_findings"

#: ``error.code`` of the schematic gate (:func:`check_no_empty_symbol_reference`).
EMPTY_SYMBOL_REFERENCE_CODE = "empty_symbol_reference"

#: ``error.code`` of the content gate (:func:`_check_no_unevaluated_expr`).
UNEVALUATED_EXPR_CODE = "unevaluated_expr"

#: ``error.code`` of the content gate (:func:`_check_no_unresolved_symbol`).
UNRESOLVED_SYMBOL_CODE = "unresolved_symbol"

#: ``error.code`` of the ``$netlist_dir`` gates (:func:`_check_no_netlist_dir_leak`,
#: :func:`_check_no_netlist_dir_lookup`).
NETLIST_DIR_LEAK_CODE = "netlist_dir_leak"

#: Per-stream cap (bytes of tail kept) for the ``diagnostics`` payload block.
DIAGNOSTICS_TAIL_BYTES = 4096

#: Oldest xschem reported (issue #3482; not verified against xschem's release
#: notes) to evaluate a symbol's ``expr()`` attributes while netlisting.
MIN_EXPR_XSCHEM_VERSION = "3.4.5"

#: xschem prints its own netlister ERC findings (e.g. ``Error: undriven node:
#: #net1``) on stdout/stderr during a normal batch run; measured on 3.4.7 --
#: it has no ``-erc`` flag (``Unknown option``), so the signal is read here.
#: Measured on 3.4.7: a dangling wire (``undriven node``) and shorted pins
#: (``Error: Net shorted: A - B``) are both caught (issue #4962).
_ERC_LINE_RE = re.compile(r"^\s*Error:", re.MULTILINE)

_UNEVALUATED_EXPR_RE = re.compile(rb"\bexpr\s*\(")
_UNRESOLVED_SYMBOL_RE = re.compile(rb"\bIS MISSING\b")
# A generator or rc file can leave stderr mid-line before xschem's report.
# Keep the name on that line, including an empty name after token expansion.
_SYMBOL_LOOKUP_FAILURE_RE = re.compile(
    r"l_s_d\(\): (?:Symbol not found|unable to open file to read schematic): (.*)"
)
# xschem reports the include a symbol's ``spice_sym_def`` names when it cannot
# open it, then keeps the symbol's pin order. Measured on 3.4.7; the Tcl
# error that follows the path repeats it, so the path is cut at the first
# ": " after it.
_INCLUDED_FILE_REPORT_RE = re.compile(
    r"has_included_subcircuit: error opening file (.*?): "
)

# xschem consumes this many braced strings before discarding the line's
# tail. For unknown record types it reads strings up to the end of the line.
_RECORD_STRINGS = {
    **dict.fromkeys("#F[]", 0),
    **dict.fromkeys("vEKGSVLPABN", 1),
    **dict.fromkeys("CT", 2),
}
_RECORD_BREAK_RE = re.compile(r"[{\r\n]")
_LINE_END_RE = re.compile(r"[\r\n]")
_STRING_BREAK_RE = re.compile(r"\\\r*[^\r]|}")
# load_ascii_string drops CR inside strings and copies to a C string.
_EMPTY_REFERENCE_RE = re.compile(r"\{\r*(?:}|(?:\\\r*)?\x00)")
#: A record's tag: the first character after the previous record that is not
#: white space. ``C`` is an instance.
_RECORD_TAG_RE = re.compile(r"\S")
# An executable path with no shebang may be either a program or a static
# sheet with execute permissions. Recognize a schematic's first data record
# without requiring a particular extension or a version header.
_SCHEMATIC_START_RE = re.compile(
    r"\s*(?:[#F][^\r\n]*[\r\n]\s*)*(?:[vEKGSVCT]\s*\{|[LPABN]\s+[-+.0-9])"
)
#: The schematic xschem expanded for a subcircuit (``** sch_path: /abs/x.sch``).
_SCH_PATH_RE = re.compile(rb"^\*\*[ \t]*sch_path:[ \t]*(.*?)[ \t]*\r?$", re.MULTILINE)
#: How many findings the message and ``error.empty_symbol_references`` carry.
_MAX_REPORTED_REFERENCES = 20


def _tail(text: str, limit: int = DIAGNOSTICS_TAIL_BYTES) -> dict[str, Any]:
    raw = text.encode("utf-8", errors="replace")
    if len(raw) <= limit:
        return {"text": text, "truncated": False}
    kept = raw[-limit:].decode("utf-8", errors="replace")
    return {"text": kept, "truncated": True}


def _erc_findings(stdout: str, stderr: str) -> list[str]:
    found: list[str] = []
    for stream in (stdout, stderr):
        for line in stream.splitlines():
            if _ERC_LINE_RE.match(line):
                found.append(line.strip())
    return found


def check_erc(stdout: str, stderr: str) -> None:
    """Raise ``NetlistError(erc_findings)`` when xschem reported ERC findings."""
    findings = _erc_findings(stdout, stderr)
    if not findings:
        return
    shown = findings[:20]
    more = len(findings) - len(shown)
    raise NetlistError(
        f"xschem reported {len(findings)} ERC finding(s): "
        + "; ".join(shown)
        + (f"; ... and {more} more" if more else "")
        + ". Nothing was written.",
        code=ERC_FINDINGS_CODE,
        details={"findings": shown, "finding_count": len(findings)},
    )


def diagnostics_block(stdout: str, stderr: str, *, erc: bool = False) -> dict[str, Any]:
    """The payload's ``diagnostics`` block; with ``erc`` it first gates on ERC."""
    if erc:
        check_erc(stdout, stderr)
    out, err = _tail(stdout), _tail(stderr)
    return {
        "stdout": out["text"],
        "stderr": err["text"],
        "stdout_truncated": out["truncated"],
        "stderr_truncated": err["truncated"],
    }


def _find_unevaluated_expr(data: bytes) -> tuple[int, str] | None:
    """First ``(line, snippet)`` holding a literal ``expr(...)``, else ``None``.

    Comment lines (``*``) are ignored, and ``\\b`` keeps longer identifiers such
    as ``myexpr(`` from matching.
    """
    for number, line in enumerate(data.split(b"\n"), start=1):
        if line.lstrip().startswith(b"*") or not _UNEVALUATED_EXPR_RE.search(line):
            continue
        return number, line.decode("utf-8", errors="replace").strip()
    return None


def _check_no_unevaluated_expr(data: bytes, version: str | None) -> None:
    """Fail when the netlist still holds a literal ``expr(...)`` (issue #3482).

    xschem releases that do not evaluate a symbol's ``expr()`` attributes
    still write a "fresh" ``.spice`` file, which ngspice then cannot load.
    """
    hit = _find_unevaluated_expr(data)
    if hit is None:
        return
    number, snippet = hit
    raise NetlistError(
        f"the netlist has an unevaluated expr(...) at line {number}: "
        f"{snippet!r}. xschem version: {version or 'unknown'}; releases "
        f"older than {MIN_EXPR_XSCHEM_VERSION} are reported not to "
        "evaluate expr() (unverified). ngspice cannot load this netlist, "
        "so none was written; use a newer xschem.",
        code=UNEVALUATED_EXPR_CODE,
    )


def _unevaluated_expr_warnings(
    data: bytes, version: str | None, allow: bool
) -> list[dict[str, Any]]:
    """Gate on, or downgrade to a warning, an unevaluated ``expr(...)``.

    Without ``allow`` this raises exactly like
    :func:`_check_no_unevaluated_expr`; with it (issue #4305) the hit becomes
    a ``warnings`` entry for the payload instead.
    """
    if not allow:
        _check_no_unevaluated_expr(data, version)
        return []
    hit = _find_unevaluated_expr(data)
    if hit is None:
        return []
    return [
        {
            "code": UNEVALUATED_EXPR_CODE,
            "line": hit[0],
            "snippet": hit[1],
            "xschem_version": version,
        }
    ]


def _unresolved_symbol_error(
    finding: str,
    remedy: str,
    rcfile: str | None,
    exported_pdk_env: dict[str, str] | None,
) -> NetlistError:
    return NetlistError(
        f"{finding} {_pdk_env_note(rcfile, exported_pdk_env)}{remedy}",
        code=UNRESOLVED_SYMBOL_CODE,
    )


def _check_no_unresolved_symbol(
    data: bytes,
    rcfile: str | None = None,
    exported_pdk_env: dict[str, str] | None = None,
) -> None:
    """Fail on the missing-symbol marker in one SPICE deck (issue #3964).

    The marker is a comment such as ``*  E1 -  no_such_device  IS MISSING !!!!``,
    so unlike the expr gate this one reads comment lines.
    """
    for number, line in enumerate(data.split(b"\n"), start=1):
        if _UNRESOLVED_SYMBOL_RE.search(line):
            snippet = line.decode("utf-8", errors="replace").strip()
            raise _unresolved_symbol_error(
                f"the netlist has an unresolved symbol at line {number}: "
                f"{snippet!r}. xschem could not netlist the instance correctly, "
                "so nothing was written.",
                "Fix the symbol path or library.",
                rcfile,
                exported_pdk_env,
            )


def _check_no_symbol_lookup_failure(
    stderr: str,
    rcfile: str | None = None,
    exported_pdk_env: dict[str, str] | None = None,
) -> None:
    """Fail on xschem's stderr diagnostic for a symbol it could not load.

    An instance-level format can replace the SPICE marker with a device card
    whose pins are missing. A schematic used as a symbol can also lose a pin
    when xschem reports that it could not open the pin's symbol file. Both
    diagnostics describe the whole run and name no deck. Call this after
    :func:`_check_no_unresolved_symbol` has read every deck being delivered,
    so that a marked deck reports its own line.

    xschem prints the diagnostic while it loads a schematic, before it decides
    which instances to netlist, and the text is the same whether or not the
    instance has ``spice_ignore`` set. So this fails a run even when every
    instance that uses the symbol is left out of the netlist, and the message
    says so. Measured on xschem 3.4.7: with ``spice_ignore=true`` or ``open``
    the netlist is the one a loaded symbol gives, but with
    ``spice_ignore=short`` it is not, because a symbol that did not load has
    no pins for xschem to short together.

    xschem prints the reference after expanding its ``@`` tokens, and that can
    leave no name on the line. Measured on xschem 3.4.7: ``@lib/nfet.sym``
    (even when the instance sets ``lib``), ``@model.sym``, ``@sym`` and a
    reference that starts with a line break. Such a run fails too. The
    message gives the first name that any report carries. When no report
    carries one, it says that xschem printed no name.
    """
    names = _SYMBOL_LOOKUP_FAILURE_RE.findall(stderr)
    if not names:
        return
    named = [name for name in names if name.strip()]
    if named:
        report = f"xschem could not load {named[0]!r}, so nothing was written."
        remedy = "Fix the symbol path or library, or remove the instance."
    else:
        report = (
            "xschem reported a symbol it could not load and printed no name "
            "for it, so nothing was written. xschem 3.4.7 does that for a "
            "symbol reference such as '@lib/nfet.sym' or '@model.sym', and "
            "for one that starts with a line break."
        )
        remedy = "Fix the symbol reference, or remove the instance."
    raise _unresolved_symbol_error(
        f"the schematic has an unresolved symbol: {report} An instance that "
        "xschem leaves out of the netlist (spice_ignore) counts too, "
        "because xschem's report does not say which instances use the "
        "symbol.",
        remedy,
        rcfile,
        exported_pdk_env,
    )


def _netlist_dir_regex(work_dir: str) -> str:
    """``work_dir`` as ``-o`` gave it to xschem or in its resolved form, alone
    or before a ``/``: the next character must not continue its name."""
    paths = dict.fromkeys((work_dir, os.path.realpath(work_dir)))
    return "(?:" + "|".join(map(re.escape, paths)) + r")(?![\w-])"


def _netlist_dir_leak_error(finding: str) -> NetlistError:
    return NetlistError(
        f"{finding} klt netlist has xschem write into a private temporary "
        "directory, removed before the command returns, so a $netlist_dir "
        "path is new on every run and does not exist in the delivered "
        "netlist. When a symbol's spice_sym_def carries that include, xschem "
        "also reads it while netlisting, to take the pin order from its "
        ".subckt line; the directory is empty when xschem starts, so the "
        "order comes from the symbol and not from the file. Nothing was "
        "written. Refer to the file by a path that does not depend on the "
        "netlist directory or on where klt was started: an absolute path, or "
        "tcleval(.include [abs_sym_path amp.txt]) with the file's directory "
        "on XSCHEM_LIBRARY_PATH.",
        code=NETLIST_DIR_LEAK_CODE,
    )


def _netlist_dir_leak(data: bytes, work_dir: str) -> tuple[int, str] | None:
    """First ``(line, snippet)`` of ``data`` naming ``work_dir``, else
    ``None``. Comment lines count: the path is wrong wherever it is."""
    pattern = re.compile(
        _netlist_dir_regex(work_dir).encode("utf-8", errors="surrogateescape")
    )
    for number, line in enumerate(data.split(b"\n"), start=1):
        if pattern.search(line):
            return number, line.decode("utf-8", errors="replace").strip()
    return None


def _check_no_netlist_dir_leak(data: bytes, work_dir: str) -> None:
    """Fail when one delivered deck names the netlist directory."""
    hit = _netlist_dir_leak(data, work_dir)
    if hit is None:
        return
    number, snippet = hit
    raise _netlist_dir_leak_error(
        f"the netlist names the temporary netlist directory at line {number}: "
        f"{snippet!r}."
    )


def _check_no_netlist_dir_lookup(stream: str, work_dir: str) -> None:
    """Fail when xschem reports an include it could not open in ``work_dir``.

    That report is how a ``$netlist_dir`` include shows when the deck that
    carries it is a split sibling ``-o`` omits: the delivered deck is then
    clean, but its instance line took the symbol's pin order.
    """
    pattern = re.compile(_netlist_dir_regex(work_dir))
    for path in _INCLUDED_FILE_REPORT_RE.findall(stream):
        if pattern.match(path):
            raise _netlist_dir_leak_error(
                "xschem could not open the include a symbol names in the "
                f"temporary netlist directory: {path!r}."
            )


def content_gates(
    version: str | None,
    allow_unevaluated_expr: bool,
    rcfile: str | None,
    exported_pdk_env: dict[str, str] | None,
    stderr: str,
    *,
    stdout: str,
    work_dir: str,
) -> tuple[Callable[[bytes], list[dict[str, Any]]], Callable[[], None]]:
    """Return the gate for one delivered deck and the gate for the xschem run.

    The deck gate returns that deck's ``warnings`` entries. Call the run gate
    once the deck gate has read every deck being delivered.
    """

    def check_content(data: bytes) -> list[dict[str, Any]]:
        warnings = _unevaluated_expr_warnings(data, version, allow_unevaluated_expr)
        _check_no_unresolved_symbol(data, rcfile, exported_pdk_env)
        _check_no_netlist_dir_leak(data, work_dir)
        return warnings

    def check_run() -> None:
        _check_no_symbol_lookup_failure(stderr, rcfile, exported_pdk_env)
        _check_no_netlist_dir_lookup(stdout, work_dir)

    return check_content, check_run


def _line_end(text: str, pos: int) -> int:
    end = _LINE_END_RE.search(text, pos)
    return end.end() if end else len(text)


def _string_end(text: str, brace: int) -> int:
    """Offset past the first unescaped closing brace, or the end of input."""
    pos = brace + 1
    while special := _STRING_BREAK_RE.search(text, pos):
        pos = special.end()
        if special.group() == "}":
            return pos
    return len(text)


def _record_end(text: str, pos: int, tag: str) -> int:
    remaining = _RECORD_STRINGS.get(tag)
    while remaining != 0:
        field = _RECORD_BREAK_RE.search(text, pos)
        if field is None:
            return len(text)
        if field.group() != "{":
            return field.end()
        pos = _string_end(text, field.start())
        if remaining is not None:
            remaining -= 1
    return _line_end(text, pos)


def _empty_instance_offsets(text: str) -> Iterator[tuple[int, int]]:
    pos = embedded_depth = 0
    while match := _RECORD_TAG_RE.search(text, pos):
        tag, start = match.group(), match.start()
        if tag != "C":
            if tag == "[":
                embedded_depth += 1
            elif tag == "]":
                embedded_depth = max(0, embedded_depth - 1)
            pos = _record_end(text, start, tag)
            continue

        # load_inst takes the first braced string even on a later line.
        brace = text.find("{", start + 1)
        if brace < 0:
            return
        pos = _record_end(text, brace, tag)
        if _EMPTY_REFERENCE_RE.match(text, brace):
            if not embedded_depth:
                yield start, pos
            # load_inst returns as soon as the reference is empty. Its
            # attributes can describe the finding, but cannot consume later
            # records, even if they contain an unmatched opening brace.
            pos = _line_end(text, _string_end(text, brace))


def _empty_symbol_references(text: str) -> list[tuple[int, str]]:
    """Line of each dropped sheet instance and up to 200 characters of its record."""
    text = text.replace("\r\n", "\n")
    found: list[tuple[int, str]] = []
    previous, line = 0, 1
    for start, end in _empty_instance_offsets(text):
        line += text.count("\n", previous, start) + text.count("\r", previous, start)
        found.append((line, " ".join(text[start:end].split())[:200]))
        previous = start
    return found


def _schematic_texts(schematic: str, children: list[str]) -> Iterator[tuple[str, str]]:
    """``(path, text)`` of each readable, distinct schematic source."""
    seen: set[str] = set()
    for path in [schematic, *children]:
        try:
            real = os.path.realpath(path)
            if real in seen:
                continue
            with open(real, encoding="utf-8", errors="replace", newline="") as handle:
                text = handle.read()
        except (OSError, ValueError):  # ValueError: a NUL byte in the path
            continue
        seen.add(real)
        # xschem's is_xschem_file identifies generator scripts by their
        # shebang. An explicit gen(args) can also run a headerless shell
        # script or a binary. The exported path has lost those arguments.
        if text.startswith("#!"):
            continue
        if (
            path != schematic
            and os.access(real, os.X_OK)
            and not _SCHEMATIC_START_RE.match(text)
        ):
            continue
        yield path, text


def check_no_empty_symbol_reference(
    schematic: str, work_dir: str, decks: Iterable[str]
) -> None:
    """Fail when an instance has an empty symbol reference (issue #10545).

    Measured on xschem 3.4.7: a record such as ``C {} 0 0 0 0 {name=M1 ...}``
    is dropped while its schematic loads, in the top sheet and in a
    subcircuit's alike. The export then has no card and no comment for the
    device, and nothing on stderr identifies a dropped instance. The
    ``SKIPPING |...|`` line printed there is xschem's report of any text left
    on a record's line: it also appears for two spaces after a valid
    instance, and it is absent when the placement fields are on the next line.

    So this reads the schematics: ``schematic``, and each one that the
    exported decks (``decks``, file names in ``work_dir``) name in a
    ``** sch_path:`` comment, which xschem writes above a subcircuit it
    expands. Generator programs and unreadable paths are skipped. The decks
    do not contain the schematic text that a generator emitted.
    """
    children: list[str] = []
    for name in decks:
        with open(os.path.join(work_dir, name), "rb") as handle:
            children.extend(
                os.fsdecode(raw) for raw in _SCH_PATH_RE.findall(handle.read())
            )
    findings = [
        {"schematic": path, "line": line, "record": record}
        for path, text in _schematic_texts(schematic, children)
        for line, record in _empty_symbol_references(text)
    ]
    if not findings:
        return
    shown = findings[:_MAX_REPORTED_REFERENCES]
    more = len(findings) - len(shown)
    raise NetlistError(
        f"empty symbol reference in {len(findings)} instance record(s): "
        + "; ".join(
            f"{found['schematic']} line {found['line']}: {found['record']!r}"
            for found in shown
        )
        + (f"; ... and {more} more" if more else "")
        + ". xschem drops such an instance without reporting it, so its "
        "device would be missing from the netlist and nothing was written. "
        "Name the symbol in the record, or remove the record.",
        code=EMPTY_SYMBOL_REFERENCE_CODE,
        details={
            "empty_symbol_references": shown,
            "empty_symbol_reference_count": len(findings),
        },
    )
