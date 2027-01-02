"""How far a ``measurements[].search`` corner got (issues #4121, #11980).

The bisection block of :mod:`klayout_tools.sim_search` logs a begin marker,
one record per probe and a final state for each search. Only the final
state establishes completion, even when all expected probes are present.

The evidence is one-sided: a line present in the log was reached; an absent one
may never have run, or may have been lost with the process. Each statement here
is therefore no stronger than what the captured output supports.
"""

from __future__ import annotations

import math
import re
from typing import Any, TypedDict

_STATE_FIELDS = ("lo", "hi", "n", "st", "x")
# A search index exactly as the deck writes it. Anything else, such as a run of
# digits too long for int(), is ordinary output and does not end a section.
_INDEX = "(?:0|[1-9][0-9]{0,8})"
# Match one contiguous print, including the newline after x. At EOF even a
# valid number like "3" can be the start of "3.750000000000000e-01".
_STATE_RE = re.compile(
    r"^[ \t]*(?P<prefix>(?:const\.)?klt_s(?P<k>"
    + _INDEX
    + "))"
    + r"[ \t]*(?P=prefix)".join(
        rf"_{field}[ \t]*=[ \t]*(?P<{field}>\S+)[ \t]*\r?\n" for field in _STATE_FIELDS
    ),
    re.MULTILINE,
)
_BEGIN_RE = re.compile(rf"^[ \t]*klt_s({_INDEX})_begin[ \t]*\r?$", re.MULTILINE)
_PROBE_RE = re.compile(
    rf"^[ \t]*klt_s({_INDEX})_probe[ \t]+(\d+)[ \t]+(\S+)[ \t]+(-1|0|1)[ \t]*$",
    re.MULTILINE,
)


class Probe(TypedDict):
    round: int
    input: float
    predicate: bool | None


def begin_line(k: int) -> str:
    """The deck line marking that search ``k`` (in declared order) started."""
    return f"echo klt_s{k}_begin"


def probe_line(k: int) -> str:
    """Echo the same ``$&`` expansion the engine received for alter/alterparam."""
    pre = f"klt_s{k}"
    return f"echo {pre}_probe $&{pre}_round $&{pre}_x $&{pre}_f"


def parse_probes(log_text: str) -> dict[int, list[Probe]]:
    """Group complete probe records by search, preserving their observed order."""
    probes: dict[int, list[Probe]] = {}
    for match in _PROBE_RE.finditer(log_text):
        try:
            k, number = int(match[1]), int(match[2])
            value = float(match[3])
        except ValueError:
            continue
        if math.isfinite(value):
            probes.setdefault(k, []).append(
                Probe(
                    round=number,
                    input=value,
                    predicate=None if match[4] == "-1" else match[4] == "1",
                )
            )
    return probes


def state_line(k: int) -> str:
    """Qualify the vectors so their prints cannot overwrite user expressions."""
    return "print " + " ".join(f"const.klt_s{k}_{field}" for field in _STATE_FIELDS)


def parse_state(log_text: str) -> dict[int, dict[str, float]]:
    """Read only complete final records, including older unqualified prints."""
    states: dict[int, dict[str, float]] = {}
    for match in _STATE_RE.finditer(log_text):
        try:
            k = int(match["k"])
            state = {field: float(match[field]) for field in _STATE_FIELDS}
        except ValueError:
            continue
        if all(math.isfinite(value) for value in state.values()):
            states[k] = state
    return states


def search_logs(
    log_text: str,
) -> tuple[dict[int, str], dict[int, dict[str, float]], dict[int, list[Probe]]]:
    """Each search's own section of the log, with the final state and the probes
    read from that section only. A matching line in the preamble or under another
    search is not this search's record. Older logs without begin markers have no
    sections, so their records are read from the whole log."""
    parts = _BEGIN_RE.split(log_text)
    logs = {int(parts[i]): parts[i + 1] for i in range(1, len(parts), 2)}
    if not logs:
        return {}, parse_state(log_text), parse_probes(log_text)
    states, probes = {}, {}
    for k, section in logs.items():
        if (state := parse_state(section).get(k)) is not None:
            states[k] = state
        if (observed := parse_probes(section).get(k)) is not None:
            probes[k] = observed
    return logs, states, probes


def log_before_searches(measurements_spec: list[dict[str, Any]], log_text: str) -> str:
    """What the engine printed before the first search, which the deck runs last.

    Ordinary measurements are read from this part only. ngspice repeats every
    ``.meas`` card in a probe of the same analysis kind, and the final state can
    share a ``.meas`` name. The last marker wins, as in :func:`search_logs`, so
    a matching line in the preamble hides nothing."""
    if all(spec.get("search") is None for spec in measurements_spec):
        return log_text
    starts = [m.start() for m in _BEGIN_RE.finditer(log_text) if int(m[1]) == 0]
    return log_text[: starts[-1]] if starts else log_text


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
    logs, states, probes = search_logs(log_text)
    printed = [k for k in range(len(names)) if k in states]
    if len(printed) == len(names):
        return (
            f"; [search_finished] every search printed its final state "
            f"({_quoted(names, printed)}), so the signal came after the searches; "
            "earlier memory corruption is not ruled out"
        )
    begun = logs.keys() | probes.keys()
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
