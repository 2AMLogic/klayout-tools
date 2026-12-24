"""Disclosed foundry-cell DRC exceptions for T1 item 3 (issue #4530).

``docs/design-evidence-tiers.md`` item 3 lets a ``klt drc`` report that is
not ``clean`` still back the item when every violation sits inside an
unmodified stock foundry cell, under three conditions: the violations
reproduce on the bare cell, the exception is pinned to the cell by content
hash with named rules and counts, and the claim discloses it.

A manifest evidence entry opts in with ``foundry_cell_exceptions``, a list of::

    {"cell": str, "cell_hash": "sha256:...", "rules": {rule_id: count},
     "bare_cell_report": path, "bare_cell_layout": path, "layout": path?}

Attribution: ``klt drc`` attributes a violation to a cell
(``source_cell``) on engines with per-instance attribution -- the curated
engine, and (issue #5661) the RDB ``klayout`` engine, whose markers now
carry the containing instance. Grading compares the block's per-rule
counts to the summed exception counts and, for every violation that does
carry a ``source_cell``, requires it to be an excepted cell or lie beneath
one (i.e. an excepted cell appears in its ``source_path``); a violation
without a ``source_cell`` (e.g. top-level geometry) is graded by counts
alone. Paths resolve against the working directory, like every other
evidence path.

On the ``klayout`` engine ``source_cell`` only says where a marker landed:
it names the innermost containing instance whether or not that instance
drew anything the rule measures, so an overlapping instance (a via over a
pin) can take a stock cell's own marker. A marker filed under no excepted
cell is therefore still covered when a marker of an exception's
``bare_cell_report`` lands exactly on it through a placement of the
excepted cell in the block layout (:func:`_unaccounted`, issue #11092) --
each bare-cell marker accounting for at most one block marker per
placement.

A report capped by ``--max-violations`` (``violations_truncated: true``,
issue #4464) serializes only its first N violations, so the retained rows
cannot prove that no dropped marker sits outside an excepted cell. Such a
report lapses as ``violations_truncated`` (issue #8225) instead of being
graded on the visible rows; re-run ``klt drc`` without the cap, or with
``N`` at least ``violation_count``, for the evidence report.
"""

from __future__ import annotations

import json
import os
from collections import Counter
from typing import Any, cast

from ._layout import load_layout
from ._provenance import cell_geometry_digest, sha256_file

#: Failure tokens, listed in ``failure_detail.foundry_cell_exceptions.lapsed``.
LAPSE_LAYOUT_UNREADABLE = "layout_unreadable"
LAPSE_CELL_HASH_MISMATCH = "cell_hash_mismatch"
LAPSE_BARE_LAYOUT_HASH_MISMATCH = "bare_cell_layout_hash_mismatch"
LAPSE_BARE_REPORT_UNREADABLE = "bare_cell_report_unreadable"
LAPSE_BARE_REPORT_STALE = "bare_cell_report_stale"
LAPSE_BARE_COUNT_MISMATCH = "bare_cell_counts_differ"
LAPSE_COUNT_MISMATCH = "block_counts_differ"
LAPSE_OUTSIDE_CELL = "violation_outside_excepted_cell"
LAPSE_TRUNCATED_REPORT = "violations_truncated"

#: A marker's identity: ``(rule, (left, bottom, right, top))`` in database
#: units of the cell it was reported under.
_Marker = tuple[str, tuple[int, int, int, int]]


def normalize_exceptions(raw: Any) -> list[dict[str, Any]] | None:
    """Validate the manifest's ``foundry_cell_exceptions`` value.

    ``[]`` when absent; ``None`` (a malformed entry) when present but not a
    list of well-formed records, so an opt-in never fails open."""
    if raw is None:
        return []
    if not isinstance(raw, list) or not raw:
        return None
    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            return None
        rules = item.get("rules")
        if not (
            isinstance(item.get("cell"), str)
            and isinstance(item.get("cell_hash"), str)
            and isinstance(item.get("bare_cell_report"), str)
            and isinstance(item.get("bare_cell_layout"), str)
            and isinstance(rules, dict)
            and rules
            and all(
                isinstance(k, str) and type(v) is int and v > 0
                for k, v in rules.items()
            )
            and isinstance(item.get("layout", ""), str)
        ):
            return None
        out.append(dict(item))
    return out


def _read_json(path: str) -> Any:
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return None


def _block_layout(envelope: dict[str, Any], exc: dict[str, Any]) -> str | None:
    if exc.get("layout"):
        return str(exc["layout"])
    file = envelope.get("file")
    if isinstance(file, dict):
        file = file.get("path")
    return file if isinstance(file, str) else None


