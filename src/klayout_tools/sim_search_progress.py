"""How far a ``measurements[].search`` corner got (issues #4121, #11980).

The bisection block of :mod:`klayout_tools.sim_search` leaves two kinds of line
in the ngspice log: a begin marker ahead of each search's first probe
(:func:`begin_line`) and the ``print`` of its final state after its loop
(:func:`parse_state`). :func:`killed_clause` turns them into the clause an
``engine_killed`` diagnostic carries, so a caller can tell a signal that hit
during a search from one that came after every search had reported.

The evidence is one-sided: a line present in the log was reached; an absent one
may never have run, or may have been lost with the process. Each statement here
is therefore no stronger than what the captured output supports.
"""

from __future__ import annotations

import re
from typing import Any

_PRINT_RE = re.compile(
    r"^\s*klt_s(\d+)_(lo|hi|n|st|x)\s*=\s*([-+0-9.eE]+(?:inf|nan)?)\s*$",
    re.MULTILINE,
)
_BEGIN_RE = re.compile(r"^\s*klt_s(\d+)_begin\s*$", re.MULTILINE)


def begin_line(k: int) -> str:
    """The deck line marking that search ``k`` (in declared order) started."""
    return f"echo klt_s{k}_begin"


def parse_state(log_text: str) -> dict[int, dict[str, float]]:
    """``{k: {"lo": ..., "hi": ..., "n": ..., "st": ..., "x": ...}}`` for
    whatever each search's final ``print`` left in the log."""
    states: dict[int, dict[str, float]] = {}
    for match in _PRINT_RE.finditer(log_text):
        try:
            number = float(match.group(3))
        except ValueError:
            continue
        states.setdefault(int(match.group(1)), {})[match.group(2)] = number
    return states


def is_complete(state: dict[str, float] | None) -> bool:
    """Whether a parsed state is enough to report that search's outcome."""
    return state is not None and {"lo", "hi", "n", "st"} <= set(state)


def killed_clause(measurements_spec: list[dict[str, Any]], log_text: str) -> str:
    """``"; [search_<phase>] ..."`` for a corner whose engine died by a signal;
    empty without a ``search`` entry, so that message is unchanged.

    ``search_finished`` needs every search's printed state. Anything less is
    ``search_unfinished``, or ``search_not_started`` when the log shows no
    search at all.
    """
    names = [
        spec["name"] for spec in measurements_spec if spec.get("search") is not None
    ]
    if not names:
        return ""
    states = parse_state(log_text)
    printed = [k for k in range(len(names)) if is_complete(states.get(k))]
    if len(printed) == len(names):
        return (
            f"; [search_finished] every search printed its final state "
            f"({_quoted(names, printed)}), so the signal came after the searches; "
            "earlier memory corruption is not ruled out"
        )
    begun = {int(k) for k in _BEGIN_RE.findall(log_text)}
    reached = [k for k in range(len(names)) if k in begun or k in printed]
    if not reached:
        return (
            "; [search_not_started] the captured output shows no search "
            "starting: the signal hit before the first probe, or that output "
            "was lost with the process"
        )
    latest = reached[-1]
    if latest in printed:
        pending = next(k for k in range(len(names)) if k not in printed)
        where = (
            f"search '{names[pending]}' is unfinished: the captured output shows "
            "neither its start nor its final state"
        )
    else:
        where = (
            f"search '{names[latest]}' started but its final state was not "
            "printed: the signal hit during it, or that output was lost with "
            "the process"
        )
    done = f" (state printed for {_quoted(names, printed)})" if printed else ""
    return f"; [search_unfinished] {where}{done}"


def _quoted(names: list[str], which: list[int]) -> str:
    return ", ".join(f"'{names[k]}'" for k in which)
