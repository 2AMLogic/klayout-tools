"""Parsing for ``klt place-and-route --eco`` (issue #11364): the repair
session's captured stdout, the two guide files it writes, and the response
blocks built from them, the two antenna checks among them.

A measurement whose marker block is absent is ``"not_run"`` and carries
``null`` counts -- never ``0``. Route guides are compared per net as the set
of GCells each covers, so a net the engine re-emits with its boxes reordered,
split or duplicated -- which an incremental session does to most nets it
touches -- is not reported as changed unless its coverage moved.
"""

from __future__ import annotations

import re
from bisect import bisect_left
from typing import Any

from .place_and_route_antenna import antenna_fields, violating_nets
from .place_and_route_eco_script import (
    _CHECK_OK,
    _CHECK_UNSUPPORTED,
    _COMPLETE,
    GRID_BEGIN,
    GRID_END,
    MOVES_BEGIN,
    MOVES_END,
    ROUTED_BEGIN,
    ROUTED_END,
    check_markers,
)
from .place_and_route_stage_output import _count_antenna_violations

#: How many non-targeted nets with changed guides the response names.
UNTARGETED_NET_SAMPLE = 20

_UNITS = {"MAX_TRANSITION": "ns", "MAX_CAPACITANCE": "pF"}

_RESIZED_RE = re.compile(r"^KLT_ECO_RESIZED (\d+) (\S+) (\S+) (\S+)$", re.M)
_RESIZED_NET_RE = re.compile(r"^KLT_ECO_RESIZED_NET (\d+) (\S+)$", re.M)
_BUFFERED_RE = re.compile(r"^KLT_ECO_BUFFERED (\d+) (\S+) (\S+) (\S+)$", re.M)
_FINAL_RE = re.compile(
    r"^KLT_ECO_FINAL (inserted|resized) (\S+) (-?\d+) (-?\d+) (\S+)$", re.M
)
_MOVED_RE = re.compile(r"^KLT_ECO_MOVED (\S+) (-?\d+) (-?\d+) (-?\d+) (-?\d+)$", re.M)
# A space is mandatory between numbers: an optional one lets a digit run split
# exponentially many ways, hanging the search on a line that fails to match.
_GRID_X_RE = re.compile(r"^KLT_ECO_GRID_X (-?\d+(?: -?\d+)*) ?$", re.M)
_GRID_Y_RE = re.compile(r"^KLT_ECO_GRID_Y (-?\d+(?: -?\d+)*) ?$", re.M)
_DBU_RE = re.compile(r"^KLT_ECO_DBU (\d+)$", re.M)
_ROUTED_RE = re.compile(r"^KLT_ECO_DESIGN_IS_ROUTED ([01])$", re.M)
_FILLER_COUNT_RE = re.compile(r"^KLT_ECO_FILLER_COUNT (\d+)$", re.M)

#: One net's route guides: the ``(layer id, gcell x index, gcell y index)``
#: cells its boxes cover.
Coverage = frozenset[tuple[int, int, int]]


def _block(stdout: str, begin: str, end: str) -> str | None:
    """The text between the first ``begin``/``end`` pair, or ``None`` when
    either marker is missing (the session never reached or never closed it)."""
    _head, found, tail = stdout.partition(begin)
    if not found:
        return None
    block, closed, _rest = tail.partition(end)
    return block if closed else None


def session_complete(stdout: str) -> bool:
    """Whether the script reached its last line."""
    return _COMPLETE in (stdout or "")


def parse_check(stdout: str, where: str, check: str) -> dict[str, Any]:
    """One ``report_check_types`` block: ``coverage`` is ``"checked"``
    (``violation_count`` is the engine's), ``"unsupported"`` (the report
    raised; the count is ``null``) or ``"not_run"`` (no block)."""
    block = _block(stdout, *check_markers(where, check))
    result: dict[str, Any] = {
        "coverage": "not_run",
        "unit": _UNITS[check],
        "violation_count": None,
    }
    if block is None:
        return result
    if _CHECK_UNSUPPORTED in block or _CHECK_OK not in block:
        result["coverage"] = "unsupported"
        if _CHECK_UNSUPPORTED in block:
            result["reason"] = block.split(_CHECK_UNSUPPORTED, 1)[1].strip()[:300]
        return result
    result["coverage"] = "checked"
    result["violation_count"] = block.count("(VIOLATED)")
    return result


