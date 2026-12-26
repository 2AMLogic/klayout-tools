"""Check a GDSII/OASIS layout against a socket/template descriptor: does the
layout fit its declared outline, expose its declared pins, and stay off its
reserved layers?

Pure library: :func:`run_socket_check` returns plain Python data (a ``dict``
of JSON-serialisable primitives) and never prints, mirroring ``drc.py`` /
``precheck.py``.

Headless invariant: uses only the pip ``klayout`` package's batch database
API (``klayout.db``) -- no GUI, no Qt, and no dependency on the standalone
``klayout`` application binary.

Scope: a socket descriptor (see ``docs/schemas/socket.schema.json``) declares
four things -- an ``outline`` (bounding box), a ``pins`` list (name,
optional layout ``label``, position, layer, and informational size), a
``reserved_layers`` list, and a
``budgets`` list of arbitrary named numeric interface budgets (e.g. maximum
signal-path resistance/capacitance, minimum power-stripe width). Only the
first three are *mechanically checkable* from geometry alone -- this module
runs a genuine pass/fail check for each of them. ``budgets`` are reported
back verbatim with a ``"declared_unverified"`` status rather than
half-implemented as a check that can't run: verifying a resistance/
capacitance/current budget needs simulation or parasitic-extraction data
this module does not have (see ``docs/cli/socket-check.md``'s Scope
section). A pin's ``width_um``/``height_um`` are likewise descriptive
metadata only in this version -- not checked against drawn geometry.

Unlike ``drc.py``/``precheck.py`` (which report bounding boxes in database
units), this module reports positions/bounding boxes in **micrometres**,
matching the descriptor's own coordinate convention (see
``docs/schemas/socket.schema.json``) -- the caller who authored the socket
descriptor in um should never need to know the checked layout's dbu to read
a violation.

Module layout (issue #8584). This module owns the layout checks and their
orchestration; the rest of the ``socket_check`` verb group is split into
acyclic siblings, all re-exported here so ``klayout_tools.socket_check``
stays the one import surface for consumers:

- :mod:`klayout_tools.socket_pin_match` -- the leaf: pin-label matching and
  the supply-name heuristic :func:`classify_pin_by_name`.
- :mod:`klayout_tools.socket_descriptor` -- descriptor validation (pure JSON,
  no ``klayout.db``).
- :mod:`klayout_tools.socket_power_ports` -- power-port measurement and
  grading.
"""

from __future__ import annotations

from typing import Any

from ._check_result import finish as _finish
from ._check_result import fmt_layer as _fmt_layer
from ._check_result import skipped as _skipped
from ._layout import cells_in_hierarchy, load_layout
from ._layout import select_top_cells as _select_top_cells
from ._paths import load_request_json
from .socket_descriptor import (
    POWER_PORT_EDGES,
    SOCKET_SCHEMA,
    SocketCheckError,
    _budgets_report,
    _require_non_negative,
    validate_socket_descriptor,
    validate_socket_descriptor_range,
)
from .socket_pin_match import (
    GROUND_NAME_TOKENS,
    POWER_NAME_TOKENS,
    _conductor_violation,
    _pin_violation,
    classify_pin_by_name,
)
from .socket_power_ports import (
    DEFAULT_POWER_PORT_EDGE_BAND_UM,
    POWER_PORT_REASONS,
    SUPPLY_PIN_USES,
    _conductor_layers,
    _merged_region,
    _power_ports,
    assess_power_port,
    grade_power_ports,
)

#: The public surface of ``klayout_tools.socket_check``: what the split-out
#: sibling modules define is re-exported here, so no consumer imports a
#: sibling directly (``lef_abstract``, ``lvs``, ``signoff`` and the CLI all
#: still read these names from ``socket_check``).
__all__ = [
    "CHECK_NAMES",
    "DEFAULT_POWER_PORT_EDGE_BAND_UM",
    "GROUND_NAME_TOKENS",
    "POWER_NAME_TOKENS",
    "POWER_PORT_EDGES",
    "POWER_PORT_REASONS",
    "SOCKET_SCHEMA",
    "SUPPLY_PIN_USES",
    "SocketCheckError",
    "assess_power_port",
    "classify_pin_by_name",
    "grade_power_ports",
    "load_socket_descriptor",
    "run_socket_check",
]

#: Every check name this module runs, in report order. ``power_ports``
#: (issue #2839) is appended last, so the original three keep their
#: positions; it is ``"skipped"`` unless requested (see
#: :func:`run_socket_check`).
CHECK_NAMES: tuple[str, ...] = ("pins", "outline", "reserved_layers", "power_ports")


