"""Which definition a cell name carries when a macro's GDS view is merged into
the routed stream (issue #11290).

KLayout merges same-named cells on read. A routed block used as a hard macro
carries the library masters it placed, and two independent macros may each
name a private cell alike (``via_local``). So before a macro view is read,
every cell of it whose name the stream already defines is either

- the same definition -- same geometry, labels and child placements -- and is
  emptied, so the stream's copy stands and nothing is laid over it, or
- a different one, and is renamed ``<name>$<n>``, so both hierarchies are
  kept and each reference reaches the definition its own file gave it.

The macro master a view is declared to provide cannot be renamed -- the DEF
places that name -- so a second, different definition of it is an error.
"""

from __future__ import annotations

from typing import Any

from .place_and_route_base import PlaceAndRouteError


def resolve_shared_cells(
    kdb: Any,
    main_layout: Any,
    scratch: Any,
    *,
    gds_path: str,
    provides: frozenset[str],
    sources: dict[str, str],
) -> None:
    """Rewrite ``scratch`` (one macro view, already at ``main_layout``'s DBU)
    so that reading it into ``main_layout`` changes no cell already defined
    there. ``provides`` names the macro masters ``gds_path`` is declared for;
    ``sources`` maps a cell name to the macro view that defined it, and gains
    this view's definitions.

    Cells are settled children first, so a parent is compared by the names
    its children ended up with. An empty cell is only a reference and is
    left alone.
    """
    for index in list(scratch.each_cell_bottom_up()):
        cell = scratch.cell(index)
        if _is_empty(cell):
            continue
        name = cell.name
        candidate, number = name, 0
        while True:
            if candidate == name or scratch.cell(candidate) is None:
                taken = main_layout.cell(candidate)
                if taken is None or _is_empty(taken):
                    reuse = False
                    break
                if _same_definition(kdb, (main_layout, taken), (scratch, cell)):
                    reuse = True
                    break
            number += 1
            candidate = f"{name}${number}"
        if candidate != name:
            if name in provides:
                earlier = sources.get(name, "an earlier view")
                raise PlaceAndRouteError(
                    f"macro cell '{name}' is defined differently by '{earlier}' "
                    f"and by '{gds_path}', and the DEF places one definition of "
                    "that name"
                )
            cell.name = candidate
        if reuse:
            cell.clear()
        else:
            sources[candidate] = gds_path


def _is_empty(cell: Any) -> bool:
    return not cell.child_instances() and all(
        cell.shapes(index).is_empty() for index in cell.layout().layer_indexes()
    )


def _same_definition(kdb: Any, first: tuple[Any, Any], second: tuple[Any, Any]) -> bool:
    """Whether two ``(layout, cell)`` pairs at one DBU draw the same thing:
    the same merged geometry and labels per GDS layer, and the same child
    placements by name. How a rectangle is stored, and net properties, do
    not count."""
    if _placements(first[1]) != _placements(second[1]):
        return False
    ours, theirs = _gds_shapes(*first), _gds_shapes(*second)
    if ours.keys() != theirs.keys():
        return False
    for layer, shapes in ours.items():
        if _labels(kdb, shapes) != _labels(kdb, theirs[layer]):
            return False
        one, other = kdb.Region(), kdb.Region()
        one.insert(shapes)
        other.insert(theirs[layer])
        if not (one ^ other).is_empty():
            return False
    return True


def _placements(cell: Any) -> list[tuple[Any, ...]]:
    layout = cell.layout()
    return sorted(
        (
            layout.cell(inst.cell_index).name,
            str(inst.cplx_trans),
            str(inst.a),
            str(inst.b),
            inst.na,
            inst.nb,
        )
        for inst in cell.each_inst()
    )


def _gds_shapes(layout: Any, cell: Any) -> dict[tuple[int, int], Any]:
    """The shape containers a GDS stream of ``cell`` would carry."""
    found = {}
    for index in layout.layer_indexes():
        info = layout.get_info(index)
        shapes = cell.shapes(index)
        if info.layer >= 0 and info.datatype >= 0 and not shapes.is_empty():
            found[(info.layer, info.datatype)] = shapes
    return found


def _labels(kdb: Any, shapes: Any) -> list[str]:
    return sorted(str(shape.text) for shape in shapes.each(kdb.Shapes.STexts))