def _input_content_hash(report: dict[str, Any]) -> tuple[bool, str | None]:
    """``(readable, content_hash)`` from a report's optional ``provenance``
    block (issue #9569). An absent or empty ``provenance`` / ``provenance.input``
    reads as absent: ``(True, None)``. A non-empty one that is not an object,
    or a ``content_hash`` that is neither a string nor ``null``, is a report
    that cannot be read: ``(False, None)``."""
    provenance = report.get("provenance") or {}
    if not isinstance(provenance, dict):
        return False, None
    input_block = provenance.get("input") or {}
    if not isinstance(input_block, dict):
        return False, None
    content_hash = input_block.get("content_hash")
    if content_hash is not None and not isinstance(content_hash, str):
        return False, None
    return True, content_hash


def _check_one(envelope: dict[str, Any], exc: dict[str, Any]) -> list[str]:
    lapses: list[str] = []
    layout = _block_layout(envelope, exc)
    if cell_geometry_digest(layout, exc["cell"]) != exc["cell_hash"]:
        lapses.append(
            LAPSE_LAYOUT_UNREADABLE
            if not layout or not os.path.isfile(layout)
            else LAPSE_CELL_HASH_MISMATCH
        )
    if cell_geometry_digest(exc["bare_cell_layout"], exc["cell"]) != exc["cell_hash"]:
        lapses.append(LAPSE_BARE_LAYOUT_HASH_MISMATCH)
    bare = _read_json(exc["bare_cell_report"])
    if not isinstance(bare, dict) or bare.get("status") != "violations":
        lapses.append(LAPSE_BARE_REPORT_UNREADABLE)
        return lapses
    readable, input_hash = _input_content_hash(bare)
    if not readable:
        lapses.append(LAPSE_BARE_REPORT_UNREADABLE)
        return lapses
    actual = sha256_file(exc["bare_cell_layout"])
    if input_hash is None or actual is None or input_hash.split(":")[-1] != actual:
        lapses.append(LAPSE_BARE_REPORT_STALE)
    if bare.get("rule_counts") != exc["rules"]:
        lapses.append(LAPSE_BARE_COUNT_MISMATCH)
    return lapses


def evaluate(
    envelope: dict[str, Any], exceptions: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]] | None, list[str]]:
    """Grade a ``klt drc`` ``violations`` envelope against ``exceptions``.

    Returns ``(applied, [])`` when every violation is covered, else
    ``(None, lapse_tokens)`` -- the exception lapses.

    A violation that carries a ``source_cell`` must be an excepted cell or
    lie beneath one, or -- the ``klayout`` engine files a marker under
    whichever instance contains it, drew that instance anything or not --
    be accounted for by a bare-cell marker of an excepted cell through a
    placement of that cell in the block layout (:func:`_unaccounted`).

    A report carrying ``violations_truncated`` lapses as such without
    grading the outside-cell question: only the first N violations are
    serialized, so a retained row inside an excepted cell says nothing
    about the dropped ones. Re-run ``klt drc`` without ``--max-violations``
    (or with ``N >= violation_count``) for the evidence report."""
    lapses: list[str] = []
    for exc in exceptions:
        lapses.extend(_check_one(envelope, exc))
    covered: Counter[str] = Counter()
    for exc in exceptions:
        covered.update(exc["rules"])
    if dict(covered) != envelope.get("rule_counts"):
        lapses.append(LAPSE_COUNT_MISMATCH)
    if envelope.get("violations_truncated"):
        lapses.append(LAPSE_TRUNCATED_REPORT)
    elif _unaccounted(envelope, exceptions):
        lapses.append(LAPSE_OUTSIDE_CELL)
    if lapses:
        return None, sorted(set(lapses))
    return [
        {k: exc[k] for k in ("cell", "cell_hash", "rules", "bare_cell_report")}
        for exc in exceptions
    ], []


def _bbox(bbox: Any) -> tuple[int, int, int, int] | None:
    """A violation's ``bbox`` corners, or ``None`` when they are not four
    integers or are the ``klayout`` engine's all-zero location-unknown
    sentinel, which places a marker nowhere in particular."""
    if not isinstance(bbox, dict):
        return None
    corners = tuple(bbox.get(key) for key in ("left", "bottom", "right", "top"))
    if any(type(c) is not int for c in corners) or not any(corners):
        return None
    return cast(tuple[int, int, int, int], corners)


def _chain(violation: Any) -> set[Any] | None:
    """The cell names a violation's ``source_cell``/``source_path`` name, or
    ``None`` when it carries no ``source_cell`` and is graded by counts alone."""
    if not isinstance(violation, dict) or violation.get("source_cell") is None:
        return None
    path = violation.get("source_path")
    if not isinstance(path, list):
        return {violation["source_cell"]}
    return {
        violation["source_cell"],
        *(cell for cell in path if isinstance(cell, str)),
    }


