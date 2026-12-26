"""List the individual records of a GDSII/OASIS stream (issue #9529).

``klt cells``/``klt layers``/``klt stats`` report totals; this is the
per-record view -- every shape with its bounding box, every text label with its
position and every instance with its transform -- so a caller can treat a
macro's geometry as obstacles, map its pin labels to ports or read back how a
composition placed each cell without hand-rolling a GDSII reader.

Pure library: :func:`inspect_report` returns plain JSON-serialisable data and
never prints; serialisation lives in ``cli/inspect_cmd.py``. The contract --
fields, sort order, transform semantics -- is documented once, in
``docs/cli/inspect.md``.

Transforms follow GDSII: reflect about x (``reflect_x``), rotate by ``angle``
degrees counter-clockwise, magnify by ``magnification``, translate to
``origin_um``. Under ``flattened`` they are composed down the hierarchy in the
layout's integer database units, exactly as KLayout's own recursive iterator
does, so every coordinate is database units times ``dbu_um`` and a record under
a magnified instance is rounded to the database unit.

Named ``stream_inspect`` rather than ``inspect`` so the package ships no
top-level module able to shadow the standard library's :mod:`inspect`.

Headless invariant: uses the pip ``klayout`` package's batch database API
(``klayout.db``) only -- no GUI, no Qt. Runnable in CI.
"""

from __future__ import annotations

from typing import Any

from ._c_stdout import native_stdout_to_stderr
from ._jsonnum import is_finite_number, is_int
from ._layout import load_layout, resolve_top_cell
from ._region_box import region_box

#: Default cap on the entries returned per array. ``max_items=0`` lifts it.
DEFAULT_MAX_ITEMS = 10_000

#: An angle this close to a quarter turn is reported as the exact quarter
#: turn, so a stream's ``450`` reads ``90.0`` and not ``89.99999999999999``.
_QUARTER_TURN_EPS_DEG = 1e-9


class InspectError(Exception):
    """Raised when a stream cannot be inspected: an unreadable file, a
    ``cell``/``top`` absent from the stream, a ``layers`` entry the stream
    does not carry, or a malformed ``window_um``/``max_items``. The CLI turns
    this into a clean stderr message + exit code 1, never a traceback.
    """


def inspect_report(
    path: str,
    *,
    top: str | None = None,
    cell: str | None = None,
    layers: list[tuple[int, int]] | None = None,
    window_um: tuple[float, float, float, float] | None = None,
    shapes: bool = True,
    labels: bool = True,
    instances: bool = True,
    flattened: bool = False,
    max_items: int = DEFAULT_MAX_ITEMS,
) -> dict[str, Any]:
    """List the shapes, text labels and instance placements of ``path``.

    Exactly one cell is described: ``cell`` (anywhere in the stream) when
    given, else ``top``, else the stream's sole top cell; an ambiguous or
    missing top cell raises :class:`InspectError` with ``klt clip``'s wording.
    Without ``flattened`` the report holds that cell's own records; with it,
    every record of the cell's subtree in the described cell's frame, arrays
    expanded.

    ``layers`` keeps shapes and labels on those ``(layer, datatype)`` pairs
    only (instances have no layer); a pair the stream carries nowhere raises
    :class:`InspectError`, one the described cell does not draw on is empty.
    ``window_um`` is a ``(left, bottom, right, top)`` micrometre crop in the
    reported frame, rounded to the database unit: a record is kept when its
    box is not disjoint from it -- a label's box is its anchor, an instance's
    box is its placed child cell's box -- and nothing is clipped geometrically.

    ``shapes``/``labels``/``instances`` select the arrays (at least one). Each
    returned array holds at most ``max_items`` entries, the smallest in sort
    order (``0`` keeps all); ``<kind>_count`` is always the full count and
    ``truncated`` says whether any returned array was cut.

    Returns a dict matching the schema ``docs/cli/inspect.md`` documents::

        {"schema_version": 1, "file": ..., "cell": ..., "flattened": bool,
         "dbu_um": ..., "layers": [[layer, datatype], ...] | None,
         "window_um": [left, bottom, right, top] | None, "max_items": int,
         "truncated": bool, "<kind>_count": int, "<kind>s": [...]}

    The three ``<kind>_count``/``<kind>s`` pairs are present only for the
    selected kinds, each array sorted by the key that page documents.

    Raises :class:`InspectError` for a missing/unreadable input, both of
    ``cell``/``top`` given or either absent from the stream, an unknown layer,
    a malformed or degenerate window, a negative ``max_items``, or no kind.
    """
    _validate_layers(layers)
    _validate_window(window_um)
    if top is not None and cell is not None:
        raise InspectError("exactly one of top and cell may be given")
    if not (shapes or labels or instances):
        raise InspectError("no record kind selected: pass shapes, labels or instances")
    if max_items < 0:
        raise InspectError(f"max_items must be >= 0 (0 = no cap), got {max_items}")

    import klayout.db as kdb  # lazily, as load_layout() does

    # KLayout writes a reader's `Warning:` lines to file descriptor 1; sent
    # to stderr, stdout stays exactly the JSON document under --format json.
    with native_stdout_to_stderr():
        layout = load_layout(path, InspectError)
    target = _resolve_cell(layout, path, top, cell)
    dbu = layout.dbu
    walk = _Walk(
        layout,
        kdb,
        dbu=dbu,
        layer_table=_selected_layers(layout, path, layers),
        window=_window_box(kdb, window_um, dbu),
        shapes=shapes,
        labels=labels,
        instances=instances,
        max_items=max_items,
    )
    walk.run(target, flattened)
    return walk.report(
        path,
        cell_name=target.name,
        layers=layers,
        window_um=window_um,
        flattened=flattened,
    )


