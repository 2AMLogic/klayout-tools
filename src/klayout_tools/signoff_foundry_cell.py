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
import shutil
import tempfile
from collections import Counter, defaultdict
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from . import signoff_foundry_markers as markers
from ._c_stdout import read_layout
from ._layout import load_layout
from ._provenance import cell_geometry_digest, sha256_file

if TYPE_CHECKING:
    import klayout.db as kdb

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

#: Lapses under which bare markers cannot be compared with the block's: either
#: side's cell is not the pinned one (which also fixes the database unit), or
#: the bare report cannot be credited to it.
_UNCOMPARABLE = frozenset(
    {
        LAPSE_CELL_HASH_MISMATCH,
        LAPSE_BARE_LAYOUT_HASH_MISMATCH,
        LAPSE_BARE_REPORT_UNREADABLE,
        LAPSE_BARE_REPORT_STALE,
    }
)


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


def _read_bare_report(path: str) -> dict[str, Any] | None:
    try:
        with open(path, encoding="utf-8") as handle:
            bare = json.load(handle)
    except (OSError, ValueError):
        return None
    if not isinstance(bare, dict) or bare.get("status") != "violations":
        return None
    rows = bare.get("violations", [])
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        return None
    return bare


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


def _check_one(
    envelope: dict[str, Any], exc: dict[str, Any], bare: dict[str, Any] | None
) -> list[str]:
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
    if bare is None:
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
) -> tuple[list[dict[str, Any]] | None, dict[str, Any] | None]:
    """Grade a ``klt drc`` ``violations`` envelope against ``exceptions``.

    Returns ``(applied, None)`` when every violation is covered, else
    ``(None, lapse)`` -- the exception lapses, and ``lapse`` is item 3's
    ``detail.foundry_cell_exceptions``: ``{"applied": False, "lapsed":
    [token, ...]}``.

    Each record covers its ``rules`` once, or ``instances`` times when it
    declares that (issue #11091); the block's counts must equal the sum.
    A record that declares ``instances`` is compared with the block
    layout's own placement count record by record, never in sum.

    A violation that carries a ``source_cell`` must be an excepted cell or
    lie beneath one, or -- the ``klayout`` engine files a marker under
    whichever instance contains it, drew that instance anything or not --
    be accounted for by a bare-cell marker of an excepted cell through a
    placement of that cell in the block layout (:func:`_unaccounted`).

    A ``violation_outside_excepted_cell`` lapse also carries
    ``unaccounted_rule_counts`` (issue #12360): how many block markers per
    rule are neither attributed to an excepted cell nor matched. The key is
    left out when the count could not be complete, or when a record's markers
    cannot be compared with the block's (:data:`_UNCOMPARABLE`).

    A report carrying ``violations_truncated`` lapses as such without
    grading the outside-cell question: only the first N violations are
    serialized, so a retained row inside an excepted cell says nothing
    about the dropped ones. Re-run ``klt drc`` without ``--max-violations``
    (or with ``N >= violation_count``) for the evidence report."""
    lapses: list[str] = []
    counted: dict[str, Any] = {}
    reports = {
        path: _read_bare_report(path)
        for path in {exc["bare_cell_report"] for exc in exceptions}
    }
    for exc in exceptions:
        lapses.extend(_check_one(envelope, exc, reports[exc["bare_cell_report"]]))
    if dict(_covered(exceptions)) != envelope.get("rule_counts"):
        lapses.append(LAPSE_COUNT_MISMATCH)
    if envelope.get("violations_truncated"):
        lapses.append(LAPSE_TRUNCATED_REPORT)
    elif (unaccounted := _unaccounted(envelope, exceptions, reports)) is not None:
        lapses.append(LAPSE_OUTSIDE_CELL)
        if unaccounted and _UNCOMPARABLE.isdisjoint(lapses):
            counted["unaccounted_rule_counts"] = unaccounted
    if lapses:
        return None, {"applied": False, "lapsed": sorted(set(lapses)), **counted}
    return _cited(exceptions), None