def parse_measurement(stdout: str, where: str, basis: str) -> dict[str, Any]:
    """The ``before``/``after`` entry of one parasitic basis."""
    return {
        "parasitic_basis": basis,
        "max_transition": parse_check(stdout, where, "MAX_TRANSITION"),
        "max_capacitance": parse_check(stdout, where, "MAX_CAPACITANCE"),
    }


def parse_antenna_checks(
    output_dir: str, stems: tuple[str, str], before_stdout: str, after_stdout: str
) -> dict[str, Any]:
    """The antenna state of the unedited and the repaired design (issue
    #11829), each in the route stage's own four fields, and the violating
    nets split into new, fixed and persisting. The split is ``None`` unless
    both sides' violating nets are known."""
    result: dict[str, Any] = {}
    nets: list[set[str] | None] = []
    for side, stem, stdout in zip(
        ("before", "after"), stems, (before_stdout, after_stdout), strict=True
    ):
        count = _count_antenna_violations(stdout)
        result[side] = {
            "antenna_violation_count": count,
            **antenna_fields(output_dir, stem, count),
        }
        names = violating_nets(output_dir, stem, count)
        nets.append(None if names is None else set(names))
    before, after = nets
    split: dict[str, list[str] | None] = dict.fromkeys(
        (
            "new_violating_nets",
            "fixed_violating_nets",
            "persisting_violating_nets",
        )
    )
    if before is not None and after is not None:
        split = {
            "new_violating_nets": sorted(after - before),
            "fixed_violating_nets": sorted(before - after),
            "persisting_violating_nets": sorted(after & before),
        }
    return {**result, **split}


def _um(dbu: int | None, *values: int) -> tuple[float, ...] | None:
    """Database units to microns; ``None`` keeps a position unconverted."""
    if dbu is None:
        return None
    return tuple(round(value / dbu, 4) for value in values)


def parse_applied_edits(
    stdout: str, targeted: frozenset[str], dbu: int | None
) -> dict[str, Any]:
    """What the session applied and where each edited instance ended up,
    plus the nets the edit set targets (buffered nets, the new buffer output
    nets, and every net on a resized instance)."""
    nets = set(targeted)
    inserted: list[dict[str, Any]] = []
    resized: list[dict[str, Any]] = []
    for match in _BUFFERED_RE.finditer(stdout):
        _index, instance, in_net, out_net = match.groups()
        nets.update((in_net, out_net))
        inserted.append({"instance": instance, "net": in_net, "new_net": out_net})
    for match in _RESIZED_NET_RE.finditer(stdout):
        nets.add(match[2])
    for match in _RESIZED_RE.finditer(stdout):
        _index, instance, before, after = match.groups()
        resized.append({"instance": instance, "from": before, "to": after})
    final = {m[2]: m for m in _FINAL_RE.finditer(stdout)}
    for entry in [*inserted, *resized]:
        record = final.get(entry["instance"])
        if record is None:
            entry["x_um"] = entry["y_um"] = None
            continue
        entry["x_um"], entry["y_um"] = _um(dbu, int(record[3]), int(record[4])) or (
            None,
            None,
        )
        entry["cell"] = record[5]
    return {
        "targeted_nets": sorted(nets),
        "inserted_buffers": inserted,
        "resized_instances": resized,
    }


