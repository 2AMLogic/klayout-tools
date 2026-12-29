"""The row parser of ``klt sta``'s ``path_classes`` block (issue #11747):
the marker and bucket names the engine rows use, their validation and the
response block. The Tcl that prints the rows is in
``post_route_sta_path_classes``.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from ._sta_request_diag import extract_block as _extract_block
from .post_route_sta_path_groups import _path_group_entry, parse_path_fields

#: Issue #11747: brackets the rows :func:`_path_class_lines` emits -- one
#: ``COUNT\t<class>\t<max|min>\t<reachable>\t<timed>\t<violating>`` row per
#: class per side, ``OUTSIDE\t<side>\t<timed>\t<violating>`` and
#: ``TOTAL\t<side>\t<timed>\t<covered>\t<missed>`` per side, one
#: ``PATH\t<class>\t<max|min>\t<check_role>\t<slack_s>\t<startpoint>\t
#: <endpoint>`` row per bucket per side that timed anything (the worst-path
#: row's own columns), or a single ``ERROR\t<message>`` row when a query
#: failed.
_PATH_CLASSES_BEGIN = "===KLT_STA_PATH_CLASSES_BEGIN==="
_PATH_CLASSES_END = "===KLT_STA_PATH_CLASSES_END==="

#: The four classes in response order.
CLASSES = ("reg_to_reg", "input_to_reg", "input_to_async", "reg_to_output")

#: The complement: timed path ends in none of the four classes.
OUTSIDE = "outside_classes"

#: Every bucket in response order.
_BUCKETS = (*CLASSES, OUTSIDE)

#: Row side (the engine's ``-path_delay`` value) -> response key.
_SIDE_KEYS = {"max": "setup", "min": "hold"}

#: The parser's three maps: counts by (bucket, side), totals by side, and
#: the worst path row by (bucket, side).
_Counts = dict[tuple[str, str], list[int]]
_Totals = dict[str, list[int]]
_Worst = dict[tuple[str, str], dict[str, Any]]

#: The count rows' columns after the side: a class carries a reachable
#: count, the complement does not.
_CLASS_COLUMNS = ("reachable", "timed", "violating")
_COUNT_ROWS = {
    **dict.fromkeys(CLASSES, _CLASS_COLUMNS),
    OUTSIDE: ("timed", "violating"),
}
_TOTAL_COLUMNS = ("timed", "covered", "missed")


def _side_record(
    counts: Sequence[int | None], worst: dict[str, Any] | None
) -> dict[str, Any]:
    """One bucket's side from its count columns, ``(reachable, timed,
    violating)`` for a class and ``(timed, violating)`` for the complement
    (so only a class carries ``reachable_endpoints``); ``None`` in every
    column of an unavailable block, never a fabricated zero."""
    reachable = {"reachable_endpoints": counts[0]} if len(counts) == 3 else {}
    return {
        **reachable,
        "timed_endpoints": counts[-2],
        "violating_endpoints": counts[-1],
        "worst_path": worst,
    }


def _unavailable(reason: str) -> dict[str, Any]:
    """The block for a query that did not run to a trustworthy result: every
    count ``null``, every worst path ``null``, and the ``reason``."""
    return {
        "status": "unavailable",
        "reason": reason,
        **{
            name: {
                key: _side_record([None] * len(columns), None)
                for key in _SIDE_KEYS.values()
            }
            for name, columns in _COUNT_ROWS.items()
        },
    }


def _apply_path_row(fields: list[str], line: str, worst: _Worst) -> str | None:
    """Fold one ``PATH\t<bucket>\t<side>\t<payload>`` row into ``worst``:
    the shared timing-path payload after the bucket and side columns, one row
    per bucket per side. Returns a failure reason, else ``None``."""
    if not fields or fields[0] not in _BUCKETS:
        return f"malformed path-class record: {line!r}"
    side, row, reason = parse_path_fields(fields[1:], line, label="path-class")
    if reason is not None or side is None or row is None:
        return reason
    key = (fields[0], side)
    if key in worst:
        return f"duplicate path-class record: {line!r}"
    worst[key] = row
    return None


def _split_count_row(kind: str, fields: list[str]) -> tuple[str | None, str, list[str]]:
    """``(bucket, side, values)`` of one well-shaped count row: only
    ``COUNT`` names its class; ``TOTAL`` has no bucket (``None``)."""
    if kind == "TOTAL":
        return None, fields[0], fields[1:]
    if kind == "COUNT":
        return fields[0], fields[1], fields[2:]
    return OUTSIDE, fields[0], fields[1:]


#: Count row kind -> (its field count, the buckets it may name); the keys
#: are also the block's count row kinds.
_COUNT_SHAPES = {
    "COUNT": (5, CLASSES),
    "OUTSIDE": (3, (OUTSIDE,)),
    "TOTAL": (4, (None,)),
}


def _count_values(values: list[str]) -> list[int] | None:
    """A count row's columns as non-negative integers, or ``None`` when one
    is not: ASCII digits only (``str.isdigit`` also accepts superscripts),
    within the interpreter's integer digit limit."""
    if not all(part.isascii() and part.isdigit() for part in values):
        return None
    try:
        return [int(part) for part in values]
    except ValueError:
        return None


