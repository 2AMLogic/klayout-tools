"""Render per-layer PNG images from a GDSII/OASIS stream.

Pure library: :func:`render_report` returns plain Python data (a ``dict`` of
JSON-serialisable primitives) and never prints, mirroring ``layers.py``.
Serialisation and human-readable formatting live in the CLI command module so
this function stays reusable (e.g. by a future MCP server or the gallery
site's content pipeline, #62).

Headless invariant: uses the pip ``klayout`` package's ``klayout.lay``
module, whose ``LayoutView`` renders offscreen without a GUI, Qt display, or
X server -- no ``xvfb`` required. Runnable in CI.
"""

from __future__ import annotations

import os
import re
from typing import TYPE_CHECKING, Any

from .layers import LayersError, layers_report
from .render_exclude import load_view_layout
from .render_fit import FIT_LAYOUT, FIT_MODES, set_viewport
from .render_palette import LayerNodes, check_layer_props_path, index_layer_nodes

if TYPE_CHECKING:
    import klayout.lay as lay

#: Default render dimensions in pixels, chosen for gallery-thumbnail use.
DEFAULT_WIDTH = 1024
DEFAULT_HEIGHT = 768

#: Filename pattern this module owns inside an output directory -- used to
#: clear stale renders (e.g. from a layer set that shrank on re-render)
#: without touching files this command didn't write.
_OWNED_FILENAME_RE = re.compile(r"^(-?\d+_-?\d+|overview)\.png$")

#: Filename of the all-layers composite image.
OVERVIEW_FILENAME = "overview.png"

#: Supersampling factors ``oversampling`` accepts (issue #9382), passed to
#: ``LayoutView.save_image_with_options``. Its docstring lists 1-3, but 4
#: renders a distinct image on the pinned klayout, so it stays in range.
OVERSAMPLING_VALUES = (1, 2, 3, 4)

#: Hex ``#rrggbb`` (or ``#rgb``) color accepted by ``--background``.
_BACKGROUND_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")


class RenderError(Exception):
    """Raised when a layout cannot be rendered.

    The CLI turns this into a clean stderr message + exit code 1, never a
    traceback.
    """


def _layer_image_filename(layer: int, datatype: int) -> str:
    """The deterministic, downstream-parseable filename for one layer's PNG."""
    return f"{layer}_{datatype}.png"