def _bare_markers(exc: dict[str, Any]) -> Counter[_Marker]:
    """How many markers of ``exc``'s ``bare_cell_report`` sit at each
    ``(rule, bbox)``, in the excepted cell's own frame.

    Only a marker the bare report names under the excepted cell is in that
    frame, so any other accounts for nothing. ``{}`` when the report cannot
    be read as a ``violations`` report, which then accounts for nothing
    either and leaves the exception lapsed."""
    bare = _read_json(exc["bare_cell_report"])
    if not isinstance(bare, dict) or bare.get("status") != "violations":
        return Counter()
    counts: Counter[_Marker] = Counter()
    for violation in bare.get("violations") or []:
        if not isinstance(violation, dict) or violation.get("cell") != exc["cell"]:
            continue
        rule, box = violation.get("rule"), _bbox(violation.get("bbox"))
        if isinstance(rule, str) and box is not None:
            counts[(rule, box)] += 1
    return counts


def _read_layout(path: str | None) -> Any | None:
    """The layout at ``path``, or ``None`` when it cannot be read."""
    if not path or not os.path.isfile(path):
        return None
    try:
        return load_layout(path, RuntimeError)
    except RuntimeError:
        return None


def _corners(box: Any) -> tuple[int, int, int, int]:
    return box.left, box.bottom, box.right, box.top


def _witnesses(
    top_cell: Any, bare: dict[str, Counter[_Marker]], marker: _Marker
) -> int:
    """How many ``(placement, bare marker)`` pairs put a bare-cell marker
    exactly on the block marker ``marker``, which is in ``top_cell``'s
    coordinates.

    ``bare`` maps each excepted cell to its bare-cell markers. A placement
    is an instance of one of those cells anywhere below ``top_cell``, each
    element of an array on its own; only placements whose bbox touches the
    block marker are visited. Placements of one cell at one transformation
    draw the same shapes and count once, and a bare marker reported twice
    counts twice."""
    import klayout.db as kdb

    rule, box = marker
    seen: set[tuple[str, str]] = set()
    count = 0
    it = top_cell.begin_instances_rec_touching(kdb.Box(*box))
    while not it.at_end():
        name = it.inst_cell().name
        trans = it.trans() * it.inst_trans()
        placed = (name, trans.to_s())
        if name in bare and placed not in seen:
            seen.add(placed)
            moved = trans.inverted() * kdb.Box(*box)
            count += bare[name].get((rule, _corners(moved)), 0)
        it.next()
    return count


def _outside_cells(
    envelope: dict[str, Any], exceptions: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], dict[tuple[Any, ...], list[dict[str, Any]]]]:
    """The violations that carry a ``source_cell`` naming no excepted cell:
    those with no usable location, and the rest grouped by report cell, rule
    and bbox -- identical markers, which have the same bare-cell markers to
    account for them."""
    cells = {exc["cell"] for exc in exceptions}
    unusable: list[dict[str, Any]] = []
    groups: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
    for violation in envelope.get("violations") or []:
        chain = _chain(violation)
        if chain is None or not chain.isdisjoint(cells):
            continue
        rule, box = violation.get("rule"), _bbox(violation.get("bbox"))
        if isinstance(rule, str) and box is not None:
            groups.setdefault((violation.get("cell"), rule, box), []).append(violation)
        else:
            unusable.append(violation)
    return unusable, groups


def _unaccounted(
    envelope: dict[str, Any], exceptions: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """The violations that carry a ``source_cell`` naming no excepted cell
    and that no bare-cell marker accounts for (issue #11092).

    ``klt drc --engine klayout`` files a marker under the innermost instance
    whose bbox contains it, whether or not that instance drew anything the
    rule measures, so an overlapping instance can take a stock cell's own
    marker. Such a marker is accounted for by a marker of an exception's
    ``bare_cell_report`` -- same rule, reported under the excepted cell --
    that lands exactly on it through a placement of the excepted cell in
    the block layout named by the exception's ``layout``. Containment in
    that placement's bbox is not enough: a violation drawn over the cell
    does not match. Identical block markers need one ``(placement, bare
    marker)`` pair each. A block layout or bare-cell report that cannot be
    read accounts for nothing, so the exception still lapses."""
    unaccounted, groups = _outside_cells(envelope, exceptions)
    paths = dict.fromkeys(_block_layout(envelope, exc) for exc in exceptions)
    witnesses: Counter[tuple[Any, ...]] = Counter()
    for path in paths if groups else ():
        layout = _read_layout(path)
        if layout is None:
            continue
        bare: dict[str, Counter[_Marker]] = {}
        for exc in exceptions:
            if _block_layout(envelope, exc) == path:
                bare[exc["cell"]] = bare.get(exc["cell"], Counter()) + _bare_markers(
                    exc
                )
        for cell_name, rule, box in groups:
            top_cell = layout.cell(cell_name) if isinstance(cell_name, str) else None
            if top_cell is not None:
                witnesses[(cell_name, rule, box)] += _witnesses(
                    top_cell, bare, (rule, box)
                )
    return unaccounted + [
        violation
        for key, group in groups.items()
        if witnesses[key] < len(group)
        for violation in group
    ]