def run_socket_check(
    layout_path: str,
    descriptor_path: str,
    top: str | None = None,
    *,
    require_power_ports: bool = False,
    edge_band_um: float | None = None,
) -> dict[str, Any]:
    """Check the layout at ``layout_path`` against the socket descriptor at
    ``descriptor_path``.

    Returns a dict matching the documented JSON schema (see
    ``docs/cli/socket-check.md``)::

        {
            "schema_version": 1,
            "file": <layout_path as provided>,
            "socket": <descriptor_path as provided>,
            "socket_name": <descriptor's own "name", or None>,
            "dbu_um": <database unit in micrometres, float>,
            "status": "pass" | "fail",
            "check_count": <int>,
            "checks": [
                {
                    "name": str,
                    "status": "pass" | "fail" | "skipped",
                    "violation_count": <int>,
                    "violations": [...],
                    "skip_reason": str | None,
                },
                ...
            ],
            "budgets": [
                {"name": str, "value": float, "unit": str, "notes": str | None,
                 "status": "declared_unverified"},
                ...
            ],
            "power_ports": {...},   # issue #2839, see below
        }

    ``schema_version`` is versioned independently per command (see
    ``docs/json-contract.md``); it starts at ``1``.

    ``status`` is ``"fail"`` iff any check's own ``status`` is ``"fail"`` -- a
    ``"skipped"`` check (the descriptor declared no pins, or no reserved
    layers) never causes an overall failure, only a documented gap in
    coverage (mirroring ``klt precheck``'s skip convention). ``budgets``
    never affects ``status`` at all -- it is purely a declared, unverified
    report (see this module's docstring).

    ``checks`` always has one entry per name in :data:`CHECK_NAMES`, in that
    order:

    - ``pins`` -- every declared pin has a text label, on its declared layer,
      at its declared position (within ``tolerance_um``), somewhere in the
      layout. The text looked up is the pin's optional ``label`` (the text
      drawn in the layout) when declared, else its published ``name``;
      violations always report ``name`` (issue #8370). A ``conductor_only``
      entry is graded against drawn conductor instead -- a polygon on its
      conductor layers must contain its exact point (issue #10916). Skipped
      when the descriptor declares no pins.
    - ``outline`` -- every drawn shape (polygon/box/path; text labels are not
      considered "drawn geometry" for this check) across every layer and top
      cell falls within the descriptor's ``outline`` bounding box. Always
      runs (``outline`` is a required descriptor field).
    - ``reserved_layers`` -- no shape is drawn on a ``(layer, datatype)`` pair
      listed in the descriptor's ``reserved_layers``. Skipped when the
      descriptor declares no reserved layers.
    - ``power_ports`` (issue #2839) -- every supply pin name (a pin whose
      ``use`` is ``POWER``/``GROUND``, declared or by
      ``klt lef-abstract``'s name heuristic) has at least one
      **edge-accessible** port, and at least one ``POWER`` and one
      ``GROUND`` pin is declared. Skipped unless requested -- by the
      descriptor's own ``power_ports`` object or ``require_power_ports`` --
      so no existing descriptor changes verdict. See
      :func:`grade_power_ports` and ``docs/cli/socket-check.md``.

    ``power_ports`` (the top-level block, issue #2839) is always present:
    the parameters in force plus one **fact** record per supply pin (port
    geometry, distance to each outline edge, approach-channel clearance per
    edge), computed whether or not the check was requested, so a consumer
    (``klt signoff``'s T1 item 11) can re-grade the same facts under its own
    parameters. ``edge_band_um`` overrides the descriptor's own band.

    ``top`` (issue #554) restricts every check to one named top cell instead
    of every top cell in the stream (today's default, unchanged when
    omitted): ``pins``/``outline`` scope by filtering the ``top_cells`` list
    each already flattens per-cell (already hierarchy-inclusive via
    ``begin_shapes_rec``); ``reserved_layers`` additionally restricts its
    own whole-stream ``Layout.each_cell()`` shape-count walk to that cell's
    own hierarchy (see :func:`klayout_tools._layout.cells_in_hierarchy`) --
    it would otherwise keep reporting reserved-layer usage from *every* top
    cell's hierarchy regardless of ``--top``. A named cell absent from the
    stream is a :class:`SocketCheckError`, matching ``klt ring-check --top``.

    Raises :class:`SocketCheckError` if the layout file is missing/
    unreadable, the descriptor file is missing/unreadable/not valid JSON,
    ``top`` names a cell absent from the layout, the descriptor fails the
    documented shape validation (see :func:`load_socket_descriptor`), or one
    of its coordinates is too large for the layout's database unit (see
    :func:`validate_socket_descriptor_range`).
    """
    layout = load_layout(layout_path, SocketCheckError)
    top_cells = _select_top_cells(layout, top, SocketCheckError)

    scope_cell_indices: set[int] | None = None
    if top is not None:
        # `_select_top_cells` above already validated `top` and returned
        # exactly one cell.
        scope_cell_indices = {
            cell.cell_index() for cell in cells_in_hierarchy(layout, top_cells[0])
        }

    descriptor = load_socket_descriptor(descriptor_path)
    validate_socket_descriptor_range(descriptor, layout.dbu)
    _require_non_negative(edge_band_um, "edge_band_um")

    # One walk of the layout's text shapes serves both consumers (issue
    # #8584): the `pins` check and the `power_ports` facts look labels up in
    # the same index. A supply pin is a declared pin, so the index covers
    # every lookup whenever the descriptor declares any pin; with none, neither
    # consumer reads it and the walk is skipped.
    texts_by_name = _texts_by_name(layout, top_cells) if descriptor["pins"] else {}

    # So are the merged conductor layers (issue #10916).
    region_cache: dict[tuple[int, int], Any] = {}

    power_ports_block, power_ports_check = _power_ports(
        layout,
        top_cells,
        descriptor,
        texts_by_name,
        requested=require_power_ports or descriptor["power_ports"] is not None,
        edge_band_um=edge_band_um,
        region_cache=region_cache,
    )

    checks = [
        _check_pins(layout, top_cells, descriptor["pins"], texts_by_name, region_cache),
        _check_outline(layout, top_cells, descriptor["outline"]),
        _check_reserved_layers(
            layout, descriptor["reserved_layers"], scope_cell_indices
        ),
        power_ports_check,
    ]

    overall_status = "fail" if any(c["status"] == "fail" for c in checks) else "pass"

    return {
        "schema_version": 1,
        "file": layout_path,
        "socket": descriptor_path,
        "socket_name": descriptor["name"],
        "dbu_um": layout.dbu,
        "status": overall_status,
        "check_count": len(checks),
        "checks": checks,
        "budgets": _budgets_report(descriptor["budgets"]),
        "power_ports": power_ports_block,
    }


