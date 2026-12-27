"""Disclosed foundry-cell DRC exceptions for T1 item 3 (issue #4530).

``docs/design-evidence-tiers.md`` item 3 lets a ``klt drc`` report that is
not ``clean`` still back the item when every violation sits inside an
unmodified stock foundry cell, under three conditions: the violations
reproduce on the bare cell, the exception is pinned to the cell by content
hash with named rules and counts, and the claim discloses it.

A manifest evidence entry opts in with ``foundry_cell_exceptions``, a list of::

    {"cell": str, "cell_hash": "sha256:...", "rules": {rule_id: count},
     "bare_cell_report": path, "bare_cell_layout": path, "layout": path?,
     "instances": int?}

``rules`` are the cell-alone counts, whatever the block places. A record
covers one placement of its cell, so a block that places the cell N times
lists N identical records -- or, since issue #11091, one record with
``instances``: a positive integer that must equal the number of placements
the block layout holds, arrays expanded and multiplied through the
hierarchy, counted under the envelope's ``top`` when it has one (a ``klt
drc --top`` run) and under every top cell otherwise. The coverage sum is
then ``sum(rules x instances)``. Each such record is compared with the
layout on its own, so repeating a cell never lets a combined count pass
what each record fails to state; a disagreement lapses as
``instance_count_mismatch``. A record without ``instances`` grades as
before and covers one placement.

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
from collections.abc import Mapping
from typing import Any, cast

from ._c_stdout import read_layout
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
LAPSE_INSTANCE_COUNT_MISMATCH = "instance_count_mismatch"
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
            and _valid_instances(item)
        ):
            return None
        out.append(dict(item))
    return out


def _valid_instances(item: dict[str, Any]) -> bool:
    """``instances`` is optional; present, it is a positive integer. ``bool``
    is refused by type, as ``True`` would otherwise read as ``1``."""
    return "instances" not in item or (
        type(item["instances"]) is int and item["instances"] > 0
    )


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


def _array_size(inst: Any) -> int:
    array = inst.cell_inst
    return array.na * array.nb if array.is_regular_array() else 1


def _multiplicities(layout: Any, top: int) -> dict[int, int] | None:
    """How many times each cell beneath ``top`` is placed there (``top``
    itself once), arrays expanded and carried through the hierarchy; or
    ``None`` when the hierarchy is cyclic and cannot be counted."""
    reachable = {top, *layout.cell(top).called_cells()}
    edges: dict[int, dict[int, int]] = {}
    parents = dict.fromkeys(reachable, 0)
    for index in reachable:
        children: dict[int, int] = {}
        for inst in layout.cell(index).each_inst():
            child = inst.cell_index
            if child in reachable:
                children[child] = children.get(child, 0) + _array_size(inst)
        edges[index] = children
        for child in children:
            parents[child] += 1
    count = dict.fromkeys(reachable, 0)
    count[top] = 1
    ready = [index for index in reachable if not parents[index]]
    while ready:
        index = ready.pop()
        for child, placed in edges[index].items():
            count[child] += count[index] * placed
            parents[child] -= 1
            if not parents[child]:
                ready.append(child)
    return None if any(parents.values()) else count


def _placement_count(path: str | None, cell: str, top: Any) -> int | None:
    """Placements of ``cell`` in the layout at ``path`` (issue #11091), or
    ``None`` when they cannot be counted: an unreadable stream, a ``top``
    that is not the name of a cell the stream holds, or a cyclic hierarchy.

    ``top`` is the DRC envelope's own: a ``klt drc --top`` run checked that
    cell and its descendants, so only placements beneath it count; without
    one the run covered every top cell. A cell the stream does not hold, or
    that is not beneath the scope, has ``0`` placements."""
    if not path or not os.path.isfile(path):
        return None
    try:
        import klayout.db as kdb

        layout = kdb.Layout()
        read_layout(layout, path)
        if top is None:
            tops = [c.cell_index() for c in layout.top_cells()]
        elif isinstance(top, str) and (scope := layout.cell(top)) is not None:
            tops = [scope.cell_index()]
        else:
            return None
        target = layout.cell(cell)
        total = 0
        for index in tops:
            counted = _multiplicities(layout, index)
            if counted is None:
                return None
            total += counted.get(target.cell_index(), 0) if target is not None else 0
        return total
    except Exception:
        return None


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
    if (
        "instances" in exc
        and _placement_count(layout, exc["cell"], envelope.get("top"))
        != exc["instances"]
    ):
        lapses.append(LAPSE_INSTANCE_COUNT_MISMATCH)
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


def _covered(exceptions: list[dict[str, Any]]) -> Counter[str]:
    """The block's expected ``rule_counts``: every record's ``rules``, times
    its ``instances`` when it declares them (issue #11091)."""
    covered: Counter[str] = Counter()
    for exc in exceptions:
        placed = exc.get("instances", 1)
        covered.update({rule: count * placed for rule, count in exc["rules"].items()})
    return covered


def _cited(exceptions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The applied exceptions as item 3's citation carries them. A record's
    ``instances`` is carried only when declared, so a manifest without the
    field cites exactly as before (issue #11091)."""
    return [
        {k: exc[k] for k in ("cell", "cell_hash", "rules", "bare_cell_report")}
        | ({"instances": exc["instances"]} if "instances" in exc else {})
        for exc in exceptions
    ]


def evaluate(
    envelope: dict[str, Any], exceptions: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]] | None, list[str]]:
    """Grade a ``klt drc`` ``violations`` envelope against ``exceptions``.

    Returns ``(applied, [])`` when every violation is covered, else
    ``(None, lapse_tokens)`` -- the exception lapses.

    Each record covers its ``rules`` once, or ``instances`` times when it
    declares that (issue #11091); the block's counts must equal the sum.
    A record that declares ``instances`` is compared with the block
    layout's own placement count record by record, never in sum.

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
    if dict(_covered(exceptions)) != envelope.get("rule_counts"):
        lapses.append(LAPSE_COUNT_MISMATCH)
    if envelope.get("violations_truncated"):
        lapses.append(LAPSE_TRUNCATED_REPORT)
    elif _unaccounted(envelope, exceptions):
        lapses.append(LAPSE_OUTSIDE_CELL)
    if lapses:
        return None, sorted(set(lapses))
    return _cited(exceptions), []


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
    marker)`` pair each, and a cell named by several records (issue #11091)
    brings its bare markers once, not once per record. A block layout or
    bare-cell report that cannot be read accounts for nothing, so the
    exception still lapses."""
    unaccounted, groups = _outside_cells(envelope, exceptions)
    if not groups:
        return unaccounted
    blocks: dict[str, str | None] = {}
    bare: dict[str, Counter[_Marker]] = {}
    for exc in exceptions:
        blocks.setdefault(exc["cell"], _block_layout(envelope, exc))
        bare[exc["cell"]] = bare.get(exc["cell"], Counter()) | _bare_markers(exc)
    witnesses: Counter[tuple[Any, ...]] = Counter()
    for path in dict.fromkeys(blocks.values()):
        layout = _read_layout(path)
        if layout is None:
            continue
        here = {cell: bare[cell] for cell, block in blocks.items() if block == path}
        for cell_name, rule, box in groups:
            top_cell = layout.cell(cell_name) if isinstance(cell_name, str) else None
            if top_cell is not None:
                witnesses[(cell_name, rule, box)] += _witnesses(
                    top_cell, here, (rule, box)
                )
    return unaccounted + [
        violation
        for key, group in groups.items()
        if witnesses[key] < len(group)
        for violation in group
    ]


def disclosed_exception_text(exception: Mapping[str, Any]) -> str:
    """One applied exception as ``--format text`` lists it: the cell (``CELL
    xN`` when it declares ``instances``, issue #11091), its hash, then each
    rule id with its count -- or, on a redacting manifest's citation (issue
    #11001), only how many rules it names."""
    cell = exception["cell"]
    if "instances" in exception:
        cell += f" x{exception['instances']}"
    rules = exception.get("rules")
    if rules is None:
        listed = f"{exception['rule_count']} rules (redacted)"
    else:
        listed = ", ".join(f"{rule}={count}" for rule, count in rules.items())
    return f"{cell} ({exception['cell_hash']}): {listed}"