def parse_placement(stdout: str, dbu: int | None) -> dict[str, Any]:
    """Non-filler instances the legalizer moved (before and after, in um),
    and the filler count of the repaired design."""
    moves = _block(stdout, MOVES_BEGIN, MOVES_END)
    moved = []
    for m in _MOVED_RE.finditer(moves or ""):
        before = _um(dbu, int(m[2]), int(m[3]))
        after = _um(dbu, int(m[4]), int(m[5]))
        moved.append(
            {
                "instance": m[1],
                "from_um": list(before) if before else None,
                "to_um": list(after) if after else None,
            }
        )
    filler = _FILLER_COUNT_RE.search(stdout)
    return {
        "moved_instance_count": len(moved),
        "moved_instances": moved,
        "filler_count": int(filler[1]) if filler else None,
    }


def parse_routing(stdout: str) -> dict[str, Any]:
    """``design_is_routed``'s verdict; ``None`` when the session never
    reached it."""
    block = _block(stdout, ROUTED_BEGIN, ROUTED_END)
    match = _ROUTED_RE.search(block or "")
    return {"design_is_routed": match[1] == "1" if match else None}


def parse_grid(stdout: str) -> tuple[list[int], list[int], int | None]:
    """The GCell grid lines and dbu-per-micron the session reported."""
    block = _block(stdout, GRID_BEGIN, GRID_END) or ""
    x_match, y_match, dbu_match = (
        _GRID_X_RE.search(block),
        _GRID_Y_RE.search(block),
        _DBU_RE.search(block),
    )
    if x_match is None or y_match is None:
        return [], [], None
    dbu = int(dbu_match[1]) if dbu_match else None
    return (
        [int(v) for v in x_match[1].split()],
        [int(v) for v in y_match[1].split()],
        dbu,
    )


def guide_coverage(
    path: str, grid_x: list[int], grid_y: list[int], layer_ids: dict[str, int]
) -> dict[str, Coverage]:
    """Per net, the GCells its guide boxes cover (``write_guides`` format:
    a net name line, then ``(``, one ``x1 y1 x2 y2 layer`` box per line,
    then ``)``). Layer ids are assigned on first sight through
    ``layer_ids``, shared by both files of one comparison. The router emits
    whole-GCell boxes (the last cell runs to the die edge), so a box is
    never too narrow to cover a cell."""
    nets: dict[str, Coverage] = {}
    name: str | None = None
    with open(path, encoding="utf-8") as handle:
        for raw in handle:
            line = raw.strip()
            if line == "(":
                continue
            if line == ")":
                name = None
                continue
            fields = line.split()
            if len(fields) != 5:
                if fields:
                    name = line
                    nets.setdefault(name, frozenset())
                continue
            if name is None:
                continue
            x1, y1, x2, y2 = (int(v) for v in fields[:4])
            layer = layer_ids.setdefault(fields[4], len(layer_ids))
            cells = {
                (layer, ix, iy)
                for ix in range(bisect_left(grid_x, x1), bisect_left(grid_x, x2))
                for iy in range(bisect_left(grid_y, y1), bisect_left(grid_y, y2))
            }
            nets[name] = nets[name] | frozenset(cells)
    return nets


def guide_changes(
    before: dict[str, Coverage], after: dict[str, Coverage], targeted: frozenset[str]
) -> dict[str, Any]:
    """How many nets' guides moved, split into the edit set's own nets and
    the rest. Nets only in ``after`` are the buffer output nets."""
    new_nets = sorted(after.keys() - before.keys())
    removed = sorted(before.keys() - after.keys())
    compared = before.keys() & after.keys()
    changed = sorted(net for net in compared if before[net] != after[net])
    untargeted = [net for net in changed if net not in targeted]
    return {
        "basis": "gcell_coverage",
        "compared_net_count": len(compared),
        "changed_net_count": len(changed),
        "targeted_changed_net_count": len(changed) - len(untargeted),
        "untargeted_changed_net_count": len(untargeted),
        "untargeted_changed_nets": untargeted[:UNTARGETED_NET_SAMPLE],
        "untargeted_changed_nets_sampled": len(untargeted) > UNTARGETED_NET_SAMPLE,
        "new_nets": new_nets,
        "removed_nets": removed,
    }