def _verified_block(
    paths: set[str], expected: str
) -> tuple[kdb.Layout | None, set[str]]:
    """Decode the same bytes we hashed. Byte-identical copies share one layout."""
    layout = None
    verified = set()
    with tempfile.TemporaryDirectory(prefix="klt-signoff-") as directory:
        snapshot = os.path.join(directory, "block")
        for path in paths:
            try:
                candidate = (
                    path if layout is not None else shutil.copyfile(path, snapshot)
                )
                if sha256_file(candidate) != expected:
                    continue
                if layout is None:
                    layout = load_layout(candidate, RuntimeError)
                verified.add(path)
            except (OSError, RuntimeError):
                continue
    return layout, verified


def _bare_evidence(
    envelope: dict[str, Any],
    exceptions: list[dict[str, Any]],
    reports: dict[str, dict[str, Any] | None],
    verified: set[str],
) -> tuple[dict[str, Counter[markers.Marker]], bool]:
    """Each excepted cell's bare markers, from the records whose block layout
    verified; and whether every record supplied its marker rows in full (none
    capped, waived or short of the declared totals), each one placeable, so
    that a count of unmatched block markers is complete."""
    bare: dict[str, Counter[markers.Marker]] = defaultdict(Counter)
    complete = True
    for exc in exceptions:
        report = reports[exc["bare_cell_report"]]
        if report is None or _block_layout(envelope, exc) not in verified:
            complete = False
            continue
        cell = exc["cell"]
        rows = report.get("violations", [])
        placeable, every_row = markers.bare_markers(rows, cell)
        bare[cell] |= placeable
        omitted = report.get("violations_truncated") or report.get("waived_count")
        if omitted or not (rows and every_row and markers.serialized_in_full(report)):
            complete = False
    return bare, complete


def _unaccounted(
    envelope: dict[str, Any],
    exceptions: list[dict[str, Any]],
    reports: dict[str, dict[str, Any] | None],
) -> dict[str, int] | None:
    """The attributed block markers that lack a matching placement.

    ``None`` when there are none. Otherwise their count per rule, or ``{}``
    when no complete count is possible: a block row is invalid, the block rows
    fall short of the declared totals, the layout lacks a report cell, or some
    record has no verified block layout or no readable, complete bare report
    whose marker rows can all be placed. Whether the two sides are comparable
    at all is :func:`evaluate`'s to decide, which withholds the count if not."""
    outside = markers.outside_markers(
        envelope.get("violations", []), {exc["cell"] for exc in exceptions}
    )
    if outside is None:
        return {}
    if not outside:
        return None

    _, expected = _input_content_hash(envelope)
    if not expected:
        return {}
    paths = {
        path
        for exc in exceptions
        if (path := _block_layout(envelope, exc)) and os.path.isfile(path)
    }
    try:
        layout, verified = _verified_block(paths, expected.removeprefix("sha256:"))
    except OSError:
        return {}
    if layout is None:
        return {}
    bare, complete = _bare_evidence(envelope, exceptions, reports, verified)
    counts = markers.unaccounted_rule_counts(layout, outside, bare)
    if counts is None:
        return {}
    if not counts:
        return None
    complete = complete and markers.serialized_in_full(envelope)
    return dict(sorted(counts.items())) if complete else {}


def drop_unrecorded_unaccounted_rules(
    committed: Mapping[str, Any], fresh: dict[str, Any]
) -> dict[str, Any]:
    """``fresh`` without each lapse's per-rule tally, full or redacted, that
    its matching ``committed`` row does not carry, so a tier report rendered
    before the key existed still reads ``match`` under ``--check`` (issue
    #12360). A committed tally is compared like any other field.

    Rows are matched by position, as the diff matches them; a fleet report has
    no ``items`` and is returned unchanged."""
    rows, old_rows = fresh.get("items"), committed.get("items")
    if not isinstance(rows, list) or not isinstance(old_rows, list):
        return fresh
    kept = list(rows)
    for index, (row, old) in enumerate(zip(rows, old_rows, strict=False)):
        detail = row.get("detail") or {}
        lapse = detail.get("foundry_cell_exceptions")
        if not isinstance(lapse, dict):
            continue
        recorded = old
        for key in ("detail", "foundry_cell_exceptions"):
            recorded = recorded.get(key) if isinstance(recorded, Mapping) else None
        recorded = recorded if isinstance(recorded, Mapping) else {}
        rest = {
            key: value
            for key, value in lapse.items()
            if key in recorded or not key.startswith("unaccounted_rule_count")
        }
        kept[index] = {**row, "detail": {**detail, "foundry_cell_exceptions": rest}}
    return {**fresh, "items": kept}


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