def _validate_layers(layers: list[tuple[int, int]] | None) -> None:
    for pair in layers or ():
        shaped = isinstance(pair, (tuple, list)) and len(pair) == 2
        if not shaped or not all(is_int(value) and value >= 0 for value in pair):
            raise InspectError(
                f"layers entries must be (layer, datatype) pairs of "
                f"non-negative integers, got {pair!r}"
            )


def _validate_window(window_um: tuple[float, float, float, float] | None) -> None:
    """Reject a window that is not four finite numbers with some area."""
    if window_um is None:
        return
    try:
        values = tuple(window_um)
    except TypeError:
        values = ()
    if len(values) != 4 or not all(is_finite_number(value) for value in values):
        raise InspectError(
            "--window must be four finite numbers [left, bottom, right, top] "
            f"in micrometres, got {window_um!r}"
        )
    left, bottom, right, top = values
    if right <= left or top <= bottom:
        raise InspectError(
            "--window must have right > left and top > bottom, got "
            f"[{left}, {bottom}, {right}, {top}]"
        )


def _window_box(
    kdb: Any, window_um: tuple[float, float, float, float] | None, dbu: float
) -> Any:
    """The window as an integer database-unit ``Box``, or ``None``.

    A window with area in micrometres can still round to zero width or height
    at the layout's database unit; that is refused with ``klt clip --region``'s
    own wording rather than silently cropping to a slice.
    """
    if window_um is None:
        return None
    box = region_box(kdb, window_um, dbu, InspectError, "--window")
    if box.width() <= 0 or box.height() <= 0:
        left, bottom, right, top = window_um
        raise InspectError(
            f"--window [{left}, {bottom}, {right}, {top}] rounds to "
            f"zero width or height at this layout's dbu={dbu} -- widen "
            "the window or use a finer-dbu input"
        )
    return box


def _resolve_cell(layout: Any, path: str, top: str | None, cell: str | None) -> Any:
    """The one cell to describe: ``cell`` by name, else the resolved top cell."""
    if cell is None:
        return resolve_top_cell(layout, top, InspectError, path=path)
    target = layout.cell(cell)
    if target is None:
        raise InspectError(f"cell '{cell}' not found in '{path}'")
    return target


def _selected_layers(
    layout: Any, path: str, layers: list[tuple[int, int]] | None
) -> list[tuple[int, Any]]:
    """``[(layer index, LayerInfo)]`` to walk: the whole layer table, or
    every index carrying one of the requested pairs."""
    table = [(index, layout.get_info(index)) for index in layout.layer_indexes()]
    if layers is None:
        return table
    selected: list[tuple[int, Any]] = []
    for layer, datatype in sorted(set(layers)):
        matches = [
            entry
            for entry in table
            if (entry[1].layer, entry[1].datatype) == (layer, datatype)
        ]
        if not matches:
            raise InspectError(f"layer {layer}/{datatype} not found in '{path}'")
        selected.extend(matches)
    return selected


