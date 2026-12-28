"""Request-declared pin labels for an abstracted cell (issue #9145).

A published macro can instantiate a cell whose own pin texts were stripped.
``klt lvs``'s ``layout.abstract_cell_pins`` request field declares them: an
exact cell name, a pin name, and one or more ``[layer, datatype, x, y]``
access points in cell-local database units. The committed stream is then
compared unmodified and the report's layout digest stays the digest of the
file on disk.

:func:`apply_declared_pin_labels` is the one call
:func:`klayout_tools.extract.extract_netlist_from_layout` makes: it validates
a declaration against the instances ``--abstract-cells`` selected and against
the effective deck, then draws each label once into the matched cell's own
definition in the loaded layout. From there the texts are ordinary in-cell
labels: ``in_cell_pin_labels`` resolves them through every instance's own
transform, and ``terminal_poly`` reads the same shapes. It returns each
selected cell's labels as the file carried them, read before anything is
drawn, so the report can name the request as a pin's source (issue #9929).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

import klayout.db as kdb

from ._jsonnum import is_int
from .extract_abstract import in_cell_pin_labels
from .extract_abstract_pin_source import FileLabels
from .extract_spef import ExtractError

if TYPE_CHECKING:
    from .decks import ExtractionDeck

#: One declared access point: ``(layer, datatype, x, y)``, the point in
#: cell-local database units.
PinPoint = tuple[int, int, int, int]

#: ``{<exact cell name>: {<pin name>: [<point>, ...]}}``.
DeclaredPins = Mapping[str, Mapping[str, Sequence[PinPoint]]]

#: A declared point with the probe role of the label layer it is drawn on.
RolePoint = tuple[PinPoint, str]

#: A label to draw: ``(cell index, (layer, datatype), text)``.
PinLabel = tuple[int, tuple[int, int], kdb.Text]

#: The ``probe_layers`` role of the deck's ``poly_label`` layer.
POLY_ROLE = "poly"

_POINT_MESSAGE = (
    "must be a [layer, datatype, x, y] array of integers -- layer and "
    "datatype of the GDS label layer, x and y the access point in cell-local "
    "database units"
)


def declared_label_roles(deck: ExtractionDeck) -> dict[tuple[int, int], str]:
    """``{<label layer>: <probe role>}`` a declared pin may be drawn on.

    The deck's ``poly_label`` (``"poly"``) and every ``metal_labels`` entry
    it draws (``"metal<i>"``): the roles ``in_cell_pin_labels`` gives a text
    drawn in the cell itself, so a declared point is probed on the conductor
    its own label layer names. A well label is not a declared pin source.
    """
    roles: dict[tuple[int, int], str] = {}
    if deck.poly_label is not None:
        roles[deck.poly_label] = POLY_ROLE
    for index, layer in enumerate(deck.metal_labels):
        if layer is not None:
            roles.setdefault(layer, f"metal{index}")
    return roles


def _format_layers(roles: Mapping[tuple[int, int], str]) -> str:
    return ", ".join(
        f"{role} {layer}/{datatype}" for (layer, datatype), role in roles.items()
    )


def _where(cell: str, pin: str, index: int) -> str:
    return f"layout.abstract_cell_pins.{cell}.{pin}[{index}]"


def _entry(cell: str, pin: str, point: PinPoint) -> str:
    return (
        f"layout.abstract_cell_pins.{cell}.{pin} "
        f"[{point[0]}, {point[1]}, {point[2]}, {point[3]}]"
    )


def _pin_point(where: str, point: Any) -> PinPoint:
    """One access point as a tuple; a malformed one is an error naming it."""
    try:
        layer, datatype, x, y = point
        valid = all(is_int(value) for value in point) and layer >= 0 and datatype >= 0
    except (TypeError, ValueError):
        valid = False
    if not valid:
        raise ExtractError(f"{where} {_POINT_MESSAGE} (got {point!r})")
    return (layer, datatype, x, y)


def _pin_points(cell: str, pin: str, points: Any) -> list[PinPoint]:
    """A pin's access points; the JSON shape (lists) or tuples are accepted."""
    if (
        not isinstance(points, Sequence)
        or isinstance(points, (str, bytes))
        or not points
    ):
        raise ExtractError(
            f"layout.abstract_cell_pins.{cell}.{pin} must be a non-empty array "
            f"of [layer, datatype, x, y] access points (got {points!r})"
        )
    return [
        _pin_point(_where(cell, pin, index), raw) for index, raw in enumerate(points)
    ]


def _drawn_labels(cell: kdb.Cell, layer: tuple[int, int]) -> dict[tuple[int, int], str]:
    """``{(x, y): <text>}`` for every text the cell itself draws on ``layer``."""
    drawn: dict[tuple[int, int], str] = {}
    layer_index = cell.layout().find_layer(*layer)
    if layer_index is not None:
        for text in kdb.Texts(cell.shapes(layer_index)).each():
            drawn[(text.x, text.y)] = text.string
    return drawn