def render_report(
    path: str,
    output_dir: str | None = None,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    background: str = "#ffffff",
    top: str | None = None,
    layers: list[tuple[int, int]] | None = None,
    bbox: tuple[float, float, float, float] | None = None,
    labels: bool = True,
    fit: str = FIT_LAYOUT,
    oversampling: int = 1,
    margin_um: float = 0.0,
    lyp: str | None = None,
    overview_only: bool = False,
    exclude_cells: list[str] | None = None,
    exclude_datatypes: list[int] | None = None,
) -> dict[str, Any]:
    """Render one PNG per non-empty layer of a GDSII or OASIS stream.

    KLayout auto-detects the stream format on read, so both ``.gds`` and
    ``.oas`` inputs are handled by the same code path.

    Args:
        path: path to a GDSII or OASIS layout file.
        output_dir: directory to write PNGs into. Defaults to a ``renders/``
            subdirectory next to the input file (i.e. ``<file-dir>/renders/``)
            -- so a layout at ``<block>/output/<name>.gds`` (the convention
            the gallery content pipeline, #62, is expected to follow) renders
            to ``<block>/output/renders/`` with no block-specific logic.
        width: image width in pixels (must be positive).
        height: image height in pixels (must be positive).
        background: canvas color as a ``#rrggbb``/``#rgb`` hex string.
        layers: optional set of ``(layer, datatype)`` pairs to restrict
            rendering to (issue #673). ``None`` (the default) renders every
            non-empty layer, unchanged from before this option existed. When
            given, only layers whose pair is in this set are written to a
            PNG (and included in the all-layers ``overview.png`` composite)
            -- every other layer still appears in ``layers[]`` with
            ``rendered: false, path: null``, exactly like a declared-but-
            empty layer. An empty list is rejected (see below); a pair
            absent from the stream simply matches nothing.
        bbox: optional ``(left, bottom, right, top)`` physical crop window in
            micrometres (issue #673). ``None`` (the default) fits the whole
            layout, unchanged from before this option existed. When given,
            the viewport is set via ``LayoutView.zoom_box()`` instead of
            ``zoom_fit()`` -- which already expands the requested box to the
            output image's pixel aspect ratio rather than stretching it (see
            ``actual_extent`` below), so no manual aspect-ratio math is
            needed here.
        labels: draw text labels (issue #8729). ``True`` (the default) is
            unchanged from before this option existed; ``False`` sets
            KLayout's ``text-visible`` display option off, so label glyphs
            neither overprint each other nor spill past the die outline.
            Display only -- the stream, the layer table and ``layers[]``
            shape counts are unaffected.
        fit: how the viewport is chosen when ``bbox`` is omitted (issue
            #8729): ``"layout"`` (the default, unchanged) uses
            ``zoom_fit()``; ``"geometry"`` zooms to the bounding box of the
            non-text shapes reachable from the rendered cell, padded to the
            image aspect ratio exactly as ``bbox`` is. A layout with no
            non-text shapes falls back to ``zoom_fit()``. Ignored when
            ``bbox`` is given -- an explicit crop always wins.
        oversampling: supersampling factor for every output pixel, one of
            1-4 (issue #9382). ``1`` (the default, unchanged) is KLayout's
            plain ``save_image`` output, byte for byte; higher values make
            it average more samples per pixel, so sub-micron routes stay
            legible on a full-die render, at a run-time cost. The image
            stays ``width x height``.
        margin_um: micrometres of empty frame added on all four sides of the
            viewport (issue #9382). ``0.0`` (the default, unchanged) keeps
            every fit path exactly as before this option existed. A positive
            value is added to the *unpadded* box of the chosen path -- the
            ``bbox`` request, the ``"geometry"`` box, or for ``"layout"`` the
            rendered cell's own bounding box (the ``top`` cell when given) --
            before the image's aspect padding, so the frame grows on the
            binding axis and stays centred. Must not be negative.
        lyp: optional path to a KLayout ``.lyp`` layer-properties file (issue
            #9380), applied to the headless view once the layout has loaded.
            Its fill and frame colors, draw order, stipple, transparency and
            visibility are honored exactly as KLayout's GUI would display
            them; layers the file does not cover keep KLayout's defaults.
            ``None`` (the default) renders with those defaults, unchanged.
            ``layers`` narrows what the palette shows but never widens it: a
            layer the palette hides -- itself, or through a hidden group --
            is left out of ``overview.png`` and gets no per-layer PNG even
            when selected. A missing, unreadable or malformed file is a
            :class:`RenderError` naming the path, raised before any earlier
            image is touched.
        overview_only: write ``overview.png`` alone and skip every per-layer
            PNG (issue #9380). ``False`` (the default) is unchanged. The
            report still lists every layer with its stream shape count, each
            ``rendered: false, path: null``, and ``rendered_count`` is ``0``;
            stale per-layer PNGs from an earlier render into the same
            directory are removed as usual.
        exclude_cells, exclude_datatypes: display-only decluttering (issue
            #9381): cell-name globs and datatypes dropped from the in-memory
            copy before it is shown; ``layers[]`` keeps the on-disk shape
            counts. See :func:`~klayout_tools.render_exclude.load_view_layout`.

    Besides the per-layer PNGs, an all-layers composite is written as
    ``overview.png`` -- the "what does this block look like" image (gallery
    thumbnails, agent quick-looks). When ``layers`` is given, the overview
    only shows the selected layers too, so it stays consistent with what was
    actually asked for rather than leaking unrequested geometry.

    Returns a dict matching the documented JSON schema (see
    ``docs/cli/render.md``)::

        {
            "schema_version": 1,
            "file": <path as provided>,
            "output_dir": <resolved output directory, absolute or as derived>,
            "width": <int>,
            "height": <int>,
            "background": <hex color, str>,
            "overview": <path to the all-layers composite PNG>,
            "layer_count": <number of layers in the stream, int>,
            "rendered_count": <number of per-layer PNGs written, int>,
            "requested_layers": [[layer, datatype], ...] | None,
            "requested_bbox": {"left": float, "bottom": float,
                                "right": float, "top": float} | None,
            "actual_extent": {"left": float, "bottom": float,
                               "right": float, "top": float},
            "labels": bool,
            "fit": "layout" | "geometry",
            "oversampling": int,
            "margin_um": float,
            "exclude_cells": [<glob>, ...],
            "exclude_datatypes": [<int>, ...],
            "layers": [
                {
                    "layer": int,
                    "datatype": int,
                    "name": str | None,
                    "shapes": int,
                    "annotation": bool,
                    "path": <path to the PNG, or None if not rendered>,
                    "rendered": bool,
                },
                ...
            ],
        }

    ``schema_version`` is versioned independently per command (see
    ``docs/json-contract.md``); it starts at ``1``. ``requested_layers``,
    ``requested_bbox``, and ``actual_extent`` are additive fields (issue
    #673) -- no ``schema_version`` bump, per ``docs/json-contract.md``;
    so are the echoed display options ``labels``, ``fit`` (issue #8729),
    ``oversampling`` and ``margin_um`` (issue #9382), ``exclude_cells`` and
    ``exclude_datatypes`` (issue #9381). ``lyp`` and ``overview_only`` add
    no field (issue #9380): the first changes only what is drawn, the
    second is read from ``rendered_count: 0`` with every ``rendered: false``.

    Layers reporting ``shapes: 0`` (declared but empty -- see
    ``layers_report()``), excluded by a caller-supplied ``layers`` set, or
    hidden by ``lyp``, are listed but not rendered (``rendered: false``,
    ``path: null``): an isolated render of an empty, unselected or hidden
    layer is either blank or not what was asked for, neither of which is
    worth the render cost. With ``overview_only`` every layer is listed that
    way.

    Each ``layers[]`` entry's ``annotation`` field is passed straight through
    from ``layers_report()`` -- see its docstring -- so a layer in the
    reserved 990-999 range is still named as such here, even if it happens
    to carry shapes and gets rendered.

    ``top`` (issue #554) restricts the render to one named top cell's own
    hierarchy instead of the whole stream (today's default, unchanged when
    omitted): the per-layer ``shapes``/render-or-skip decision comes from
    ``layers_report(path, top=top)`` (already scoped, see its docstring),
    and the offscreen ``LayoutView``'s active cellview is switched to
    ``top`` before rendering (``CellView.set_cell_name``) so
    ``max_hier``/``zoom_fit`` -- and therefore both the overview and every
    per-layer PNG -- only draw geometry reachable from that cell. A named
    cell absent from the stream is a :class:`RenderError`, matching
    ``klt ring-check --top``.

    Raises :class:`RenderError` if the file is missing, unreadable, not a
    recognisable layout stream, ``top`` names a cell absent from the
    stream, ``width``/``height`` is not positive, ``layers`` is an empty
    (but non-``None``) list, ``bbox`` does not satisfy
    ``right > left and top > bottom``, ``oversampling`` is not one of 1-4,
    ``margin_um`` is negative, or ``lyp`` is missing, not a readable regular
    file, or not a layer-properties file KLayout can parse, or an exclusion
    is malformed or removes every cell that would be rendered.
    """
    _validate_render_args(
        width, height, background, fit, layers, bbox, oversampling, margin_um
    )

    try:
        report = layers_report(path, top=top)
    except LayersError as exc:
        raise RenderError(str(exc)) from exc
    if lyp is not None:
        check_layer_props_path(lyp, RenderError)

    resolved_output_dir = output_dir or os.path.join(
        os.path.dirname(os.path.abspath(path)), "renders"
    )
    os.makedirs(resolved_output_dir, exist_ok=True)

    # Imported lazily, mirroring layers.py's lazy `klayout.db` import, so
    # `klt --version` and argument parsing don't pay the module's load cost.
    import klayout.lay as lay

    selected_pairs = set(layers) if layers is not None else None

    view = lay.LayoutView()
    subject = f"layout '{path}'"
    try:
        view.set_config("background-color", background)
        view.set_config("text-visible", "true" if labels else "false")
        load_view_layout(view, path, top, exclude_cells, exclude_datatypes, RenderError)
        if lyp is not None:
            subject = f"layer properties file '{lyp}'"
            view.load_layer_props(lyp)
    except RenderError:
        view.destroy()
        raise
    except Exception as exc:  # klayout raises RuntimeError for bad/unknown input
        view.destroy()
        raise RenderError(f"could not read {subject}: {exc}") from exc

    _clear_owned_files(resolved_output_dir)

    try:
        actual_extent = _prepare_view(view, top, width, height, bbox, fit, margin_um)
        nodes = index_layer_nodes(view, selected_pairs)
        overview_path = _render_overview(
            view, nodes, resolved_output_dir, width, height, oversampling
        )
        if overview_only:
            rendered = [
                {**entry, "path": None, "rendered": False} for entry in report["layers"]
            ]
        else:
            rendered = _render_per_layer(
                view,
                nodes,
                report["layers"],
                resolved_output_dir,
                width,
                height,
                oversampling,
            )
    finally:
        view.destroy()

    return {
        "schema_version": 1,
        "file": path,
        "output_dir": resolved_output_dir,
        "width": width,
        "height": height,
        "background": background,
        "overview": overview_path,
        "layer_count": report["layer_count"],
        "rendered_count": sum(1 for entry in rendered if entry["rendered"]),
        "requested_layers": (
            [[layer, datatype] for layer, datatype in layers]
            if layers is not None
            else None
        ),
        "requested_bbox": (
            {
                "left": bbox[0],
                "bottom": bbox[1],
                "right": bbox[2],
                "top": bbox[3],
            }
            if bbox is not None
            else None
        ),
        "actual_extent": actual_extent,
        "labels": labels,
        "fit": fit,
        "oversampling": oversampling,
        "margin_um": margin_um,
        "exclude_cells": list(exclude_cells or []),
        "exclude_datatypes": list(exclude_datatypes or []),
        "layers": rendered,
    }