# --------------------------------------------------------------------------- #
# descriptor loading
# --------------------------------------------------------------------------- #


def load_socket_descriptor(path: str) -> dict[str, Any]:
    """Read, parse, and validate a socket descriptor file.

    Validates against the shape documented in
    ``docs/schemas/socket.schema.json`` by hand (mirroring
    ``draw.py``/``gen.py``'s request-validation convention, not a
    ``jsonschema`` runtime dependency -- the schema file itself is validated
    against real descriptor fixtures in ``tests/test_socket_check.py``
    instead, matching this repo's existing request/response modules). The
    validation itself lives in
    :func:`klayout_tools.socket_descriptor.validate_socket_descriptor`; this
    wrapper owns only the file read.

    Returns a dict with every field normalised to its declared default
    (``pins``/``reserved_layers``/``budgets`` always lists, ``name`` always
    present even if ``None``).

    Raises :class:`SocketCheckError` for a missing/unreadable file, invalid
    JSON, a non-object top level, or any field that fails validation.
    """
    return validate_socket_descriptor(load_request_json(path, SocketCheckError))


# --------------------------------------------------------------------------- #
# pins
# --------------------------------------------------------------------------- #


def _collect_texts(layout: Any, top_cells: list[Any]) -> list[dict[str, Any]]:
    """Return every text label in the layout as a flat list of dicts:
    ``{"text", "layer" (tuple), "x_dbu", "y_dbu", "cell"}``, across every
    layer and top cell (instance placement transforms applied, matching
    ``precheck.py``'s ``pin_labels_over_drawing`` convention)."""
    import klayout.db as kdb

    entries: list[dict[str, Any]] = []
    for layer_index in layout.layer_indexes():
        info = layout.get_info(layer_index)
        layer_tuple = (info.layer, info.datatype)
        for cell in top_cells:
            texts = kdb.Texts(cell.begin_shapes_rec(layer_index))
            if texts.is_empty():
                continue
            for text in texts.each():
                bbox = text.bbox()
                entries.append(
                    {
                        "text": text.string,
                        "layer": layer_tuple,
                        "x_dbu": bbox.left,
                        "y_dbu": bbox.bottom,
                        "cell": cell.name,
                    }
                )
    return entries


def _texts_by_name(
    layout: Any, top_cells: list[Any]
) -> dict[str, list[dict[str, Any]]]:
    texts_by_name: dict[str, list[dict[str, Any]]] = {}
    for entry in _collect_texts(layout, top_cells):
        texts_by_name.setdefault(entry["text"], []).append(entry)
    return texts_by_name


