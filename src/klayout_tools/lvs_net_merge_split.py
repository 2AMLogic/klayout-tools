"""Report-side decoration of ``net.merged``/``net.split`` entries.

The classification in :mod:`klayout_tools.lvs_mismatch` builds these
entries from the comparer's events; what is added to them afterwards, once
the layout and reference circuits are known, lives here.

A merge/split entry names nets by structural id only -- and a ``net.merged``
entry names no layout net at all, since its ``net`` object is the reference
net that lost its counterpart. Neither says where in the layout the extra
connection or the break is (issue #9502). :func:`with_layout_locations`
attaches ``layout_locations`` to those entries while the comparer's own net
objects are still in hand, and :func:`write_net_mismatch_markers` turns the
located entries of a report into a KLayout report database that opens on
the layout.

Both are additive: an entry with nothing to locate keeps its exact
pre-issue shape (the key is absent, never ``null``), so a pre-extracted
``layout.netlist`` compare, a net drawn on no conductor layer, and every
other category report exactly what they did before.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any

from .lvs_base import CATEGORY_NET_MERGED, CATEGORY_NET_SPLIT
from .lvs_net_identity import _name_or_none, circuit_anchor_rerun_excludes

if TYPE_CHECKING:
    from .extract_net_locations import LayoutNetLocations

#: The categories that carry ``layout_locations`` -- the two whose finding
#: is a layout-side connection the report otherwise gives no position for.
LOCATED_CATEGORIES = (CATEGORY_NET_MERGED, CATEGORY_NET_SPLIT)

_MARKER_DATABASE_NAME = "klt lvs net markers"
_MARKER_GENERATOR = "klt lvs --markers"
#: ``bbox_um`` is rounded to six decimals (``_PARAM_PRECISION_UM``), and the
#: report database stores micrometres; one integer unit per 1e-6 um carries
#: every reported coordinate exactly.
_MARKER_UNITS_PER_UM = 1_000_000


def paired_layout_nets(pairings: Iterable[tuple[Any, Any, Any]]) -> list[Any]:
    """The layout nets of a pool's differently-named both-sided pairings
    (``both_sided_renamed`` in ``_classify_net_mismatch_pool``), in event
    order, each net object once.

    These are the layout nets the comparer *did* pair with a reference net
    of another name: for a merge, the net that swallowed the leftover
    reference nets; for a split, the fragment that kept the reference net's
    pairing. Either way they belong beside the entry's own one-sided net.
    """
    paired: list[Any] = []
    for a, _b, _key in pairings:
        if all(a is not seen for seen in paired):
            paired.append(a)
    return paired


def with_layout_locations(
    entry: dict[str, Any],
    locations: LayoutNetLocations | None,
    nets: Iterable[Any],
) -> dict[str, Any]:
    """Return ``entry`` with ``layout_locations`` for every net in ``nets``
    that ``locations`` can locate, in the order given.

    ``nets`` are the layout ``kdb.Net`` objects the pool's own events tie to
    this entry, the entry's own net first. Each located net contributes one
    item -- :meth:`~klayout_tools.extract_net_locations.LayoutNetLocations.locate`'s
    shape record plus ``net``, the located layout net under the report's own
    net-name spelling (``_name_or_none``), so a ``net.merged`` entry, whose
    ``net.layout`` is null by contract, still names the layout net it points
    at. The key is left off when nothing was located or ``locations`` is
    ``None`` (no layout to read: the fake-logger classification tests, a
    pre-extracted ``layout.netlist``).
    """
    if locations is None:
        return entry
    found: list[dict[str, Any]] = []
    seen: set[int] = set()
    for net in nets:
        if id(net) in seen:
            continue
        seen.add(id(net))
        located = locations.locate(net)
        if located is not None:
            found.append({"net": _name_or_none(net), **located})
    if found:
        entry["layout_locations"] = found
    return entry


def _annotate_case_collision_merges(
    mismatches: list[dict[str, Any]], layout_circuit: Any, inline: bool
) -> None:
    """Explain ``net.merged`` entries caused by case-folded net-name collisions.

    Issue #4200. On an inline-extraction layout whose extracted nets include
    names differing only by case (``pb`` / ``PB``), the SPICE read-back is
    case-insensitive and merges them, which surfaces as a ``net.merged`` with
    no hint of the cause. Appends a note to each such entry's ``description``;
    ``status``, ``severity`` and counts are untouched.
    """
    from .extract_report import detect_case_colliding_net_names

    groups = (
        detect_case_colliding_net_names(
            n.expanded_name() for n in layout_circuit.each_net()
        )
        if inline
        else []
    )
    if not groups:
        return
    names = "; ".join(", ".join(repr(n) for n in group) for group in groups)
    note = (
        f" (the layout extraction contains net names differing only by case "
        f"({names}); the netlist is read back case-insensitively, so "
        "same-named labels merge at read-back -- for a composed layout, "
        "extract with --hierarchical-cells and use options.flatten_layout)"
    )
    for entry in mismatches:
        if entry["category"] == "net.merged":
            entry["description"] += note


def _carries_layout_locations(mismatches: Any) -> bool:
    return any(
        isinstance(entry, Mapping) and "layout_locations" in entry
        for entry in (mismatches if isinstance(mismatches, list) else ())
    )


def layout_locations_rerun_excludes(
    committed: Mapping[str, Any], fresh: Mapping[str, Any]
) -> set[tuple[str, ...]]:
    """The ``mismatches[i].layout_locations`` paths a rerun diff skips
    because the committed report predates the layout locations (issue #9502).

    A report predates them when none of its mismatches carries the key. The
    fresh report then carries them on the merge/split findings the committed
    one recorded without, and comparing the two would report the current
    build's richer entries as drift on a field the committed report never
    had -- the rule ``rerun_lvs_report`` applies to every field it gained
    over time. The paths are concrete, one per fresh entry, because the
    shared diff rejects list wildcards; a length mismatch between the two
    lists drifts as a whole anyway and excludes nothing. A committed report
    that carries locations on any entry excludes nothing, so a changed
    location is compared like any other field.
    """
    committed_mismatches = committed.get("mismatches")
    fresh_mismatches = fresh.get("mismatches")
    if not (
        isinstance(committed_mismatches, list)
        and isinstance(fresh_mismatches, list)
        and len(committed_mismatches) == len(fresh_mismatches)
    ):
        return set()
    if _carries_layout_locations(committed_mismatches):
        return set()
    return {
        ("mismatches", str(index), "layout_locations")
        for index, entry in enumerate(fresh_mismatches)
        if isinstance(entry, Mapping) and "layout_locations" in entry
    }


def net_location_rerun_excludes(
    committed: Mapping[str, Any], fresh: Mapping[str, Any]
) -> set[tuple[str, ...]]:
    """Every path a rerun diff skips because the committed report predates a
    net-location field: ``layout_locations`` (issue #9502,
    :func:`layout_locations_rerun_excludes`) and the owning-circuit and anchor
    keys of ``mismatches[].net``/``net_correspondence[]`` (issue #9810,
    :func:`~klayout_tools.lvs_net_identity.circuit_anchor_rerun_excludes`).
    """
    return layout_locations_rerun_excludes(
        committed, fresh
    ) | circuit_anchor_rerun_excludes(committed, fresh)


def _marker_units(value: float) -> int:
    return round(value * _MARKER_UNITS_PER_UM)


def _marker_comment(entry: Mapping[str, Any], located: list[str]) -> str:
    net = entry.get("net") or {}
    if entry["category"] == CATEGORY_NET_MERGED:
        return (
            f"reference net {net.get('reference')} merged into "
            f"layout net {', '.join(located)}"
        )
    others = [name for name in located if name != net.get("layout")]
    split = f"layout net {net.get('layout')} split"
    return f"{split} from layout net {', '.join(others)}" if others else split


def write_net_mismatch_markers(report: Mapping[str, Any], path: str) -> int:
    """Write a KLayout report database (``.lyrdb``) to ``path`` with one
    item per ``net.merged``/``net.split`` entry of ``report`` that carries
    ``layout_locations``, and return the number of items written.

    Read off the report alone, so it needs no layout and no extraction: a
    committed ``klt lvs --format json`` report can be turned into markers
    later. Each item sits in the report's top cell, under a category named
    after the entry's own, carries one polygon per location (its
    ``bbox_um``) and one label per location naming the located layout net,
    and its comment spells out the entry in the report's own net names. An
    empty database is written, and ``0`` returned, when nothing was located
    (a clean compare, a pre-extracted layout, ``--omit-mismatches``).

    Raises whatever KLayout raises for an unwritable ``path``; the caller
    turns that into the documented clean error.
    """
    import klayout.db as kdb
    import klayout.rdb as rdb

    top_cell = report["top"]
    database = rdb.ReportDatabase(_MARKER_DATABASE_NAME)
    database.description = "net.merged / net.split layout locations"
    database.generator = _MARKER_GENERATOR
    database.top_cell_name = top_cell
    cell = database.create_cell(top_cell)
    categories: dict[str, Any] = {}
    to_um = kdb.CplxTrans(1.0 / _MARKER_UNITS_PER_UM)
    scratch = kdb.Shapes()

    count = 0
    for entry in report["mismatches"]:
        category = entry["category"]
        locations = entry.get("layout_locations") or []
        if category not in LOCATED_CATEGORIES or not locations:
            continue
        if category not in categories:
            categories[category] = database.create_category(category)
            categories[category].description = entry.get("description") or category
        names = [location.get("net") or "" for location in locations]
        item = database.create_item(cell, categories[category])
        item.comment = _marker_comment(entry, names)
        for location, name in zip(locations, names, strict=True):
            box = kdb.Box(
                *(
                    _marker_units(location["bbox_um"][key])
                    for key in ("left", "bottom", "right", "top")
                )
            )
            item.add_value(scratch.insert(box), to_um)
            item.add_value(
                scratch.insert(kdb.Text(name, kdb.Trans(box.left, box.bottom))),
                to_um,
            )
        count += 1
    database.save(path)
    return count