def _validate_render_args(
    width: int,
    height: int,
    background: str,
    fit: str,
    layers: list[tuple[int, int]] | None,
    bbox: tuple[float, float, float, float] | None,
    oversampling: int = 1,
    margin_um: float = 0.0,
) -> None:
    if width <= 0 or height <= 0:
        raise RenderError(f"invalid image size: {width}x{height}")
    if not _BACKGROUND_RE.match(background):
        raise RenderError(
            f"invalid background color '{background}' (expected #rrggbb or #rgb)"
        )
    if fit not in FIT_MODES:
        raise RenderError(
            f"invalid fit mode '{fit}' (expected one of: {', '.join(FIT_MODES)})"
        )
    if layers is not None and not layers:
        raise RenderError("--layers must contain at least one layer")
    if bbox is not None:
        bbox_left, bbox_bottom, bbox_right, bbox_top = bbox
        if bbox_right <= bbox_left or bbox_top <= bbox_bottom:
            raise RenderError(
                "invalid --bbox: right/top must exceed left/bottom, got "
                f"({bbox_left}, {bbox_bottom}, {bbox_right}, {bbox_top})"
            )
    if oversampling not in OVERSAMPLING_VALUES:
        raise RenderError(
            f"invalid --oversampling {oversampling!r} (expected one of: "
            f"{', '.join(str(value) for value in OVERSAMPLING_VALUES)})"
        )
    if not margin_um >= 0:
        raise RenderError(f"invalid --margin-um: must be >= 0, got {margin_um!r}")