def _apply_count_row(
    kind: str, fields: list[str], line: str, counts: _Counts, totals: _Totals
) -> str | None:
    """Fold one ``COUNT`` / ``OUTSIDE`` / ``TOTAL`` row into ``counts`` (by
    bucket and side) or ``totals`` (by side). A row of the wrong width, or
    one naming an unknown bucket or side, is a malformed record; a repeated
    key a duplicate; a non-integer value a malformed count; more violating
    than timed endpoints an impossible one. Each is a ``reason`` string, else
    ``None``."""
    width, buckets = _COUNT_SHAPES[kind]
    if len(fields) != width:
        return f"malformed path-class record: {line!r}"
    bucket, side, values = _split_count_row(kind, fields)
    if side not in _SIDE_KEYS or bucket not in buckets:
        return f"malformed path-class record: {line!r}"
    if (side in totals) if bucket is None else ((bucket, side) in counts):
        return f"duplicate path-class record: {line!r}"
    numbers = _count_values(values)
    if numbers is None:
        columns = _TOTAL_COLUMNS if bucket is None else _COUNT_ROWS[bucket]
        return f"malformed path-class {'/'.join(columns)} count: {line!r}"
    if bucket is None:
        totals[side] = numbers
    elif numbers[-1] > numbers[-2]:
        return f"impossible path-class violating count: {line!r}"
    else:
        counts[(bucket, side)] = numbers
    return None


def _apply_row(
    line: str, counts: _Counts, totals: _Totals, worst: _Worst
) -> str | None:
    """Fold one ``COUNT`` / ``OUTSIDE`` / ``TOTAL`` / ``PATH`` row of the
    block into the three maps; return a failure reason when the row is bad
    or repeated, else ``None``. A line that is no row of this block (stray
    engine warnings) is ignored -- it can never be mistaken for a count."""
    kind, *fields = line.split("\t")
    if kind == "PATH":
        return _apply_path_row(fields, line, worst)
    if kind in _COUNT_SHAPES:
        return _apply_count_row(kind, fields, line, counts, totals)
    return None


def _sign_mismatch(
    name: str, side: str, violating: int, row: dict[str, Any] | None
) -> str | None:
    """A bucket's side counts a violating endpoint exactly when its worst
    path's unrounded slack is negative; anything else is a ``reason``."""
    if row is None or (row["slack_ns"] < 0) == (violating > 0):
        return None
    return (
        f"impossible path-class violating count: {name}/{side} counts "
        f"{violating} violating endpoints with a worst slack of "
        f"{row['slack_ns']!r} ns"
    )


