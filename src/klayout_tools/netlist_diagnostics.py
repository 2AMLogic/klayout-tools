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
:func:`_check_no_unresolved_symbol` (issue #3964). Each raises
:class:`NetlistError` with a machine-readable ``code``.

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
from collections.abc import Iterable, Iterator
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

#: Where a schematic record can end: at a newline, unless a ``{...}`` string
#: opens first. Such a string ends at its first unescaped ``}`` and may span lines.
_RECORD_BREAK_RE = re.compile(r"[{\n]")
_STRING_BREAK_RE = re.compile(r"[\\}]")
#: A record's tag: the first character after the previous record that is not
#: white space. ``C`` is an instance.
_RECORD_TAG_RE = re.compile(r"\S")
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


def _check_no_unresolved_symbol(
    data: bytes,
    rcfile: str | None = None,
    exported_pdk_env: dict[str, str] | None = None,
) -> None:
    """Fail when xschem could not resolve a symbol (issue #3964).

    xschem still writes a "fresh" ``.spice`` for an instance whose symbol does
    not exist, marking it only with a comment line such as
    ``*  E1 -  no_such_device  IS MISSING !!!!``. Unlike the expr gate this one
    must match comment lines: the marker lives in one.
    """
    for number, line in enumerate(data.split(b"\n"), start=1):
        if not _UNRESOLVED_SYMBOL_RE.search(line):
            continue
        snippet = line.decode("utf-8", errors="replace").strip()
        raise NetlistError(
            f"the netlist has an unresolved symbol at line {number}: "
            f"{snippet!r}. xschem could not find a symbol an instance refers "
            "to, so the device is missing from the netlist and none was "
            f"written. {_pdk_env_note(rcfile, exported_pdk_env)}"
            "Fix the symbol path or library.",
            code=UNRESOLVED_SYMBOL_CODE,
        )


def _record_end(text: str, pos: int) -> int:
    """Offset just past the record being read at ``pos``.

    That is its first newline outside a ``{...}`` string, which is where
    xschem 3.4.7 stops reading a record whose fields share a line, as they do
    in a file xschem wrote. A string with no closing brace runs to the end.
    """
    while (found := _RECORD_BREAK_RE.search(text, pos)) is not None:
        pos = found.end()
        if found.group() == "\n":
            return pos
        while (inner := _STRING_BREAK_RE.search(text, pos)) is not None:
            pos = inner.end() + (inner.group() == "\\")
            if inner.group() == "}":
                break
        else:
            break
    return len(text)


def _empty_symbol_references(text: str) -> list[tuple[int, str]]:
    """``(line, record)`` for each instance record in schematic ``text`` whose
    symbol reference is empty.

    Like xschem, this takes the first string after a ``C`` tag as the symbol
    reference, on whichever line it starts. ``line`` is the tag's. ``record``
    is the record with each run of white space as one space, cut to 200
    characters.
    """
    found: list[tuple[int, str]] = []
    pos, line = 0, 1
    while (tag := _RECORD_TAG_RE.search(text, pos)) is not None:
        start = tag.start()
        line += text.count("\n", pos, start)
        instance = tag.group() == "C"
        brace = text.find("{", start) if instance else start
        if brace < 0:
            break
        pos = _record_end(text, brace)
        if instance and text.startswith("{}", brace):
            found.append((line, " ".join(text[start:pos].split())[:200]))
        line += text.count("\n", start, pos)
    return found


def _schematic_texts(paths: Iterable[str]) -> Iterator[tuple[str, str]]:
    """``(path, text)`` of each distinct file in ``paths`` that can be read."""
    seen: set[str] = set()
    for path in paths:
        try:
            real = os.path.realpath(path)
            if real in seen:
                continue
            with open(real, encoding="utf-8", errors="replace") as handle:
                text = handle.read()
        except (OSError, ValueError):  # ValueError: a NUL byte in the path
            continue
        seen.add(real)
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
    expands. A named path that cannot be read here is skipped.
    """
    paths = [schematic]
    for name in decks:
        with open(os.path.join(work_dir, name), "rb") as handle:
            paths += [os.fsdecode(raw) for raw in _SCH_PATH_RE.findall(handle.read())]
    findings = [
        {"schematic": path, "line": line, "record": record}
        for path, text in _schematic_texts(paths)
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
