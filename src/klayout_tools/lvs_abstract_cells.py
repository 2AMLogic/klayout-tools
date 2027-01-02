"""``request.layout.abstract_cells``/``abstract_cell_lef``/
``abstract_cell_pins``/``abstract_cell_contact_check``: parsing, echo and
replay for ``klt lvs`` (issues #2853, #5842, #9145, #12497).

Split out of ``lvs.py`` so the per-file size ratchet holds. Imports nothing
from ``lvs``, so ``lvs.py`` imports it at module level and re-exports the
names its own callers and the test suite use.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, NamedTuple

from ._jsonnum import is_int
from ._paths import resolve_relative
from .lvs_base import LvsError


class _LayoutAbstraction(NamedTuple):
    """``request.layout.abstract_cells``/``abstract_cell_lef`` (issue #2853),
    parsed by :func:`_parse_layout_abstract_cells`.

    ``patterns``/``lef_paths`` are what
    :func:`~klayout_tools.extract.extract_netlist_from_layout` takes
    (``abstract_cell_patterns``/``abstract_cell_lef_paths``; the LEF paths
    resolved against the request document's directory). ``echo`` is the
    response-side echo of the fields *as given* (paths unresolved, the
    convention ``layout``/``reference`` are echoed under), ``{}`` when
    neither field was given -- see :func:`_layout_abstraction_echo`.
    ``pins`` is ``request.layout.abstract_cell_pins`` (issue #9145), ``{}``
    when none was declared. ``contact_check`` is
    ``request.layout.abstract_cell_contact_check`` (issue #12497).
    """

    patterns: tuple[str, ...]
    lef_paths: tuple[str, ...]
    echo: dict[str, Any]
    pins: dict[str, dict[str, list[tuple[int, int, int, int]]]]
    contact_check: bool = False


def layout_str_list(layout_spec: dict[str, Any], key: str) -> list[str]:
    """``request.layout.<key>`` as a list of strings, ``[]`` when absent or
    ``null``. A bare string is accepted as a one-element list, exactly as
    ``klt extract``'s request document accepts it for the same field
    (:func:`klayout_tools.cli._request_document.get_str_list`) -- the flags
    these fields mirror are repeatable and one value is the common case."""
    value = layout_spec.get(key)
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if not isinstance(value, list) or not all(
        isinstance(entry, str) for entry in value
    ):
        raise LvsError(
            f"request.layout.{key} must be a string or an array of strings "
            f"(got {type(value).__name__}: {value!r})"
        )
    return list(value)


#: One declared access point of ``request.layout.abstract_cell_pins`` (issue
#: #9145): ``(layer, datatype, x, y)``, the point in cell-local database units.
_AbstractPinPoint = tuple[int, int, int, int]


def _declared_pin_point(where: str, entry: Any) -> _AbstractPinPoint:
    """One ``[layer, datatype, x, y]`` entry, validated without coercion
    (issue #9145). ``where`` names the entry in the error."""
    if not (
        isinstance(entry, list)
        and len(entry) == 4
        and all(is_int(value) for value in entry)
        and entry[0] >= 0
        and entry[1] >= 0
    ):
        raise LvsError(
            f"{where} must be a [layer, datatype, x, y] array of integers -- "
            "layer and datatype of the GDS label layer, x and y the access "
            f"point in cell-local database units (got {entry!r})"
        )
    return (entry[0], entry[1], entry[2], entry[3])


def _parse_declared_cell_pins(
    cell: str, cell_pins: Any
) -> dict[str, list[_AbstractPinPoint]]:
    """One cell's ``abstract_cell_pins`` value: ``{<pin>: [point, ...]}``."""
    where = f"request.layout.abstract_cell_pins.{cell}"
    if not isinstance(cell_pins, dict) or not cell_pins:
        raise LvsError(
            f"{where} must be a non-empty JSON object mapping a pin name to a "
            "non-empty array of [layer, datatype, x, y] access points "
            f"(got {cell_pins!r})"
        )
    pins: dict[str, list[_AbstractPinPoint]] = {}
    for pin, points in cell_pins.items():
        if not pin:
            raise LvsError(
                f"request.layout.abstract_cell_pins.{cell} keys must be "
                "non-empty pin names"
            )
        if not isinstance(points, list) or not points:
            raise LvsError(
                f"{where}.{pin} must be a non-empty array of "
                f"[layer, datatype, x, y] access points (got {points!r})"
            )
        pins[pin] = [
            _declared_pin_point(f"{where}.{pin}[{index}]", entry)
            for index, entry in enumerate(points)
        ]
    return pins


def _parse_layout_abstract_cell_pins(
    layout_spec: dict[str, Any], patterns: list[str], on_netlist: bool
) -> dict[str, dict[str, list[_AbstractPinPoint]]]:
    """``request.layout.abstract_cell_pins`` (issue #9145) as ``{<exact cell
    name>: {<pin name>: [(layer, datatype, x, y), ...]}}``, or ``{}`` when the
    field is absent, ``null`` or ``{}``.

    The pin texts a stripped abstracted cell is missing, so a GDS-start
    request compares the committed stream unmodified instead of a scratch
    copy with the labels restored. Each entry is ``[layer, datatype, x, y]``:
    a GDS label layer and an access point in **cell-local** database units;
    a pin may declare several (issue #1181's multiple access points).
    Validated without coercion here -- a bool, a float, a string or a
    wrong-length array is rejected, naming the entry.

    *Which* layers the deck reads pins from and *which* cells
    ``abstract_cells`` selected depend on the deck and the layout, so both
    are checked during inline extraction (an :class:`ExtractError`, re-raised
    as :class:`LvsError`, naming the cell or the entry).

    Extraction-only, like ``abstract_cells``: a non-empty declaration on the
    pre-extracted ``layout.netlist`` shape is rejected -- that netlist's
    abstracted cells had their pins fixed when it was extracted -- and it
    requires a non-empty ``abstract_cells``, since a declared pin only has an
    effect for a cell type the patterns actually match.
    """
    raw = layout_spec.get("abstract_cell_pins")
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise LvsError(
            "request.layout.abstract_cell_pins must be a JSON object mapping "
            "an exact abstracted cell name to its pins, e.g. "
            '{"LEAF": {"WL": [[30, 10, 500, 250]]}} '
            f"(got {type(raw).__name__}: {raw!r})"
        )
    pins: dict[str, dict[str, list[_AbstractPinPoint]]] = {}
    for cell, cell_pins in raw.items():
        if not cell:
            raise LvsError(
                "request.layout.abstract_cell_pins keys must be non-empty cell names"
            )
        pins[cell] = _parse_declared_cell_pins(cell, cell_pins)
    if pins and on_netlist:
        raise LvsError(
            "request.layout.abstract_cell_pins applies only to inline extraction "
            "(request.layout.file + request.layout.deck): a pre-extracted "
            "request.layout.netlist already carries the pins its abstracted "
            "cells resolved when it was extracted -- re-extract it with the "
            "labels restored, or give request.layout.file instead"
        )
    if pins and not patterns:
        raise LvsError(
            "request.layout.abstract_cell_pins was given but "
            "request.layout.abstract_cells is empty -- a declared pin only "
            "has an effect for a cell type abstract_cells actually matches"
        )
    return pins


def _abstract_cell_pins_echo(
    pins: Mapping[str, Mapping[str, Sequence[tuple[int, int, int, int]]]],
) -> dict[str, Any]:
    """``{"abstract_cell_pins": <declaration>}`` for the response and replay,
    or ``{}`` when nothing was declared (so every other report is unchanged).
    The declaration is echoed in request shape: cells and pins sorted, each
    pin's access points in the order given."""
    if not pins:
        return {}
    return {
        "abstract_cell_pins": {
            cell: {
                pin: [list(point) for point in points]
                for pin, points in sorted(by_pin.items())
            }
            for cell, by_pin in sorted(pins.items())
        }
    }


#: ``request.layout`` key of the parent-contact check (issue #12497).
CONTACT_CHECK_FIELD = "abstract_cell_contact_check"


def _parse_contact_check(
    layout_spec: dict[str, Any], patterns: list[str], on_netlist: bool
) -> bool:
    """``request.layout.abstract_cell_contact_check`` (issue #12497): opt in
    to a warning for every abstracted placement whose internal metal -- metal
    the cell connects to none of its pins -- is touched by parent routing
    (:func:`~klayout_tools.extract_abstract_contacts.parent_contact_warnings`).

    A boolean, ``false`` when absent or ``null``. It reads the layout during
    inline extraction, so ``true`` is rejected on the pre-extracted
    ``layout.netlist`` shape and without a non-empty ``abstract_cells``.
    """
    value = layout_spec.get(CONTACT_CHECK_FIELD)
    if value is None:
        return False
    if not isinstance(value, bool):
        raise LvsError(
            f"request.layout.{CONTACT_CHECK_FIELD} must be a boolean "
            f"(got {type(value).__name__}: {value!r})"
        )
    if value and on_netlist:
        raise LvsError(
            f"request.layout.{CONTACT_CHECK_FIELD} applies only to inline "
            "extraction (request.layout.file + request.layout.deck): the check "
            "reads the layout, and a pre-extracted request.layout.netlist has "
            "none -- give request.layout.file instead"
        )
    if value and not patterns:
        raise LvsError(
            f"request.layout.{CONTACT_CHECK_FIELD} was given but "
            "request.layout.abstract_cells is empty -- the check only examines "
            "placements of a cell type abstract_cells matches"
        )
    return value


def contact_warnings_out(abstraction: _LayoutAbstraction | None) -> list[str] | None:
    """The list inline extraction fills with the parent-contact warnings
    (its ``abstract_contacts_out``), or ``None`` when the request did not opt
    in, which leaves the check off."""
    return [] if abstraction is not None and abstraction.contact_check else None


def forward_contact_warnings(
    coverage: dict[str, Any] | None, found: list[str] | None
) -> None:
    """Append the parent-contact warnings to the coverage block's
    ``warnings``, which the report and an extraction checkpoint both carry."""
    if coverage is not None and found:
        coverage["warnings"] = [*coverage.get("warnings", []), *found]


def _parse_layout_abstract_cells(
    layout_spec: dict[str, Any], request_dir: str
) -> _LayoutAbstraction:
    """``request.layout.abstract_cells``/``abstract_cell_lef`` (issue #2853):
    the request-document counterparts of ``klt extract --abstract-cells`` /
    ``--abstract-cell-lef`` (issue #620), forwarded to inline extraction so a
    mixed-level compare -- a transistor-level region next to placed cells
    extracted as pin-only black boxes -- runs as **one** ``klt lvs`` request
    and keeps the deck-aware checks that need the inline-extraction shape.

    Same shape and validation as ``klt extract``'s request fields of the same
    names (``cli/extract_cmd.py``): each is a string or an array of strings
    (``fnmatch`` cell-name globs / LEF file paths, the latter resolved
    against the request document's directory). An empty array is a no-op,
    as it is for ``klt extract``. Inline-shape ``abstract_cell_lef`` without
    a non-empty ``abstract_cells`` is rejected (the LEF only supplies pins
    for a matched cell type; labels win per name, LEF-only pins merge, #3749).

    ``abstract_cells`` is **extraction-only** (non-empty on the pre-extracted
    ``layout.netlist`` shape is a clean :class:`LvsError` -- that netlist was
    already abstracted or not at extraction time); ``abstract_cell_lef`` alone
    is **disclosure-only** there (issue #5842): it only feeds
    ``power_connectivity.excluded_pins`` (two-step disclosure).

    ``abstract_cell_pins`` (issue #9145) rides along: the pin texts a
    stripped abstracted cell is missing, parsed by
    :func:`_parse_layout_abstract_cell_pins` and echoed for replay. So does
    ``abstract_cell_contact_check`` (issue #12497, :func:`_parse_contact_check`).
    """
    patterns = layout_str_list(layout_spec, "abstract_cells")
    lef_given = layout_str_list(layout_spec, "abstract_cell_lef")
    on_netlist = "netlist" in layout_spec
    pins = _parse_layout_abstract_cell_pins(layout_spec, patterns, on_netlist)
    contact_check = _parse_contact_check(layout_spec, patterns, on_netlist)
    if patterns and on_netlist:
        raise LvsError(
            "request.layout.abstract_cells applies only to inline extraction "
            "(request.layout.file + request.layout.deck): a pre-extracted "
            "request.layout.netlist was already abstracted (or not) when it "
            "was extracted -- re-extract it with `klt extract "
            "--abstract-cells ...`, or give request.layout.file instead"
        )
    if lef_given and not patterns and not on_netlist:
        raise LvsError(
            "request.layout.abstract_cell_lef was given but "
            "request.layout.abstract_cells is empty -- abstract_cell_lef only "
            "has an effect as a pin source for a cell type "
            "abstract_cells actually matches"
        )
    echo: dict[str, Any] = {}
    if patterns:
        echo["abstract_cells"] = list(patterns)
    if lef_given:
        echo["abstract_cell_lef"] = list(lef_given)
    echo.update(_abstract_cell_pins_echo(pins))
    if contact_check:
        echo[CONTACT_CHECK_FIELD] = True
    return _LayoutAbstraction(
        patterns=tuple(patterns),
        lef_paths=tuple(resolve_relative(path, request_dir) for path in lef_given),
        echo=echo,
        pins=pins,
        contact_check=contact_check,
    )


def _layout_abstraction_echo(
    abstraction: _LayoutAbstraction, abstracted_cells: list[dict[str, Any]]
) -> dict[str, Any]:
    """The response's ``abstract_cells``/``abstract_cell_lef``/
    ``abstract_cell_pins``/``abstracted_cells`` fields (issues #2853, #9145),
    or ``{}`` when the request abstracted nothing.

    ``abstract_cells``/``abstract_cell_lef`` echo the request fields as given
    (and are replayed by ``--check --rerun``); ``abstract_cell_pins`` echoes
    the declaration in request shape, cells and pins sorted;
    ``abstract_cell_contact_check`` is ``true`` when the request opted in
    (issue #12497) and replayed the same way; ``abstracted_cells``
    is the per-matched-cell-type report ``klt extract`` emits under the same
    name (``{"cell", "instance_count", "pin_count", "resolution_source",
    "lef_path"}``) -- an empty list when the patterns matched no instantiated
    cell, so "the glob matched nothing" is visible rather than silently
    indistinguishable from a full abstraction. All are omitted entirely (not
    ``null``) when the request did not give them, so reports without them --
    committed or new -- stay byte-identical.
    """
    if not abstraction.patterns:
        # Issue #5842: LEF-only (disclosure-only, netlist shape) is echoed so
        # `--check --rerun` replays it (no extraction ran, no abstracted_cells).
        return dict(abstraction.echo)
    return {**abstraction.echo, "abstracted_cells": list(abstracted_cells)}


def _layout_abstraction_replay(committed: dict[str, Any]) -> dict[str, Any]:
    """The ``request.layout`` keys that rebuild a committed report's
    ``abstract_cells``/``abstract_cell_lef``/``abstract_cell_pins`` echo
    (issues #2853, #9145), or ``{}`` for a report without one. Passed through
    verbatim, so a malformed recorded value is rejected by
    :func:`_parse_layout_abstract_cells` on replay rather than silently
    becoming a different, valid request."""
    replay: dict[str, Any] = {}
    for key in (
        "abstract_cells",
        "abstract_cell_lef",
        "abstract_cell_pins",
        CONTACT_CHECK_FIELD,
    ):
        if committed.get(key) is not None:
            replay[key] = committed[key]
    return replay


def _declared_pins(
    abstraction: _LayoutAbstraction | None,
) -> dict[str, dict[str, list[tuple[int, int, int, int]]]] | None:
    """``abstraction.pins`` for :func:`~klayout_tools.extract.
    extract_netlist_from_layout`'s ``abstract_cell_pins`` parameter --
    ``None`` when the request carried no ``_LayoutAbstraction`` at all, so
    that call site reads like the ``patterns``/``lef_paths`` ones beside it."""
    return None if abstraction is None else abstraction.pins