def _prepare_view(
    view: lay.LayoutView,
    top: str | None,
    width: int,
    height: int,
    bbox: tuple[float, float, float, float] | None,
    fit: str,
    margin_um: float = 0.0,
) -> dict[str, float]:
    """Select the hierarchy and return the extent KLayout actually displays."""
    if top is not None:
        # `layers_report(path, top=top)` above already validated `top`
        # exists in this same stream, so this is not expected to fail --
        # checked anyway (`cellview.cell is None` on an unknown name)
        # rather than trusting that invariant silently, since a render
        # against every cell in the stream instead of a nonexistent
        # `--top` would be a silent wrong-answer, not a loud failure.
        cellview = view.cellview(0)
        cellview.set_cell_name(top)
        if cellview.cell is None:
            raise RenderError(f"top cell not found in stream: {top}")

    view.add_missing_layers()
    view.max_hier()
    view.resize(width, height)
    set_viewport(view, bbox, fit, margin_um)

    actual_box = view.box()
    return {
        "left": actual_box.left,
        "bottom": actual_box.bottom,
        "right": actual_box.right,
        "top": actual_box.top,
    }


def _save_image(
    view: lay.LayoutView,
    path: str,
    width: int,
    height: int,
    subject: str,
    oversampling: int,
) -> None:
    try:
        view.save_image_with_options(path, width, height, 0, oversampling, 0.0)
    except Exception as exc:
        raise RenderError(f"could not render {subject}: {exc}") from exc


