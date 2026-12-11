"""Shared layout-loading/writing preamble for ``klt`` library modules.

Every ``*_report``/``run_*`` entry point that reads a GDSII/OASIS stream via
``klayout.db`` (``layers.py``, ``stats.py``, ``cells.py``, ``drc.py``) starts
with the same three checks: does the path exist, is it a file (not a
directory), and does ``klayout.db`` accept it as a recognisable stream. This
module is the single place that logic lives, so a future fix (e.g. a better
read-error message) only needs to land once.

Every generator/drawing entry point that *writes* a stream (``gen.py``,
``gen_compose.py``, ``draw.py``) shares the same requirement: output must be
byte-reproducible across runs with identical inputs, so a generated GDS can
be committed as a golden artifact or used as a cache key (#320). KLayout's
default ``Layout.write(path)`` overload stamps the GDS2 ``BGNLIB``/``BGNSTR``
records with the current wall-clock time, which breaks that. :func:`write_layout`
is the single place that disables it, via ``SaveLayoutOptions.gds2_write_timestamps
= False`` (a no-op for non-GDS2 formats).

The per-verb exception classes (``LayersError``, ``StatsError``, ...) stay in
their own modules -- they are importable API and let callers write
verb-specific ``except`` clauses -- and are passed in here as ``error_cls``.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any

from ._c_stdout import native_stdout_to_stderr, write_stream

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks.extraction import LayerExpr


def load_layout(path: str, error_cls: type[Exception]) -> kdb.Layout:
    """Validate ``path`` and read it into a fresh ``klayout.db.Layout``.

    KLayout auto-detects the stream format on read, so both ``.gds`` and
    ``.oas`` inputs are handled by the same code path.

    Raises ``error_cls`` (constructed with a single message string) if the
    file is missing, is a directory, or is not a recognisable layout stream.
    """
    if not os.path.exists(path):
        raise error_cls(f"file not found: {path}")
    if os.path.isdir(path):
        raise error_cls(f"not a file: {path}")

    import klayout.db as kdb  # lazy, so `klt --version`/argument parsing do not load it

    layout = kdb.Layout()
    try:
        with native_stdout_to_stderr():
            layout.read(path)
    except Exception as exc:  # klayout raises RuntimeError for bad/unknown streams
        raise error_cls(f"could not read layout '{path}': {exc}") from exc
    return layout


def validate_cells(
    cells: list[str] | None, error_cls: type[Exception]
) -> list[str] | None:
    """Validate an explicit ``cells`` scope; return it de-duplicated (order
    preserved) or ``None`` when no scope was requested.

    Call it before :func:`load_layout`, so a malformed name wins over a layout
    read error, then :func:`require_known_cells` once the layout is loaded.
    Shared by ``ring_check.py`` and ``keepout_check.py`` (issue #8065); the
    messages are the verbs' documented error text, kept verbatim.
    """
    if cells is None:
        return None
    if isinstance(cells, str) or not isinstance(cells, (list, tuple)):
        raise error_cls("--cells must be a list of cell names")
    if not cells:
        raise error_cls("--cells is empty: at least one cell name required")
    seen: list[str] = []
    for name in cells:
        if not isinstance(name, str) or not name.strip():
            raise error_cls(
                f"malformed cell name in --cells: {name!r} (must be a non-empty string)"
            )
        if name not in seen:
            seen.append(name)
    return seen


def require_known_cells(
    layout: kdb.Layout, selected: list[str] | None, error_cls: type[Exception]
) -> None:
    """Raise unless every name in ``selected`` is a cell of ``layout``.

    The post-load half of :func:`validate_cells`: ``None`` (no scope) passes,
    and every unknown name is listed, in input order.
    """
    if selected is None:
        return
    unknown = [name for name in selected if layout.cell(name) is None]
    if unknown:
        raise error_cls(
            "unknown cell(s) in --cells: " + ", ".join(repr(n) for n in unknown)
        )


def select_top_cells(
    layout: kdb.Layout, top: str | None, error_cls: type[Exception]
) -> list[kdb.Cell]:
    """Return the top cells a verb should operate on, honouring an optional
    ``top`` filter (issue #554).

    With ``top`` unset, every top cell in the stream is returned -- today's
    default, whole-stream behaviour for verbs that can sensibly check/render
    more than one top cell at once (``klt layers``, ``klt drc``, ``klt
    precheck``, ``klt render``, ``klt socket-check``). With ``top`` set, only
    that named cell is returned -- and it must exist, else ``error_cls`` is
    raised with ``"top cell not found in stream: <top>"`` (a request the
    caller can fix, not a silent empty result).

    This is the "optional scope, default to every top cell" pattern
    originally implemented by ``ring_check.py``'s own ``_select_top_cells``;
    factored out here so the six verbs added in #554 share one
    implementation instead of copying it a sixth time.
    """
    if top is None:
        return list(layout.top_cells())

    cell = layout.cell(top)
    if cell is None:
        raise error_cls(f"top cell not found in stream: {top}")
    return [cell]


def resolve_top_cell(
    layout: kdb.Layout,
    top: str | None,
    error_cls: type[Exception],
    *,
    path: str | None = None,
) -> kdb.Cell:
    """Pick the single top cell a verb should operate on: ``top`` by name if
    given, else the layout's sole top cell (issue #1088).

    This is the "exactly one" counterpart to :func:`select_top_cells`'s
    "zero or more, optionally filtered" -- verbs that need a single
    ``kdb.Cell`` back (rather than a list) to compute a bounding box, walk a
    hierarchy from one root, etc. treat an ambiguous (more than one) or
    missing (zero, or a named ``top`` that does not exist) top cell as
    ``error_cls``.

    ``path`` toggles between the two message-text conventions already in use
    at the call sites this consolidates (extract.py/lef_abstract.py vs.
    economy.py) -- passed, the messages cite the input path by name
    (``"'<path>' has no top cell"`` / ``"'<path>' has N top cells (...);
    pass --top to select one"`` / ``"cell '<top>' not found in '<path>'"``);
    omitted, they use economy.py's stream-relative wording instead
    (``"layout has no cells"`` / ``"layout has multiple top cells (...); a
    single top cell is required for the bounding-box reference. Pass --top
    to select one."`` / ``"top cell not found in stream: <top>"``). Wording
    is preserved verbatim per call site rather than unified, since these
    exception classes' text is part of each verb's JSON-contract error
    envelope.
    """
    if top is not None:
        cell = layout.cell(top)
        if cell is None:
            if path is not None:
                raise error_cls(f"cell '{top}' not found in '{path}'")
            raise error_cls(f"top cell not found in stream: {top}")
        return cell

    top_cells = list(layout.top_cells())
    if path is not None:
        if len(top_cells) == 0:
            raise error_cls(f"'{path}' has no top cell")
        if len(top_cells) > 1:
            names = ", ".join(sorted(cell.name for cell in top_cells))
            raise error_cls(
                f"'{path}' has {len(top_cells)} top cells ({names}); "
                "pass --top to select one"
            )
    else:
        if len(top_cells) > 1:
            names = ", ".join(sorted(cell.name for cell in top_cells))
            raise error_cls(
                f"layout has multiple top cells ({names}); a single top "
                "cell is required for the bounding-box reference. Pass "
                "--top to select one."
            )
        if not top_cells:
            raise error_cls("layout has no cells")
    return top_cells[0]


def cells_in_hierarchy(layout: kdb.Layout, top_cell: kdb.Cell) -> list[kdb.Cell]:
    """Every cell *definition* reachable from ``top_cell``: itself plus every
    cell it calls, directly or indirectly (``Cell.called_cells()``).

    Whole-layout shape-accumulation passes (``stats.py``'s ``_accumulate``,
    ``layers.py``'s per-layer shape counts, ...) iterate ``Layout.each_cell()``
    by default -- every cell definition in the *entire* stream, regardless of
    which top cell a caller asked about. When a caller passes ``--top`` to
    scope such a verb to one cell, restricting iteration to this function's
    return value (rather than leaving it at ``each_cell()``) is what actually
    re-scopes the count -- picking a top cell for the bounding box alone
    would leave a self-inconsistent report: a bbox scoped to one cell, but
    area/shape counts still summed across the whole library (issue #554).
    """
    return [top_cell] + [layout.cell(idx) for idx in top_cell.called_cells()]


def cell_placement_weights(
    layout: kdb.Layout, scope_cell_indices: set[int] | None = None
) -> dict[int, int]:
    """How many times each cell definition is placed: each ``Instance.size()`` (``na
    * nb`` for an array) compounds the parent's weight down a chain and adds across
    diamond paths, in ``each_cell_top_down()`` order (every parent first); a cell
    still unweighted when visited is a root (1). ``scope_cell_indices`` limits the walk.
    """
    weights: dict[int, int] = {}
    for cell_index in layout.each_cell_top_down():
        if scope_cell_indices is not None and cell_index not in scope_cell_indices:
            continue
        weight = weights.setdefault(cell_index, 1)
        for inst in layout.cell(cell_index).each_inst():
            child = inst.cell_index
            if scope_cell_indices is None or child in scope_cell_indices:
                weights[child] = weights.get(child, 0) + weight * inst.size()
    return weights


def bbox_um_dict(box: kdb.Box, dbu: float) -> dict[str, float]:
    """Convert a ``kdb.Box`` to a JSON-serialisable ``left``/``bottom``/
    ``right``/``top``/``width``/``height`` dict, scaled from database units
    to micrometres by ``dbu``.

    An empty box (no shapes contributed to it -- e.g. a layer with zero
    flattened shapes) reports an all-zero dict rather than KLayout's raw
    empty-box sentinel coordinates, which are not meaningful bounds.

    Shared by ``stats.py`` and ``layers.py``, which both report per-scope
    bounding boxes in this exact shape (issue #691).
    """
    if box.empty():
        return {
            "left": 0.0,
            "bottom": 0.0,
            "right": 0.0,
            "top": 0.0,
            "width": 0.0,
            "height": 0.0,
        }
    return {
        "left": box.left * dbu,
        "bottom": box.bottom * dbu,
        "right": box.right * dbu,
        "top": box.top * dbu,
        "width": box.width() * dbu,
        "height": box.height() * dbu,
    }


def region(
    layout: kdb.Layout, cell: kdb.Cell, layer: tuple[int, int] | None
) -> kdb.Region:
    """A flattened ``Region`` for ``layer`` under ``cell`` (same flattening
    idiom ``drc.py`` uses via ``begin_shapes_rec``), or an empty ``Region``
    when ``layer`` is ``None``/absent from the stream.

    Shared by ``extract.py`` and ``components.py``, which both flatten a
    ``(layer, datatype)`` into a ``Region`` this exact way (issue #699).
    """
    # Imported lazily, matching load_layout()'s lazy `klayout.db` import.
    import klayout.db as kdb

    if layer is None:
        return kdb.Region()
    layer_index = layout.find_layer(*layer)
    if layer_index is None:
        return kdb.Region()
    return kdb.Region(cell.begin_shapes_rec(layer_index))


class ActiveIndex:
    """Bbox-indexed copy of a whole-layout region (issue #2751).

    ``(net_poly & whole_active).merged()`` visits every active polygon in the
    chip once per candidate net -- candidates x active polygons, quadratic in
    design size. Here the active polygons are loaded once into a scratch
    cell, and :meth:`intersect` pulls only those whose bounding box touches
    the net's own poly bbox through the shape tree's spatial query before
    intersecting. Active polygons outside that window cannot intersect the
    net's poly, so the result is geometrically identical to the whole-layout
    boolean (same merged polygons, same area, same ``gates[]``).

    Lives here, not in ``erc.py``, so ``erc_antenna_gf180mcu`` can share it
    without importing back into ``erc`` (issue #6975).
    """

    def __init__(self, active_region: kdb.Region) -> None:
        import klayout.db as kdb

        self._kdb = kdb
        self._layout = kdb.Layout()
        self._cell = self._layout.create_cell("ACTIVE")
        self._layer = self._layout.layer(0, 0)
        self._cell.shapes(self._layer).insert(active_region)

    def intersect(self, poly_region: kdb.Region) -> kdb.Region:
        if poly_region.is_empty():
            return poly_region
        local = self._kdb.Region(
            self._cell.begin_shapes_rec_touching(self._layer, poly_region.bbox())
        )
        return (poly_region & local).merged()


def region_expr(
    layout: kdb.Layout,
    cell: kdb.Cell,
    operand: tuple[int, int] | LayerExpr | None,
) -> kdb.Region:
    """A flattened ``Region`` for a drawn layer *or* a derived
    :class:`~klayout_tools.decks.LayerExpr` (issue #2860).

    A bare ``(layer, datatype)`` pair (or ``None``) is exactly
    :func:`region`. An expression is evaluated bottom-up: ``"and"``
    intersects every operand, ``"not"`` subtracts every later operand from
    the first. A leaf layer absent from the stream reads as an empty region,
    as it does for :func:`region` -- so an ``"and"`` over a missing layer is
    empty and a ``"not"`` of a missing layer removes nothing.
    """
    if operand is None or isinstance(operand, tuple):
        return region(layout, cell, operand)
    result = region_expr(layout, cell, operand.operands[0])
    for sub in operand.operands[1:]:
        if operand.op == "and":
            result = result & region_expr(layout, cell, sub)
        elif operand.op == "not":
            result = result - region_expr(layout, cell, sub)
        else:  # pragma: no cover - LayerExpr.__post_init__ rejects this
            raise ValueError(f"unknown LayerExpr op {operand.op!r}")
    return result


def complement_well_tie(
    active: kdb.Region,
    poly: kdb.Region,
    well: kdb.Region,
    p_implant: kdb.Region,
) -> kdb.Region:
    """Well-tie candidate diffusion derived from the *absence* of a p+
    implant (issue #2591, ``ExtractionDeck.tap_nplus_complement``):
    ``(active & well) - p_implant - poly`` -- IHP SG13G2's own
    ``general_derivations.lvs`` ``ntap`` form -- minus every merged piece
    that touches or overlaps a gate (``active & poly``).

    That last step is a deliberate, conservative divergence from the
    foundry derivation: an unimplanted piece abutting a gate is the
    source/drain of a MOS drawn without its implant, which this engine
    still recognises as a device, so promoting it to a tie would delete the
    device and short its terminals onto the well. Shared by ``extract.py``
    (flat derivation) and ``extract_abstract.py`` (abstract-cell well-tie
    bridge) so both read the identical geometry.
    """
    candidate = ((active & well) - p_implant) - poly
    if candidate.is_empty():
        return candidate
    # `not_interacting` counts edge-touching as interacting, so a piece
    # butted directly against a gate edge is dropped along with overlaps.
    return candidate.merged().not_interacting(active & poly)


def texts(
    layout: kdb.Layout, cell: kdb.Cell, layer: tuple[int, int] | None
) -> kdb.Texts:
    """A flattened ``Texts`` collection for ``layer`` under ``cell``, or empty
    when ``layer`` is ``None``/absent from the stream.

    Shared by ``extract.py`` and ``components.py`` (issue #699); see
    :func:`region`.
    """
    # Imported lazily, matching load_layout()'s lazy `klayout.db` import.
    import klayout.db as kdb

    if layer is None:
        return kdb.Texts()
    layer_index = layout.find_layer(*layer)
    if layer_index is None:
        return kdb.Texts()
    return kdb.Texts(cell.begin_shapes_rec(layer_index))


def clip_box(
    kdb_module: Any, region_um: tuple[float, float, float, float], dbu: float
) -> Any:
    """Convert a micrometre ``(left, bottom, right, top)`` window into an
    integer-dbu ``kdb.Box`` for clipping. Coordinates are rounded to the
    nearest whole database unit -- the same rounding ``drc.py`` applies to
    deck thresholds -- so a caller who authored the window in micrometres
    never needs to know the stream's dbu.

    Takes the ``klayout.db`` module itself as ``kdb_module`` (rather than
    importing it at module scope) so callers can keep their own lazy-import
    convention (see :func:`load_layout`'s docstring) -- originally
    implemented by ``ring_check.py``'s own ``_clip_box``, then duplicated
    verbatim in ``components.py`` before both were factored out here.
    """
    left, bottom, right, top = region_um
    return kdb_module.Box(
        round(left / dbu),
        round(bottom / dbu),
        round(right / dbu),
        round(top / dbu),
    )


def new_canonical_layout(dbu: float, pcell_values: dict[str, Any]) -> kdb.Layout:
    """Return a fresh ``dbu``-scaled layout whose layer indices are allocated
    in canonical ``(layer, datatype, name)`` order (issue #5499).

    ``gen._pcell_library()`` is registered once per process and its layout
    accumulates layer indices in *first-use* order across every PCell
    produced in that process. ``Layout.add_pcell_variant`` mirrors the
    library layout's layers into the fresh target layout in that same order,
    and KLayout's stream writers emit each cell's elements in layer-index
    order -- so without this, a ``mos_array`` request produced after a
    ``bjt_array`` request wrote the same geometry in a different record order
    than the same request produced first in a fresh process.

    Pre-registering every ``kdb.LayerInfo`` the request carries, before any
    PCell geometry lands in the layout, pins indices 0..N-1 to a sorted order
    that depends only on the request -- so the layer table, and therefore the
    written stream, is a function of the request alone. A param layer the
    PCell does not end up drawing on costs an empty layer in the table and
    zero bytes in the stream (GDS2 and OASIS both record geometry, not layer
    declarations).
    """
    # Imported lazily, matching load_layout()'s lazy `klayout.db` import.
    import klayout.db as kdb

    layout = kdb.Layout()
    layout.dbu = dbu

    seen: set[tuple[int, int, str]] = set()
    infos: list[kdb.LayerInfo] = []
    for value in pcell_values.values():
        if not isinstance(value, kdb.LayerInfo):
            continue
        key = (value.layer, value.datatype, value.name)
        if key in seen:
            continue
        seen.add(key)
        infos.append(value)

    for info in sorted(infos, key=lambda i: (i.layer, i.datatype, i.name)):
        layout.layer(info)

    return layout


def write_layout(layout: kdb.Layout, path: str, error_cls: type[Exception]) -> None:
    """Write ``layout`` to ``path`` in the format its extension names, reproducibly.

    A name KLayout cannot resolve keeps the GDS2 default rather than raising (#9578).

    KLayout's zero-arg ``Layout.write(path)`` overload defaults to stamping
    the GDS2 ``BGNLIB``/``BGNSTR`` timestamp records with the current
    wall-clock time, so two runs of the same generator with identical inputs
    produce byte-different streams (#320). This helper always passes a
    ``SaveLayoutOptions`` with ``gds2_write_timestamps = False`` instead, so
    those fields are written as zero -- the usual convention for generated
    GDSII, and a no-op for non-GDS2 output formats (e.g. OASIS).

    It also sets ``write_context_info = False`` (issue #5499). KLayout
    otherwise appends a ``$$$CONTEXT_INFO$$$`` structure naming the library
    and PCell behind any proxy cell in ``layout`` (e.g. ``LIB=
    klt_gen_reference`` / ``PCELL=mos_array`` for a ``klt gen`` block), and a
    reader that has that library registered -- ``klt gen-compose`` reading a
    ``klt gen`` block back in the same process, say -- re-links the cell to
    the *live* library instead of using the geometry in the file. The
    re-linked cell then re-inherits the library layout's process-global layer
    order, which depends on what else ran earlier in that process, so the
    composed stream stops being a function of its own inputs. klt writes
    product streams, not editable PCell sources: nothing in this repo reads
    PCell context back out of a klt-written stream, and every caller here
    wants the geometry it just built, reproducibly.

    Raises ``error_cls`` (constructed with a single message string) if the
    write fails (e.g. an unwritable path or unrecognised format)."""
    import klayout.db as kdb  # lazy, matching load_layout()

    options = kdb.SaveLayoutOptions()
    options.gds2_write_timestamps = False
    options.write_context_info = False
    try:
        write_stream(layout, path, options)
    except Exception as exc:  # klayout raises RuntimeError for bad formats/paths
        raise error_cls(f"could not write output '{path}': {exc}") from exc
