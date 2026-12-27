"""Validate extra symbol directories, capture xschem's path, and resolve symbols."""

from __future__ import annotations

import os
from binascii import unhexlify
from collections.abc import Sequence
from pathlib import Path

from .netlist_export import NetlistError

# Under the private -o directory, but outside the top-level files that klt
# considers as candidate netlists. Tcl creates the directory inside its catch.
REPORT_PATH = Path(".klt") / "symbol-search-path"
REPORT_ENV = "KLT_XSCHEM_PATH_REPORT"


#: ``error.symbol_search_path[i].source``: who put a search-path entry there
#: (issue #10845). klt knows its own additions; everything else was set by
#: xschem's default or by an rc file, and klt does not guess which line.
SEARCH_SOURCE_RC_OR_DEFAULT = "xschem_default_or_rc_file"
SEARCH_SOURCE_SYMBOL_PATH = "klt_symbol_path"
SEARCH_SOURCE_WORKING_DIRECTORY = "klt_working_directory"
SEARCH_SOURCE_STOCK_LIBRARY = "klt_stock_library"

_SEARCH_SOURCE_LABELS = {
    SEARCH_SOURCE_RC_OR_DEFAULT: "xschem default or rc file",
    SEARCH_SOURCE_SYMBOL_PATH: "klt: --symbol-path",
    SEARCH_SOURCE_WORKING_DIRECTORY: "klt: working directory",
    SEARCH_SOURCE_STOCK_LIBRARY: "klt: stock devices library",
}


def resolve_symbol_path(symbol_path: Sequence[str]) -> list[str]:
    """Resolve the ``--symbol-path`` directories to absolute real paths."""
    resolved: list[str] = []
    for entry in symbol_path:
        if not os.path.isdir(entry):
            raise NetlistError(f"--symbol-path is not a directory: {entry}")
        real = os.path.realpath(entry)
        if os.pathsep in real:  # xschem would split it into other directories.
            raise NetlistError(
                f"--symbol-path cannot contain {os.pathsep!r}, which separates "
                f"the entries of xschem's search path: {real}"
            )
        resolved.append(real)
    return resolved


def report_tcl(mode: str) -> str:
    """A best-effort snapshot. Tcl locals stay local to the reporting code."""
    return (
        "catch {apply {{mode path} {"
        f"set report $::env({REPORT_ENV}); "
        "file mkdir [file dirname $report]; "
        "set channel [open $report $mode]; "
        "try {chan puts $channel [binary encode hex [encoding convertto utf-8 $path]]} "
        "finally {close $channel}"
        "}} "
        f"{mode} "
        "[expr {[info exists XSCHEM_LIBRARY_PATH] ? $XSCHEM_LIBRARY_PATH : {}}]}"
    )


def _read_report(report_file: Path) -> tuple[list[str], list[str]] | None:
    """Read two complete hex-encoded UTF-8 lines, including an empty path."""
    try:
        before, after, tail = report_file.read_bytes().split(b"\n")
        if tail:
            return None
        return (
            unhexlify(before).decode("utf-8").split(os.pathsep),
            unhexlify(after).decode("utf-8").split(os.pathsep),
        )
    except (OSError, ValueError):
        return None


def symbol_search_path(
    report_file: Path, symbol_path: Sequence[str]
) -> list[dict[str, str]] | None:
    """The entries of xschem's symbol search path, in order, each with its
    source; ``None`` when xschem reported no path (issue #10845).

    Reads the two snapshots the forced ``--tcl`` saved. The second
    is the first plus klt's own appends, so an entry at or past the first
    report's length is klt's (a ``--symbol-path`` directory, ``.`` or the
    stock library). Before that length, an entry that resolves to a
    ``--symbol-path`` directory (given here resolved) was placed by an rc
    file, however it is spelled, and every other entry is xschem's default or
    an rc file's. Empty entries -- a leading or doubled separator -- are not
    directories and are dropped. A directory that does not exist is kept:
    xschem searched for it
    and skipped it, which is the thing to notice. ``--pdk`` is never a
    source: it adds no entry, an rc file adds one through ``PDK_ROOT``/``PDK``.
    """
    report = _read_report(report_file)
    if report is None:
        return None
    before, after = report
    entries: list[dict[str, str]] = []
    for index, path in enumerate(after):
        if not path:
            continue
        appended = index >= len(before)
        if appended and path == ".":
            source = SEARCH_SOURCE_WORKING_DIRECTORY
        elif os.path.realpath(os.path.expanduser(path)) in symbol_path:
            source = SEARCH_SOURCE_SYMBOL_PATH
        elif appended:
            source = SEARCH_SOURCE_STOCK_LIBRARY
        else:
            source = SEARCH_SOURCE_RC_OR_DEFAULT
        entries.append({"path": path, "source": source})
    return entries


def symbol_file(reference: str, directories: Sequence[str]) -> str | None:
    """Where xschem opens a symbol ``reference``, or ``None`` when no file
    of that name is on the path (issue #10619).

    An absolute reference is the path itself. Otherwise xschem looks into
    each directory of its search path in order, then into its working
    directory, and stops at the first file it finds. An instance's reference
    is used as written: xschem does not add ``.sym`` to a bare name.
    """
    if os.path.isabs(reference):
        return reference if os.path.isfile(reference) else None
    # _launch_xschem inherits klt's working directory.
    for directory in (*directories, os.getcwd()):
        candidate = os.path.abspath(
            os.path.join(os.path.expanduser(directory), reference)
        )
        if os.path.isfile(candidate):
            return candidate
    return None


def search_path_note(entries: list[dict[str, str]] | None) -> str:
    """The search path as the ``unresolved_symbol`` message states it."""
    if entries is None:
        return "The symbol search path is unavailable: klt could not read it. "
    if not entries:
        return (
            "Symbol search path (xschem's XSCHEM_LIBRARY_PATH, in search order): "
            "empty, so xschem searched only its working directory. "
        )
    listed = "; ".join(
        f"{number}. {entry['path']!r} ({_SEARCH_SOURCE_LABELS[entry['source']]})"
        for number, entry in enumerate(entries, start=1)
    )
    return (
        "Symbol search path (xschem's XSCHEM_LIBRARY_PATH, in search order): "
        f"{listed}. "
    )