class _TopK:
    """The ``limit`` smallest entries by key out of everything :meth:`add` saw.

    A capped collector sorts and cuts its list whenever it grows past four
    times ``limit``, so the cap bounds the walk's memory as well as the
    response; ``limit`` 0 keeps every entry. :attr:`count` counts every entry
    added, cut or not.
    """

    def __init__(self, limit: int) -> None:
        self.count = 0
        self.limit = limit
        self._entries: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    def add(self, key: tuple[Any, ...], entry: dict[str, Any]) -> None:
        self.count += 1
        self._entries.append((key, entry))
        if self.limit and len(self._entries) > 4 * self.limit:
            self._entries.sort(key=lambda item: item[0])
            del self._entries[self.limit :]

    def entries(self) -> list[dict[str, Any]]:
        """The kept entries, smallest key first."""
        ordered = sorted(self._entries, key=lambda item: item[0])
        if self.limit:
            del ordered[self.limit :]
        return [entry for _, entry in ordered]

    def truncated(self) -> bool:
        return bool(self.limit) and self.count > self.limit


class _Walk:
    """One traversal of the described cell, collecting the three arrays.

    Every transform is an ``ICplxTrans`` in database units and every box an
    integer ``Box``: the frame a child is reached in is the product of the
    instance transforms on the path to it, which is the same product KLayout's
    own recursive iterator applies.
    """

    def __init__(
        self,
        layout: Any,
        kdb: Any,
        *,
        dbu: float,
        layer_table: list[tuple[int, Any]],
        window: Any,
        shapes: bool,
        labels: bool,
        instances: bool,
        max_items: int,
    ) -> None:
        self.layout = layout
        self.kdb = kdb
        self.dbu = dbu
        self.layer_table = layer_table
        self.window = window
        self.shapes = shapes
        self.labels = labels
        self.instances = instances
        self.shape_items = _TopK(max_items)
        self.label_items = _TopK(max_items)
        self.instance_items = _TopK(max_items)

    def run(self, target: Any, flattened: bool) -> None:
        """Collect ``target``'s own records, or its whole subtree's."""
        identity = self.kdb.ICplxTrans()
        if not flattened:
            self._own_records(target, identity)
            if self.instances:
                for inst in target.each_inst():
                    self._record(inst)
            return
        pending = [(target, identity)]
        while pending:
            cell, context = pending.pop()
            self._own_records(cell, context)
            for inst in cell.each_inst():
                child = self.layout.cell(inst.cell_index)
                for element in inst.cell_inst.each_cplx_trans():
                    placed = context * element
                    if self.instances:
                        self._placement(child, placed)
                    pending.append((child, placed))

    def _own_records(self, cell: Any, context: Any) -> None:
        if not (self.shapes or self.labels):
            return
        for layer_index, info in self.layer_table:
            for shape in cell.shapes(layer_index).each():
                if shape.is_text():
                    if self.labels:
                        self._label(shape.text, info, context)
                elif self.shapes:
                    self._shape(shape, info, context)

    def _shape(self, shape: Any, info: Any, context: Any) -> None:
        box = self._box(shape, context)
        if not self._kept(box):
            return
        key = (info.layer, info.datatype, box.left, box.bottom, box.right, box.top)
        self.shape_items.add(
            key,
            {
                "layer": info.layer,
                "datatype": info.datatype,
                "bbox_um": _bbox_um(box, self.dbu),
            },
        )

    def _box(self, shape: Any, context: Any) -> Any:
        """The shape's bounding box in the reported frame, in database units.

        An axis-aligned transform maps the box exactly; any other rotation
        needs the outline, whose box can be smaller than the rotated box.
        """
        if context.is_ortho():
            return shape.bbox().transformed(context)
        return shape.polygon.transformed(context).bbox()

    def _label(self, text: Any, info: Any, context: Any) -> None:
        point = context * self.kdb.Point(text.x, text.y)
        if not self._kept(self.kdb.Box(point, point)):
            return
        self.label_items.add(
            (info.layer, info.datatype, text.string, point.x, point.y),
            {
                "layer": info.layer,
                "datatype": info.datatype,
                "text": text.string,
                "x_um": point.x * self.dbu,
                "y_um": point.y * self.dbu,
            },
        )

    def _record(self, inst: Any) -> None:
        """One placement record of the described cell: an SREF as placed, an
        AREF as the record plus its column/row grid."""
        if self.window is not None and not self._kept(inst.cell_inst.bbox(self.layout)):
            return
        entry = _placement_fields(
            self.layout.cell(inst.cell_index).name, inst.cplx_trans, self.dbu
        )
        if inst.is_regular_array():
            entry.update(_grid_fields(inst, self.dbu))
        self.instance_items.add(_instance_key(entry), entry)

    def _placement(self, child: Any, placed: Any) -> None:
        """One placed element of a flattened instance, in the reported frame.
        ``Cell.bbox()`` is cached, so asking per placement is cheap."""
        if self.window is not None and not self._kept(child.bbox().transformed(placed)):
            return
        entry = _placement_fields(child.name, placed, self.dbu)
        self.instance_items.add(_instance_key(entry), entry)

    def _kept(self, box: Any) -> bool:
        """Whether an integer ``Box`` passes the window: a record without a
        box (an empty child cell) never does."""
        return self.window is None or (not box.empty() and box.touches(self.window))

    def report(
        self,
        path: str,
        *,
        cell_name: str,
        layers: list[tuple[int, int]] | None,
        window_um: tuple[float, float, float, float] | None,
        flattened: bool,
    ) -> dict[str, Any]:
        report: dict[str, Any] = {
            "schema_version": 1,
            "file": path,
            "cell": cell_name,
            "flattened": flattened,
            "dbu_um": self.dbu,
            "layers": [list(pair) for pair in sorted(set(layers))]
            if layers is not None
            else None,
            "window_um": [float(value) for value in window_um]
            if window_um is not None
            else None,
            "max_items": self.shape_items.limit,
            "truncated": False,
        }
        for wanted, items, kind in (
            (self.shapes, self.shape_items, "shape"),
            (self.labels, self.label_items, "label"),
            (self.instances, self.instance_items, "instance"),
        ):
            if not wanted:
                continue
            report["truncated"] = report["truncated"] or items.truncated()
            report[f"{kind}_count"] = items.count
            report[f"{kind}s"] = items.entries()
        return report