def _render_overview(
    view: lay.LayoutView,
    nodes: LayerNodes,
    output_dir: str,
    width: int,
    height: int,
    oversampling: int,
) -> str:
    path = os.path.join(output_dir, OVERVIEW_FILENAME)
    _save_image(view, path, width, height, "overview", oversampling)
    # Start each per-layer capture with only its own display nodes visible.
    for group in nodes.values():
        for shown in group:
            shown.node.visible = False
    return path


def _render_per_layer(
    view: lay.LayoutView,
    nodes: LayerNodes,
    entries: list[dict[str, Any]],
    output_dir: str,
    width: int,
    height: int,
    oversampling: int,
) -> list[dict[str, Any]]:
    rendered = []
    for entry in entries:
        pair = (entry["layer"], entry["datatype"])
        matches = [shown.node for shown in nodes.get(pair, []) if shown.shown]
        if entry["shapes"] == 0 or not matches:
            rendered.append({**entry, "path": None, "rendered": False})
            continue
        for node in matches:
            node.visible = True

        layer, datatype = pair
        path = os.path.join(output_dir, _layer_image_filename(layer, datatype))
        _save_image(
            view, path, width, height, f"layer {layer}/{datatype}", oversampling
        )
        for node in matches:
            node.visible = False
        rendered.append({**entry, "path": path, "rendered": True})
    return rendered


def _clear_owned_files(output_dir: str) -> None:
    """Remove PNGs this command previously wrote to *output_dir*.

    Only removes files matching this module's own ``<layer>_<datatype>.png``
    naming pattern, so a re-render (e.g. after a layer was removed from the
    design) doesn't leave a stale image behind, without touching any other
    file a caller may have placed in the same directory.
    """
    try:
        entries = os.listdir(output_dir)
    except OSError:
        return
    for name in entries:
        if _OWNED_FILENAME_RE.match(name):
            try:
                os.remove(os.path.join(output_dir, name))
            except OSError:
                pass
