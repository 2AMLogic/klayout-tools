"""Per-module rows for the ``klt synthesize`` report (issue #10755).

The report's ``area_um2``/``instance_count`` describe the whole design.
:func:`module_rows` reads the same final ``stat -liberty ... -json`` document
:func:`~klayout_tools.synthesize._read_stats` already parses and returns one
row per module *definition* under ``hdl_toplevel``, so a caller no longer
needs the run directory's ``<top>_stats.json`` -- Yosys's own format, not
part of the ``klt`` contract -- to say what one module costs. Each row is
``{module, instances, area_um2, sequential_area_um2, instance_count}``:

``module``
    The definition's name with its leading ``\\`` dropped, spelled the way
    ``memory_mapping.modules[].module`` spells it, so the two lists join by
    name. A parameterised instance is a definition of its own
    (``$paramod\\leaf\\W=..``). Sorted on this key.
``instances``
    How many times the definition is instantiated under the top, through
    every level. The top itself is 1.
``area_um2`` / ``sequential_area_um2`` / ``instance_count``
    **One** instance of the module *including its submodules*. Summing rows
    therefore counts a submodule once per instantiation of each of its
    ancestors; the top row's figures are the report's own totals.
    ``instance_count`` is the leaf-cell rollup the report's total is
    (:func:`_aggregate_cell_counts`), so a blackbox instance counts as one
    cell and never as a module.

This module also owns that cell rollup and the module resolution it rests
on (:func:`_submodule_key`, :func:`_aggregate_cell_counts`), which
``synthesize._read_stats`` calls for the report's ``instance_count``. They
moved here from ``synthesize.py`` under its file-size ratchet and are
re-exported there under the same names. ``synthesize.py`` imports this
module; this one imports none of it.

A module definition nothing under the top instantiates has no row (real
Yosys removes it before ``stat``). Nor does a blackbox -- a declared macro, a
``(* blackbox *)`` module, a liberty cell: ``stat -json`` writes no block
for one on any build checked, and its instance is a cell, with no area, of
the module that instantiates it (``blackbox_modules`` names the survivors).

**Which cells a module's own ``area`` covers depends on the Yosys build.**
Both readings were captured live (2026-12-23) on one design, ``top`` ->
{``mid``, one parameterised ``leaf``}, ``mid`` -> two ``leaf``:

- Yosys 0.67+post (``b8e7da6f4``): a block's ``area``/``sequential_area``
  already include its submodules. ``mid`` reports ``num_cells: 0`` and
  ``area: 1016.064``, two ``leaf``.
- Yosys 0.33 (``2584903a0``, Ubuntu 24.04's build): a block's ``area``
  covers the module's own cells only and is omitted when that is zero.
  ``top`` reports ``248.3712``, ``mid`` no ``area`` key, and
  ``design.area`` ``1828.9152``. ``sequential_area`` is never written.

``design`` is the hierarchy-wide rollup, scaled by instance count, on both.
:func:`module_rows` therefore makes the document say which reading holds
(:func:`_includes_submodules`) and assumes neither: a block figure that
already covers submodules passes through, own-cell figures are summed down
the hierarchy and checked against ``design``, and a figure whose scope the
document cannot establish is ``None``. The same rollup corrects the
report's own ``area_um2`` where a non-wrapper top's block figure was
own-cells-only (:func:`adopt_top_rollup`).

An absent ``area`` is zero, as it is for the report's ``area_um2`` (issue
#1588: Yosys omits the key for a block with no liberty-recognised cell).
``sequential_area`` is ``None`` on every row when the build writes it
nowhere, as the top-level field is.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Mapping
from typing import Any

from ._jsonnum import is_int, is_number

#: ``stat -json``'s per-module liberty figures and the row keys they become.
_FIELDS = (("area", "area_um2"), ("sequential_area", "sequential_area_um2"))

#: What a row carries for a figure the build does not write anywhere.
_UNREPORTED: dict[str, float | None] = {"area": 0.0, "sequential_area": None}

#: Yosys sums a subtree in its own order, so "same figure" -- ``design``
#: against the top block, or a rollup of own figures against ``design`` --
#: is a floating-point comparison, not equality.
_TOLERANCE = 1e-9


def _submodule_key(
    modules: dict[str, Any], cell_type: str, seen: frozenset[str]
) -> str | None:
    """The ``modules`` key a ``num_cells_by_type`` entry names, or ``None``
    when the entry is a real leaf standard cell.

    ``stat -json`` keys the ``modules`` dict by escaped identifier
    (``"\\adder16"``) but names submodule instances *unescaped* inside
    ``num_cells_by_type`` (``{"adder16": 2}``) -- verified live against real
    Yosys output (0.33 locally, 0.68 in #821's curation pass). The unescaped
    key is also probed, so a stats file that does not escape module names is
    still resolved. Modules already on the current recursion path resolve to
    ``None`` (treated as leaves), which is what keeps a pathological cyclic
    ``modules`` graph from recursing forever.
    """
    for candidate in (f"\\{cell_type}", cell_type):
        if candidate in modules and candidate not in seen:
            return candidate
    return None


def _aggregate_cell_counts(
    modules: dict[str, Any],
    module_key: str,
    _seen: frozenset[str] = frozenset(),
) -> tuple[int, dict[str, int]]:
    """Recursively total the *leaf* standard-cell counts reachable from
    ``modules[module_key]``, scaled through every level of hierarchy.

    ``stat -liberty ... -json``'s ``modules`` dict is keyed per module
    *definition* (escaped, e.g. ``"\\adder16"``), not per instance path, and
    each block's own ``num_cells_by_type`` mixes two different kinds of
    entries: real leaf standard-cell types (e.g.
    ``"sky130_fd_sc_hd__xnor2_1"``) and, for any sub-module Yosys's default
    ``synth`` left hierarchical (never flattened into the top module), a
    pseudo "cell type" entry named after the sub-module itself (e.g.
    ``"adder16": 2`` for two ``adder16`` instances) -- confirmed live against
    real Yosys output, issue #821. A submodule entry's *count* already
    reflects how many times that submodule is instantiated under this one
    parent (verified live: ``modules["\\<top>"].num_cells_by_type`` shows
    ``{"adder16": 2}`` when the parent instantiates ``adder16`` twice) -- so
    each submodule's own per-instance totals need only be multiplied by that
    count, not by some separately-tracked instance path.

    Returns ``(total_leaf_cells, leaf_cells_by_type)`` for **one instance**
    of ``modules[module_key]`` -- real standard-cell types only; submodule
    names never appear as keys in the returned dict, at any depth.

    **A hierarchical block's own ``num_cells`` is deliberately not used as
    the starting total.** Whether it counts submodule instances is
    Yosys-version-dependent, and getting that wrong silently double-counts
    every nested cell:

    - Yosys 0.68 (#821's live capture): ``mac8`` reports ``num_cells: 0``
      alongside ``num_submodules: 2`` -- submodule instances are *excluded*
      from ``num_cells``.
    - Yosys 0.33 (verified live while implementing #821, no
      ``num_submodules`` field at all): a top with one direct ``$_NOT_`` and
      one submodule instance reports ``num_cells: 2`` -- submodule instances
      are *included* in ``num_cells``.

    ``num_cells_by_type`` is the version-stable source: in both shapes it
    breaks the block down entry by entry, so the count of *direct real
    cells* is exactly the sum of the entries that do not name another
    module. Each entry that *does* name another module contributes that
    submodule's own recursive total instead, scaled by the entry's count,
    and never appears as a key in the result.

    A single-module design -- no ``num_cells_by_type`` entry matches another
    key in ``modules`` -- recurses zero levels and short-circuits to the
    block's verbatim ``num_cells``/``num_cells_by_type``, an exact match for
    the direct pass-through this replaced (#821), byte for byte, even when
    (as in a trimmed test fixture) the by-type dict does not itself sum to
    ``num_cells``.
    """
    stats = modules.get(module_key)
    if not isinstance(stats, dict):
        return 0, {}
    own_num_cells = stats.get("num_cells")
    own_total = own_num_cells if isinstance(own_num_cells, int) else 0
    counts_by_type = stats.get("num_cells_by_type")
    if not isinstance(counts_by_type, dict):
        return own_total, {}

    seen = _seen | {module_key}
    resolved = {
        cell_type: _submodule_key(modules, cell_type, seen)
        for cell_type in counts_by_type
    }
    if not any(resolved.values()):
        # Flat block (the common single-module case): nothing to recurse
        # into, so report exactly what Yosys reported.
        return own_total, dict(counts_by_type)

    total = 0
    aggregated: dict[str, int] = {}
    for cell_type, count in counts_by_type.items():
        if not isinstance(count, int):
            continue
        submodule_key = resolved[cell_type]
        if submodule_key is None:
            total += count
            aggregated[cell_type] = aggregated.get(cell_type, 0) + count
            continue
        sub_total, sub_by_type = _aggregate_cell_counts(modules, submodule_key, seen)
        total += sub_total * count
        for sub_type, sub_count in sub_by_type.items():
            aggregated[sub_type] = aggregated.get(sub_type, 0) + sub_count * count
    return total, aggregated


def _close(left: float, right: float) -> bool:
    return math.isclose(left, right, rel_tol=_TOLERANCE, abs_tol=_TOLERANCE)


def _figure(block: Any, field: str) -> float | None:
    """``block[field]`` when it is a JSON number, else ``None``."""
    value = block.get(field) if isinstance(block, dict) else None
    return value if is_number(value) else None


def _hierarchy(
    modules: dict[str, Any],
) -> tuple[dict[str, dict[str, int]], dict[str, int]]:
    """The design's module graph as ``(edges, own_cells)``.

    ``edges[key]`` maps each submodule *definition* ``key`` instantiates,
    resolved exactly as the cell rollup resolves it, to a count under one
    instance of ``key``. ``own_cells[key]`` is the number of ``key``'s cells
    that are not another module. A module whose block has no
    ``num_cells_by_type`` object has neither entry.
    """
    edges: dict[str, dict[str, int]] = {}
    own_cells: dict[str, int] = {}
    for key, block in modules.items():
        by_type = block.get("num_cells_by_type") if isinstance(block, dict) else None
        if not isinstance(by_type, dict):
            continue
        children: dict[str, int] = {}
        own = 0
        for cell_type, count in by_type.items():
            if not is_int(count):
                continue
            child = _submodule_key(modules, cell_type, frozenset({key}))
            if child is None:
                own += count
            else:
                children[child] = children.get(child, 0) + count
        if children:
            edges[key] = children
        own_cells[key] = own
    return edges, own_cells


def _instance_counts(top_key: str, edges: dict[str, dict[str, int]]) -> dict[str, int]:
    """``{module key: instances under one instance of ``top_key``}``, over
    every level: a module reached by two paths is counted on both, and once
    more for each instantiation of every module above it.

    The subtree counts are computed once per definition. A module already on
    the recursion path is not descended into -- the same cut the cell rollup
    makes, which keeps a malformed cyclic graph finite.
    """
    instances: dict[str, int] = {top_key: 1}
    subtrees: dict[str, Counter[str]] = {}

    def descendants(key: str, path: frozenset[str]) -> Counter[str]:
        if key in subtrees:
            return subtrees[key]
        total: Counter[str] = Counter()
        for child, count in edges.get(key, {}).items():
            if child in path:
                continue
            total[child] += count
            for name, below in descendants(child, path | {key}).items():
                total[name] += count * below
        subtrees[key] = total
        return total

    for key, count in descendants(top_key, frozenset()).items():
        instances[key] = instances.get(key, 0) + count
    return instances


def _includes_submodules(
    own: dict[str, float | None],
    own_cells: dict[str, int],
    edges: dict[str, dict[str, int]],
    design_value: float | None,
    top_key: str,
) -> bool | None:
    """Whether a block's own liberty figure already covers its submodules,
    as far as the document establishes it.

    ``design`` settles it. Equal to the top block's figure, the blocks cover
    submodules; different, they cover own cells only. A top block with no
    figure beside a non-zero ``design`` one owns nothing itself, which a
    figure covering submodules could not leave out (Yosys 0.33's wrapper).

    Without ``design``: a module with no cells of its own that reports a
    figure is reporting its submodules'. Otherwise ``None`` -- unknown.
    """
    top_value = own[top_key]
    if design_value is not None:
        if top_value is None:
            return design_value == 0
        return _close(top_value, design_value)
    for key, count in own_cells.items():
        if key in edges and key in own and count == 0 and (own[key] or 0) > 0:
            return True
    return None


def _sum_own_figures(
    own: dict[str, float], edges: dict[str, dict[str, int]], top_key: str
) -> dict[str, float]:
    """Each module's figure with its submodules' added, each scaled by its
    count, from own-cell figures: ``top`` is its own plus each child's
    rolled-up figure times how many times ``top`` instantiates it."""
    totals: dict[str, float] = {}

    def total(key: str, path: frozenset[str]) -> float:
        if key in totals:
            return totals[key]
        amount = own.get(key, 0.0)
        for child, count in edges.get(key, {}).items():
            if child not in path:
                amount += count * total(child, path | {key})
        totals[key] = amount
        return amount

    total(top_key, frozenset())
    return totals


def _rollup(
    modules: dict[str, Any],
    design: Any,
    edges: dict[str, dict[str, int]],
    own_cells: dict[str, int],
    keys: list[str],
    top_key: str,
    field: str,
) -> Mapping[str, float | None]:
    """Each reachable module's ``field`` for one instance of it, submodules
    included, or ``None`` where the document does not establish it."""
    own = {key: _figure(modules[key], field) for key in keys}
    design_value = _figure(design, field)
    if design_value is None and all(value is None for value in own.values()):
        return {key: _UNREPORTED[field] for key in keys}
    figures = {key: 0.0 if value is None else value for key, value in own.items()}
    if not any(key in edges for key in keys):
        return figures
    # The scope is read off the blocks as written, absent keys included.
    scope = _includes_submodules(own, own_cells, edges, design_value, top_key)
    if scope is True:
        return figures
    if scope is None:
        return {key: None if key in edges else figures[key] for key in keys}
    rolled = _sum_own_figures(figures, edges, top_key)
    if design_value is not None and not _close(rolled[top_key], design_value):
        # The summed own figures do not reproduce `design`, so the own-cells
        # reading is not what this document means either.
        return {key: None if key in edges else rolled[key] for key in keys}
    return rolled


def module_rows(stats: Any, hdl_toplevel: str) -> list[dict[str, Any]]:
    """The response's ``modules`` rows: one per module definition under
    ``hdl_toplevel`` in a parsed ``stat -liberty ... -json`` document, sorted
    by ``module``. ``[]`` when the document has no module block for the top
    (``_read_stats`` then reads the ``design`` rollup, which names no
    modules) or no ``modules`` object at all. Never raises.
    """
    modules = stats.get("modules") if isinstance(stats, dict) else None
    if not isinstance(modules, dict):
        return []
    top_key = f"\\{hdl_toplevel}"
    if not isinstance(modules.get(top_key), dict):
        return []

    edges, own_cells = _hierarchy(modules)
    instances = _instance_counts(top_key, edges)
    keys = list(instances)
    figures = {
        field: _rollup(
            modules, stats.get("design"), edges, own_cells, keys, top_key, field
        )
        for field, _ in _FIELDS
    }
    rows: list[dict[str, Any]] = []
    for key in keys:
        rows.append(
            {
                "module": key[1:] if key.startswith("\\") else key,
                "instances": instances[key],
                **{row_key: figures[field][key] for field, row_key in _FIELDS},
                "instance_count": _aggregate_cell_counts(modules, key)[0],
            }
        )
    rows.sort(key=lambda row: row["module"])
    return rows


def adopt_top_rollup(
    result: dict[str, Any], rows: list[dict[str, Any]], hdl_toplevel: str
) -> None:
    """Set ``result``'s top-level ``area``/``sequential_area`` to the top
    module's row figure wherever the two disagree.

    ``result`` is ``_read_stats``'s block for the top module. On a build
    whose per-module figure covers own cells only (Yosys 0.33, verified
    live), a top with cells of its own reported just those cells as the
    design's ``area_um2`` -- ``248.3712`` for a ``1828.9152`` design -- while
    ``num_cells`` was already the hierarchy-wide count. A figure the row
    leaves ``None``, or one the block does not carry, is left as it is.
    """
    for row in rows:
        if row["module"] != hdl_toplevel:
            continue
        for field, key in _FIELDS:
            rolled = row[key]
            current = result.get(field)
            if is_number(rolled) and is_number(current) and not _close(current, rolled):
                result[field] = rolled
