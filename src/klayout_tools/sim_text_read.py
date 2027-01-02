"""Best-effort whole-file text reads of host files the sweep inspects.

Split out of :mod:`klayout_tools.sim` (file-size ratchet, issue #12548): an
engine log read after a corner, and the top-level netlist scanned for a
``trnoise`` source. Both honour ``_run_corner``'s "never raises" contract --
a missing or unreadable file yields empty text (``False`` for the scan), and
the corner-classified diagnostics carry the failure instead.
"""

from __future__ import annotations

import os


def read_log_file(path: str) -> str:
    """Best-effort whole-file read of an engine log: a missing or unreadable
    file yields empty text, never an exception (``_run_corner``'s
    "never raises" contract -- the corner-classified diagnostics carry the
    failure instead)."""
    if not os.path.isfile(path):
        return ""
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            return handle.read()
    except OSError:
        return ""


def netlist_mentions_trnoise(netlist_path: str) -> bool:
    """Best-effort: does the request's top-level netlist text contain a
    ``trnoise`` source? Never raises; an unreadable/empty path is ``False``."""
    if not netlist_path:
        return False
    try:
        with open(netlist_path, encoding="utf-8", errors="replace") as handle:
            return "trnoise" in handle.read().lower()
    except OSError:
        return False