def _placement_fields(name: str, trans: Any, dbu: float) -> dict[str, Any]:
    """The transform half of an ``instances[]`` entry from a database-unit
    ``ICplxTrans``. ``mirror_y`` is the derived convenience for a mirror
    about y: a reflection about x followed by a 180 degree rotation.
    """
    angle = _angle(trans.angle)
    reflect_x = bool(trans.is_mirror())
    return {
        "cell": name,
        "origin_um": [trans.disp.x * dbu, trans.disp.y * dbu],
        "magnification": trans.mag,
        "angle": angle,
        "reflect_x": reflect_x,
        "mirror_y": reflect_x and angle == 180.0,
    }


def _grid_fields(inst: Any, dbu: float) -> dict[str, Any]:
    """An AREF record's two axes as ``columns``/``rows``.

    KLayout keeps no fixed "column" axis -- the same array is read with its
    axes swapped from GDSII and from OASIS -- so they are ordered by pitch
    vector, a one-element axis last, and one array reads the same from either
    format. A one-element axis has no pitch and reports zero.
    """
    axes = sorted(
        ((int(inst.na), inst.a), (int(inst.nb), inst.b)),
        key=lambda axis: (axis[0] <= 1, axis[1].x, axis[1].y),
    )
    (columns, column_pitch), (rows, row_pitch) = axes
    return {
        "columns": columns,
        "column_pitch_um": _pitch_um(column_pitch, columns, dbu),
        "rows": rows,
        "row_pitch_um": _pitch_um(row_pitch, rows, dbu),
    }


def _pitch_um(pitch: Any, count: int, dbu: float) -> list[float]:
    if count <= 1:
        return [0.0, 0.0]
    return [pitch.x * dbu, pitch.y * dbu]


def _instance_key(entry: dict[str, Any]) -> tuple[Any, ...]:
    return (
        entry["cell"],
        *entry["origin_um"],
        entry["magnification"],
        entry["angle"],
        entry["reflect_x"],
        entry["mirror_y"],
        entry.get("columns", 1),
        entry.get("rows", 1),
        *entry.get("column_pitch_um", (0.0, 0.0)),
        *entry.get("row_pitch_um", (0.0, 0.0)),
    )


def _bbox_um(box: Any, dbu: float) -> dict[str, float]:
    return {
        "left": box.left * dbu,
        "bottom": box.bottom * dbu,
        "right": box.right * dbu,
        "top": box.top * dbu,
    }


def _angle(degrees: float) -> float:
    """A rotation in ``[0, 360)``, snapped to the exact quarter turn it is
    within :data:`_QUARTER_TURN_EPS_DEG` of."""
    angle = degrees % 360.0
    quarter = round(angle / 90.0) * 90.0
    if abs(angle - quarter) < _QUARTER_TURN_EPS_DEG:
        angle = quarter % 360.0
    return angle + 0.0