def _cell_pin_labels(
    cell: kdb.Cell,
    pins: Mapping[str, Any],
    roles: Mapping[tuple[int, int], str],
) -> dict[str, list[RolePoint]]:
    """One cell's declaration with each point's probe role, after validation."""
    if not isinstance(pins, Mapping) or not pins:
        raise ExtractError(
            f"layout.abstract_cell_pins.{cell.name} must be a non-empty mapping "
            "of pin name to access points "
            f"(got {pins!r})"
        )
    owners: dict[PinPoint, str] = {}
    drawn_cache: dict[tuple[int, int], dict[tuple[int, int], str]] = {}
    resolved: dict[str, list[RolePoint]] = {}
    for pin_name, raw_points in pins.items():
        for point in _pin_points(cell.name, pin_name, raw_points):
            where = _entry(cell.name, pin_name, point)
            role = roles.get(point[:2])
            if role is None:
                raise ExtractError(
                    f"{where}: layer {point[0]}/{point[1]} is not a label layer "
                    "this deck reads a pin from (supported: "
                    f"{_format_layers(roles)}) -- give the poly or metal label "
                    "layer of the conductor the access point sits on"
                )
            owner = owners.setdefault(point, pin_name)
            if owner != pin_name:
                raise ExtractError(
                    f"{where}: pin '{pin_name}' shares this label layer and "
                    f"point with pin '{owner}' -- one access point names one pin"
                )
            if point[:2] not in drawn_cache:
                drawn_cache[point[:2]] = _drawn_labels(cell, point[:2])
            label = drawn_cache[point[:2]].get((point[2], point[3]))
            if label is not None and label != pin_name:
                raise ExtractError(
                    f"{where}: cell '{cell.name}' already draws the label "
                    f"'{label}' at this label layer and point -- one access "
                    "point names one pin"
                )
            resolved.setdefault(pin_name, []).append((point, role))
    return resolved


def declared_pin_labels(
    layout: kdb.Layout,
    deck: ExtractionDeck,
    instances: Sequence[tuple[int, kdb.ICplxTrans]],
    declared: DeclaredPins | None,
) -> list[PinLabel]:
    """Validate ``declared`` and return the ``(cell index, layer, text)``
    labels to draw.

    Every key must name a cell type ``instances`` selected, exactly -- a glob
    or a cell with no selected instance is an error, so a declaration that
    matched nothing can never read as "the pins were applied". Each point's
    ``(layer, datatype)`` must be one of :func:`declared_label_roles`, and one
    label layer and point names one pin, whether the other name is declared
    or already drawn in the cell.

    Raises :class:`ExtractError` naming the offending cell or entry.
    """
    if not declared:
        return []
    by_name = {
        layout.cell(cell_index).name: cell_index for cell_index, _trans in instances
    }
    roles = declared_label_roles(deck)
    labels: list[PinLabel] = []
    for cell_name, pins in declared.items():
        if cell_name not in by_name:
            selected = ", ".join(sorted(by_name)) or "none"
            raise ExtractError(
                f"layout.abstract_cell_pins declares pins for cell "
                f"'{cell_name}', but abstract_cells selects no instance of it "
                f"(selected cell types: {selected}) -- its keys must name an "
                "abstracted cell exactly, never a glob"
            )
        cell = layout.cell(by_name[cell_name])
        for pin_name, points in _cell_pin_labels(cell, pins, roles).items():
            for point, _role in points:
                labels.append(
                    (
                        cell.cell_index(),
                        point[:2],
                        kdb.Text(pin_name, point[2], point[3]),
                    )
                )
    return labels


def insert_pin_labels(layout: kdb.Layout, labels: Sequence[PinLabel]) -> None:
    """Draw each label into its cell's own definition, once per cell.

    The label layer is created in memory when the stripped stream does not
    carry it. A label the cell already draws identically is not repeated.
    Nothing is written back: the file on disk keeps its bytes.
    """
    drawn: dict[tuple[int, int], set[tuple[int, int, str]]] = {}
    for cell_index, layer, text in labels:
        # Creates the layer in memory when the stripped stream lacks it.
        layer_index = layout.layer(*layer)
        key = (cell_index, layer_index)
        if key not in drawn:
            drawn[key] = {
                (item.x, item.y, item.string)
                for item in kdb.Texts(
                    layout.cell(cell_index).shapes(layer_index)
                ).each()
            }
        if (text.x, text.y, text.string) not in drawn[key]:
            layout.cell(cell_index).shapes(layer_index).insert(text)
            drawn[key].add((text.x, text.y, text.string))


def apply_declared_pin_labels(
    layout: kdb.Layout,
    deck: ExtractionDeck,
    instances: Sequence[tuple[int, kdb.ICplxTrans]],
    declared: DeclaredPins | None,
) -> FileLabels | None:
    """Validate a declaration against the selected ``instances`` and draw it.

    The one call :func:`klayout_tools.extract.extract_netlist_from_layout`
    makes, ahead of its pre-erasure pin reads. A no-op without a declaration;
    with one, every cell it names must be in ``instances`` -- an empty
    selection raises rather than letting the pins look applied.

    Returns each selected cell's labels as the file carried them, read
    before anything is drawn -- ``None`` without a declaration. Beside the
    labels the cell then resolves, they are what
    :func:`~klayout_tools.extract_abstract_pin_source.resolution_source`
    reads (issue #9929).
    """
    if not declared:
        return None
    file_labels = {
        cell_index: in_cell_pin_labels(layout, layout.cell(cell_index), deck)
        for cell_index in dict.fromkeys(cell_index for cell_index, _trans in instances)
    }
    insert_pin_labels(layout, declared_pin_labels(layout, deck, instances, declared))
    return file_labels
