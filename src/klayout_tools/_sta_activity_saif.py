"""SAIF reader for ``klt sta``'s activity file (issue #12032)."""

from __future__ import annotations

import re
from collections.abc import Iterator
from math import isclose
from typing import Any

from ._sta_activity_common import (
    ActivityFileError,
    FileActivity,
    canonical_name,
    flat_signals,
    scope_missing,
    timescale_ns,
)

_SAIF_TOKEN_RE = re.compile(
    r"(?P<skip>\s+|//[^\n]*|/\*.*?\*/)"
    r"|(?P<string>\"(?:\\.|[^\"\\])*\")"
    r"|(?P<paren>[()])"
    r"|(?P<atom>(?:\\.|[^\s()\"\\])+)",
    re.DOTALL,
)


#: An entry's times in each state, which together cannot exceed ``DURATION``.
_STATE_TIMES = ("T0", "T1", "TX", "TZ", "TB")


def _saif_tree(text: str) -> list[Any]:
    """The nested lists of one S-expression document."""
    stack: list[list[Any]] = [[]]
    position = 0
    for match in _SAIF_TOKEN_RE.finditer(text):
        if match.start() != position:
            break
        position = match.end()
        kind, value = match.lastgroup, match[0]
        if kind == "paren" and value == "(":
            node: list[Any] = []
            stack[-1].append(node)
            stack.append(node)
        elif kind == "paren":
            if len(stack) == 1:
                raise ActivityFileError("unbalanced ')'")
            stack.pop()
        elif kind == "string":
            stack[-1].append(value[1:-1])
        elif kind == "atom":
            stack[-1].append(value)
    if position != len(text) or len(stack) != 1:
        raise ActivityFileError("unbalanced parentheses or quotes (truncated?)")
    return stack[0]


def _head(node: Any) -> str:
    return node[0] if isinstance(node, list) and node and type(node[0]) is str else ""


def _number(value: Any, what: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = -1.0
    if not 0 <= number < float("inf"):
        raise ActivityFileError(f"{what} is not a non-negative number: {value!r}")
    return number


def _saif_instances(
    roots: list[Any], divider: str
) -> Iterator[tuple[tuple[str, ...], list[Any]]]:
    """Every ``(INSTANCE ...)`` with its full path, in document order."""
    split = re.compile(rf"(?<!\\){re.escape(divider)}")
    stack: list[tuple[tuple[str, ...], list[Any]]] = [
        ((), node) for node in reversed(roots) if _head(node) == "INSTANCE"
    ]
    while stack:
        parent, node = stack.pop()
        atoms: list[str] = []
        for item in node[1:]:
            if type(item) is not str:
                break
            atoms.append(item)
        if not atoms:
            raise ActivityFileError("'(INSTANCE' without a name")
        # `(INSTANCE "cell" name ...)`: the instance name is the last atom.
        parts = tuple(canonical_name(p) for p in split.split(atoms[-1]) if p)
        path = parent + parts
        yield path, node
        stack += [(path, c) for c in reversed(node) if _head(c) == "INSTANCE"]


def _saif_entry(entry: Any, duration: float) -> tuple[float, float] | None:
    """``(toggle count, duty)`` of one net/port entry; ``None`` when the signal
    was never 0 or 1."""
    fields = {
        item[0]: item[1]
        for item in entry[1:]
        if isinstance(item, list) and len(item) == 2 and type(item[0]) is str
    }
    if "TC" not in fields or "T1" not in fields:
        raise ActivityFileError(f"entry {entry[0]!r} has no 'T1' and 'TC'")
    toggles = _number(fields["TC"], "TC")
    times = {key: _number(fields[key], key) for key in _STATE_TIMES if key in fields}
    dwell = sum(times.values())
    if dwell > duration * (1 + 1e-6):
        raise ActivityFileError(
            f"entry {entry[0]!r}: {'+'.join(times)} exceeds DURATION"
        )
    high = times["T1"]
    # Fractional state times can sum to slightly less than an equal duration.
    remaining = 0.0 if isclose(dwell, duration, rel_tol=1e-15) else duration - dwell
    low = times.get("T0", max(0.0, remaining))
    if toggles == 0 and high == 0 and low == 0:
        return None
    return toggles, min(high / duration, 1.0)


def _saif_entries(node: list[Any]) -> Iterator[list[Any]]:
    """The net and port entries of one instance's own ``NET``/``PORT`` lists."""
    for section in node[1:]:
        if _head(section) not in ("NET", "PORT"):
            continue
        for entry in section[1:]:
            if not _head(entry):
                raise ActivityFileError("malformed NET/PORT entry")
            yield entry


def _saif_records(
    roots: list[Any],
    divider: str,
    scope: tuple[str, ...],
    duration: float,
    seen: dict[tuple[str, ...], None],
) -> Iterator[tuple[str, tuple[float, float] | None]]:
    """``(name below scope, (toggle count, duty) or None)`` of every entry at
    or below ``scope``; every instance path walked is added to ``seen``."""
    for path, node in _saif_instances(roots, divider):
        seen[path] = None
        if path[: len(scope)] != scope:
            continue
        for entry in _saif_entries(node):
            name = "/".join([*path[len(scope) :], canonical_name(entry[0])])
            yield name, _saif_entry(entry, duration)


def read_saif(text: str, scope: tuple[str, ...], clock: str) -> FileActivity:
    """Read a SAIF's signals under ``scope``; ``clock`` names the clock signal."""
    tree = _saif_tree(text)
    if len(tree) != 1 or _head(tree[0]) != "SAIFILE":
        raise ActivityFileError("not a SAIF file (no '(SAIFILE ...)')")
    header = {_head(node): node[1:] for node in tree[0][1:]}
    duration = _number((header.get("DURATION") or [None])[0], "DURATION")
    step_ns = timescale_ns(" ".join(map(str, header.get("TIMESCALE") or ["?"])))
    if duration <= 0:
        raise ActivityFileError("the file records no simulated time")
    divider = str((header.get("DIVIDER") or ["/"])[0])
    seen: dict[tuple[str, ...], None] = {}
    counts = flat_signals(_saif_records(tree[0][1:], divider, scope, duration, seen))
    if scope not in seen:
        raise ActivityFileError(scope_missing(scope, seen))
    duration_ns = duration * step_ns
    clock_toggles = counts[clock][0] if clock in counts else 0.0
    return FileActivity(
        format="saif",
        duration_ns=duration_ns,
        signals={
            name: (toggles / duration_ns, duty)
            for name, (toggles, duty) in counts.items()
        },
        clock_period_ns=(
            2 * duration_ns / clock_toggles if clock_toggles >= 2 else None
        ),
        clock_toggles=int(clock_toggles),
    )
