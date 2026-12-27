"""The ``$netlist_dir`` content gates of ``klt netlist`` (issue #10777).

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
``code``. :func:`klayout_tools.netlist_diagnostics.content_gates` runs both.

Kept out of :mod:`klayout_tools.netlist_diagnostics` to hold that file under
the size limit.
"""

from __future__ import annotations

import os
import re

from .netlist_export import NetlistError

#: ``error.code`` of the ``$netlist_dir`` gates (:func:`_check_no_netlist_dir_leak`,
#: :func:`_check_no_netlist_dir_lookup`).
NETLIST_DIR_LEAK_CODE = "netlist_dir_leak"

# xschem reports the include a symbol's ``spice_sym_def`` names when it cannot
# open it, then keeps the symbol's pin order. Measured on 3.4.7; the Tcl
# error that follows the path repeats it, so the path is cut at the first
# ": " after it.
_INCLUDED_FILE_REPORT_RE = re.compile(
    r"has_included_subcircuit: error opening file (.*?): "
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
