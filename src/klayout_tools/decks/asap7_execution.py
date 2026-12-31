"""Execution mode of the packaged ASAP7 DRC deck (issue #12088).

The deck (``asap7.drc``) checks the whole layout flat unless it is given
``--deck-var execution_mode=hierarchical``, which turns on KLayout's deep
mode. This module declares the rules that stay flat in that mode and builds
the report's ``deck_execution`` block. The caller-facing writeup is
``docs/cli/drc.md``, "Hierarchical execution".
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from .._provenance import sha256_file
from .asap7_rules import DECK_PATH

#: The ``--deck-var`` name that selects the mode.
DECK_VAR = "execution_mode"

#: Rules the deck evaluates on flat re-reads of their layers in a hierarchical
#: run. Grouped by the construct that deep mode does not reproduce (which rules
#: were observed to differ is recorded in ``docs/cli/drc.md``):
#:
#: - ``vwidth_not_multiple`` (``ACTIVE.W.2``, ``SDT.W.3``): deep mode reports
#:   a merged polygon with a hole as non-rectilinear, so the helper skips it;
#: - edge on or inside a polygon (``*.AUX.*``): deep mode loses edges that
#:   coincide across cells;
#: - one-complete-side enclosure (``*.EN.*``): built on that edge test or on a
#:   Ruby ``select``;
#: - the net-aware spacings (``ACTIVE.S.2A``, ``LIG.*.S.*``): net-aware pairs
#:   are missed between instances.
FLAT_RULES: tuple[str, ...] = (
    "ACTIVE.S.2A",
    "ACTIVE.W.2",
    "GATE.ACTIVE.AUX.3",
    "GCUT.AUX.2",
    "LIG.GATE.AUX.1",
    "LIG.LISD.S.6",
    "LIG.LISD.S.7",
    "LIG.SDT.S.8",
    "SDT.W.3",
    "V0.M1.EN.1",
    "V1.M1.EN.1",
    "V1.M2.EN.2",
    "V2.M3.EN.2",
)

#: The line that states the mode that ran. The deck prints it as output when
#: hierarchical execution is requested, and as a progress marker always.
_ECHO_RE = re.compile(
    r"^asap7 execution_mode: (flat|hierarchical)(?: \((\w+)\))?$", re.MULTILINE
)


def deck_execution_fields(
    deck_file: str, deck_vars: dict[str, str] | None, stdout: str | None
) -> dict[str, Any]:
    """``{"deck_execution": {...}}`` for a run of the packaged deck (matched
    by content), else ``{}``.

    ``mode`` is what the deck says it ran, not what was asked for: without its
    echo line the deck never turned deep mode on, so the run was flat."""
    try:
        if sha256_file(deck_file) != sha256_file(str(DECK_PATH)):
            return {}
    except OSError:
        return {}
    echo = _ECHO_RE.search(stdout or "")
    execution: dict[str, Any] = {
        "mode": echo[1] if echo else "flat",
        "requested_mode": (deck_vars or {}).get(DECK_VAR, "flat"),
    }
    if execution["mode"] == "hierarchical":
        execution["flat_rules"] = list(FLAT_RULES)
    if echo and echo[2]:
        execution["fallback_reason"] = echo[2]
    return {"deck_execution": execution}


def timed_out_execution_fields(
    deck_file: str, deck_vars: dict[str, str] | None, markers: Iterable[str]
) -> dict[str, Any]:
    """:func:`deck_execution_fields` for a run killed at its time limit (issue
    #12373), from the names on its progress ``markers``. ``{}`` until one of
    them states the mode: a run killed before then had not settled it."""
    stated = "\n".join(markers)
    if not _ECHO_RE.search(stated):
        return {}
    return deck_execution_fields(deck_file, deck_vars, stated)
