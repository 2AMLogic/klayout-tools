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
(``spice_ignore``); the function's docstring says why. Each raises
:class:`NetlistError` with a machine-readable ``code``.

One report is a warning and not a gate (issue #10785): when xschem cannot
open the file a symbol's ``spice_sym_def`` includes, it keeps the symbol's
own pin order and says so on stdout. :func:`_unopened_include_warnings`
reads the whole stdout for it, whatever the path, because some decks name
an include that exists only where the simulation runs.

Kept out of :mod:`klayout_tools.netlist` to hold that file at its size
ceiling. :class:`NetlistError` is imported at top level from
:mod:`klayout_tools.netlist_export`, where it is defined -- the former lazy
import from ``.netlist`` existed only to dodge a cycle (issue #8678).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from .netlist_export import NetlistError
from .netlist_pdk import _pdk_env_note

#: ``error.code`` of the ``--erc`` gate.
ERC_FINDINGS_CODE = "erc_findings"

#: ``error.code`` of the content gate (:func:`_check_no_unevaluated_expr`).
UNEVALUATED_EXPR_CODE = "unevaluated_expr"

#: ``error.code`` of the content gate (:func:`_check_no_unresolved_symbol`).
UNRESOLVED_SYMBOL_CODE = "unresolved_symbol"

#: ``warnings`` code for an include xschem could not open (issue #10785).
INCLUDE_NOT_OPENED_CODE = "include_not_opened"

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

#: xschem prints this when it cannot open the file a symbol's ``spice_sym_def``
#: includes, and then keeps the symbol's own pin order. Measured on 3.4.7: the
#: name follows, then ``": "`` and the Tcl error, which repeats the name.
_INCLUDED_FILE_REPORT = "has_included_subcircuit: error opening file "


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


def _unopened_includes(stdout: str) -> list[str]:
    """Files xschem reported it could not open, as it printed them, each once.

    A name runs from the report to the first ``": "`` after it, which starts
    the Tcl error, so it can span lines: xschem 3.4.7 takes the whole rest
    of the attribute as the file name when a second line follows the path.
    A name never reaches past the next report, and a report with no
    ``": "`` ends at its line break. The report is read wherever it starts
    on a line.
    """
    names = []
    for rest in stdout.split(_INCLUDED_FILE_REPORT)[1:]:
        end = rest.find(": ")
        if end == -1:
            end = rest.find("\n")
        names.append(rest if end == -1 else rest[:end])
    return list(dict.fromkeys(names))


def _unopened_include_warnings(stdout: str) -> list[dict[str, Any]]:
    """A ``warnings`` entry per include xschem reported it could not open.

    An entry names the file as xschem printed it. The report describes the
    xschem run and not one deck, so the whole stdout is read, and the export
    goes on: the status and the netlist bytes are unchanged.
    """
    return [
        {
            "code": INCLUDE_NOT_OPENED_CODE,
            "file": name,
            "message": (
                f"xschem could not open {name!r}, which a symbol's "
                "spice_sym_def includes, so it kept the symbol's own pin "
                "order: an instance line may be connected to the wrong ports. "
                "The netlist was exported as xschem wrote it. Fix the "
                "include's path if the file should exist here."
            ),
        }
        for name in _unopened_includes(stdout)
    ]


def content_gates(
    version: str | None,
    allow_unevaluated_expr: bool,
    rcfile: str | None,
    exported_pdk_env: dict[str, str] | None,
    stderr: str,
) -> tuple[Callable[[bytes], list[dict[str, Any]]], Callable[[], None]]:
    """Return the gate for one delivered deck and the gate for the xschem run.

    The deck gate returns that deck's ``warnings`` entries. Call the run gate
    once the deck gate has read every deck being delivered.
    """

    def check_content(data: bytes) -> list[dict[str, Any]]:
        warnings = _unevaluated_expr_warnings(data, version, allow_unevaluated_expr)
        _check_no_unresolved_symbol(data, rcfile, exported_pdk_env)
        return warnings

    def check_run() -> None:
        _check_no_symbol_lookup_failure(stderr, rcfile, exported_pdk_env)

    return check_content, check_run