def _conductor_contains(
    layout: Any,
    top_cells: list[Any],
    pin: dict[str, Any],
    point: Any,
    region_cache: dict[tuple[int, int], Any],
) -> bool:
    """Whether a drawn polygon on one of ``pin``'s conductor layers contains
    ``point`` -- the polygon itself, edges inclusive, as ``klt lef-abstract``
    tests a pin's position (``_match_drawn_boxes``). A ``conductor_only``
    entry therefore passes the ``pins`` check exactly where that verb draws
    its ``PORT`` (issue #10916).

    The probe only narrows the candidates: alone it also hits a conductor
    one database unit short of the point, as ``_find_port`` wants and this
    check must not."""
    import klayout.db as kdb

    probe = kdb.Region(kdb.Box(point.x - 1, point.y - 1, point.x + 1, point.y + 1))
    for layer in _conductor_layers(layout, pin):
        merged = _merged_region(layout, top_cells, layer, region_cache)
        if any(polygon.inside(point) for polygon in merged.interacting(probe).each()):
            return True
    return False


def _check_pins(
    layout: Any,
    top_cells: list[Any],
    pins: list[dict[str, Any]],
    texts_by_name: dict[str, list[dict[str, Any]]],
    region_cache: dict[tuple[int, int], Any],
) -> dict[str, Any]:
    """The ``pins`` check. ``texts_by_name`` is the layout's text index and
    ``region_cache`` the merged conductor layers, each built once per run by
    :func:`run_socket_check` and shared with the ``power_ports`` facts
    (issues #8584, #10916)."""
    import klayout.db as kdb

    if not pins:
        return _skipped("pins", "socket descriptor declares no pins")

    dbu_um = layout.dbu
    violations: list[dict[str, Any]] = []
    for pin in pins:
        if pin["conductor_only"]:
            point = kdb.Point(round(pin["x"] / dbu_um), round(pin["y"] / dbu_um))
            violation = _conductor_violation(
                pin, _conductor_contains(layout, top_cells, pin, point, region_cache)
            )
        else:
            violation = _pin_violation(pin, texts_by_name, dbu_um)
        if violation is not None:
            violations.append(violation)

    violations.sort(key=lambda v: v["pin"])
    return _finish("pins", violations)


# --------------------------------------------------------------------------- #
# outline
# --------------------------------------------------------------------------- #


def _check_outline(
    layout: Any, top_cells: list[Any], outline: dict[str, float]
) -> dict[str, Any]:
    dbu_um = layout.dbu
    x0_dbu = round(outline["x0"] / dbu_um)
    y0_dbu = round(outline["y0"] / dbu_um)
    x1_dbu = round(outline["x1"] / dbu_um)
    y1_dbu = round(outline["y1"] / dbu_um)

    violations: list[dict[str, Any]] = []
    for layer_index in layout.layer_indexes():
        info = layout.get_info(layer_index)
        layer_label = _fmt_layer((info.layer, info.datatype))
        for cell in top_cells:
            iterator = cell.begin_shapes_rec(layer_index)
            while not iterator.at_end():
                shape = iterator.shape()
                polygon = shape.polygon
                if polygon is not None:
                    polygon = polygon.transformed(iterator.trans())
                    bbox = polygon.bbox()
                    if (
                        bbox.left < x0_dbu
                        or bbox.bottom < y0_dbu
                        or bbox.right > x1_dbu
                        or bbox.top > y1_dbu
                    ):
                        violations.append(
                            {
                                "cell": iterator.cell().name,
                                "layer": layer_label,
                                "bbox_um": {
                                    "x0": bbox.left * dbu_um,
                                    "y0": bbox.bottom * dbu_um,
                                    "x1": bbox.right * dbu_um,
                                    "y1": bbox.top * dbu_um,
                                },
                            }
                        )
                iterator.next()

    violations.sort(
        key=lambda v: (
            v["cell"],
            v["layer"],
            v["bbox_um"]["x0"],
            v["bbox_um"]["y0"],
        )
    )
    return _finish("outline", violations)


# --------------------------------------------------------------------------- #
# reserved_layers
# --------------------------------------------------------------------------- #


def _check_reserved_layers(
    layout: Any,
    reserved_layers: list[tuple[int, int]],
    scope_cell_indices: set[int] | None = None,
) -> dict[str, Any]:
    if not reserved_layers:
        return _skipped(
            "reserved_layers", "socket descriptor declares no reserved layers"
        )

    reserved = set(reserved_layers)
    cells = (
        list(layout.each_cell())
        if scope_cell_indices is None
        else [layout.cell(i) for i in scope_cell_indices]
    )
    violations: list[dict[str, Any]] = []
    for layer_index in layout.layer_indexes():
        info = layout.get_info(layer_index)
        layer_tuple = (info.layer, info.datatype)
        if layer_tuple not in reserved:
            continue
        shape_count = sum(cell.shapes(layer_index).size() for cell in cells)
        if shape_count == 0:
            continue
        violations.append(
            {
                "layer": _fmt_layer(layer_tuple),
                "name": info.name if info.name else None,
                "shapes": shape_count,
            }
        )

    violations.sort(key=lambda v: v["layer"])
    return _finish("reserved_layers", violations)