def _incomplete(counts: _Counts, totals: _Totals, worst: _Worst) -> str | None:
    """Why the rows that arrived do not form a whole block, or ``None``:
    every bucket and side has one count row, both sides a total, a bucket's
    side a worst path exactly when it timed anything, and a violating count
    that agrees with that path's slack."""
    for side in _SIDE_KEYS:
        if side not in totals:
            return f"path-class records incomplete: no total for {side}"
        for name in _BUCKETS:
            if (name, side) not in counts:
                return f"path-class records incomplete: no count for {name}/{side}"
            timed = counts[(name, side)][-2]
            if ((name, side) in worst) != (timed > 0):
                return f"path-class records incomplete: {name}/{side} has " + (
                    "a worst path but no timed endpoint"
                    if timed == 0
                    else "a timed endpoint but no worst path"
                )
            violating = counts[(name, side)][-1]
            reason = _sign_mismatch(name, side, violating, worst.get((name, side)))
            if reason is not None:
                return reason
    return None


def _inconsistencies(counts: _Counts, totals: _Totals) -> list[str]:
    """Where the engine's own figures disagree: a class timing more
    endpoints than the structural walk finds reachable, or the launch queries
    and the unqualified query not timing, or not failing, the same
    endpoints."""
    reasons: list[str] = []
    for side, key in _SIDE_KEYS.items():
        for name in CLASSES:
            reachable, timed, _violating = counts[(name, side)]
            if timed > reachable:
                reasons.append(
                    f"{name}.{key}: {timed} endpoints timed exceed "
                    f"{reachable} reachable"
                )
        timed, covered, missed = totals[side]
        if missed or covered != timed:
            reasons.append(
                f"{key}: the launch queries timed {covered} endpoints and missed "
                f"{missed} of the {timed} the session timed (an endpoint is "
                "also missed when the session's path to it violates and none "
                "of theirs does)"
            )
    return reasons


def _path_class_block(stdout: str) -> dict[str, Any]:
    """``path_classes`` for one session (issue #11747): ``status`` is ``"ok"``
    when the rows parsed and agree with each other, ``"inconsistent"`` with
    a ``reason`` when they do not (:func:`_inconsistencies`) and the counts
    still reported, or ``"unavailable"`` with a ``reason`` when the block is
    absent, reports an engine error, or is malformed or incomplete -- then
    every count is ``null`` and nothing is partially reported."""
    block = _extract_block(stdout, _PATH_CLASSES_BEGIN, _PATH_CLASSES_END)
    if block is None:
        return _unavailable("path-class records absent from engine output")
    counts: _Counts = {}
    totals: _Totals = {}
    worst: _Worst = {}
    for line in block.splitlines():
        if line.startswith("ERROR\t"):
            return _unavailable(
                "engine path-class introspection failed: " + line[len("ERROR\t") :]
            )
        reason = _apply_row(line, counts, totals, worst)
        if reason is not None:
            return _unavailable(reason)
    reason = _incomplete(counts, totals, worst)
    if reason is not None:
        return _unavailable(reason)
    reasons = _inconsistencies(counts, totals)
    return {
        "status": "inconsistent" if reasons else "ok",
        "reason": "; ".join(reasons) if reasons else None,
        **{
            name: {
                key: _side_record(
                    counts[(name, side)],
                    _path_group_entry(worst[(name, side)])
                    if (name, side) in worst
                    else None,
                )
                for side, key in _SIDE_KEYS.items()
            }
            for name in _BUCKETS
        },
    }


def _path_class_corner_field(stdout: str, report_path_classes: bool) -> dict[str, Any]:
    """The ``{name: value}`` fragment ``post_route_sta`` folds into its
    per-corner fields: ``{"path_classes": ...}`` when the request set
    ``report_path_classes``, ``{}`` when it did not -- so the caller needs
    no branch of its own and an unrequested corner's fields stay
    byte-identical."""
    if not report_path_classes:
        return {}
    return {"path_classes": _path_class_block(stdout)}
