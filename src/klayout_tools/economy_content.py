"""Content-layer selection for ``klt economy --content-layers`` (issue #9940).

The top-level utilization and whitespace figures take the union of every
drawn layer under the top cell. A macro that carries a boundary or ``areaid``
rectangle over its whole bounding box, or a blanket well/implant layer, has
that union equal to its bounding box: ``utilization`` reads ``1.0`` and no
empty region exists, so every AREA-EFF bound passes trivially and a sprawled
block grades the same as a tight one.

``--content-layers L/D[,L/D...]`` names the layers that union is taken over
(the conductor and gate layers of a process, say). The measurement frame
does not change -- it stays the full top-cell bounding box -- so a declared
boundary still defines the footprint while its own layer is left out of the
content. Omitted, the selection is every non-annotation layer of the stream,
exactly as before.

This module also owns that union (:func:`merged_region`) and the reserved
annotation-layer set it skips by default (:func:`reserved_annotation_pairs`),
which ``economy.py`` applied inline before the selection became configurable.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from typing import Any, NamedTuple

from ._annotation import is_reserved_annotation_layer
from ._digest import content_hash_bytes
from ._layer_spec import parse_layer_datatype_strict

ErrorFactory = Callable[[str], Exception]

#: Bumped whenever the canonical selection text below changes shape, so a
#: digest from an older klt build can never be mistaken for one of the same
#: selection computed by a newer build (same rule as
#: ``_provenance._LAYOUT_GEOMETRY_DIGEST_VERSION``).
_CONTENT_LAYERS_DIGEST_VERSION = "klt-economy-content-layers/1"


class ContentSelection(NamedTuple):
    """The report's ``content_layers`` block and the stream's layer indexes
    the selected set resolves to (a selected pair the stream does not define
    contributes no geometry and is listed under ``missing`` instead)."""

    block: dict[str, Any]
    layer_indexes: tuple[int, ...]


def reserved_annotation_pairs(layout: Any) -> set[tuple[int, int]]:
    pairs = set()
    for li in layout.layer_indexes():
        info = layout.get_info(li)
        if is_reserved_annotation_layer(info.layer, info.datatype):
            pairs.add((info.layer, info.datatype))
    return pairs


def merged_region(
    kdb: Any,
    layout: Any,
    shapes_source: Any,
    annotation_pairs: set[tuple[int, int]],
    *,
    recursive: bool,
    layer_indexes: Sequence[int] | None = None,
    trans: Any = None,
) -> Any:
    """Merged ``Region`` of every non-annotation-layer shape under
    ``shapes_source`` (a ``Cell``), flattened (``recursive=True``, via
    ``begin_shapes_rec``) or local-only (``recursive=False``, via
    ``cell.shapes(layer)``).

    ``layer_indexes`` restricts the union to those layer indexes (the
    ``--content-layers`` selection); ``None`` takes every layer the layout
    defines.

    ``trans`` (an ``ICplxTrans``, ``recursive`` only) maps the flattened
    shapes into a parent's coordinates, composed with the hierarchy below
    ``shapes_source`` so each vertex is rounded to database units once, as
    flattening from the parent does.
    """
    region = kdb.Region()
    indexes = layout.layer_indexes() if layer_indexes is None else layer_indexes
    for li in indexes:
        info = layout.get_info(li)
        if (info.layer, info.datatype) in annotation_pairs:
            continue
        if recursive:
            shapes = shapes_source.begin_shapes_rec(li)
            region += kdb.Region(shapes, *(() if trans is None else (trans,)))
        else:
            region += kdb.Region(shapes_source.shapes(li))
    return region.merged()


def normalize_content_layers(
    pairs: Iterable[Sequence[int]],
    flag: str,
    error_cls: ErrorFactory,
) -> tuple[tuple[int, int], ...]:
    """Sorted, de-duplicated ``(layer, datatype)`` pairs.

    Both values must be non-negative built-in integers. Raise ``error_cls``
    for malformed pairs, reserved annotation layers, or an empty selection.
    """
    normalized: set[tuple[int, int]] = set()
    for pair in pairs:
        if (
            not isinstance(pair, (list, tuple))
            or len(pair) != 2
            or not all(type(v) is int and v >= 0 for v in pair)
        ):
            raise error_cls(
                f"{flag} entries must be (layer, datatype) pairs of "
                f"non-negative integers, got {pair!r}"
            )
        layer, datatype = pair
        if is_reserved_annotation_layer(layer, datatype):
            raise error_cls(
                f"{flag} must not name reserved annotation layer "
                f"{layer}/{datatype}: layers 990-999 are excluded from every "
                "drawn-area computation"
            )
        normalized.add((layer, datatype))
    if not normalized:
        raise error_cls(f"{flag} must name at least one layer")
    return tuple(sorted(normalized))


def parse_content_layers(
    raw: str | None,
    flag: str,
    error_cls: ErrorFactory,
) -> tuple[tuple[int, int], ...] | None:
    """Parse ``"L/D[,L/D...]"`` into normalized pairs (see
    :func:`normalize_content_layers`); each entry follows the package-wide
    ``<layer>/<datatype>`` rule. ``None`` (flag not given) stays ``None``."""
    if raw is None:
        return None
    pairs: list[tuple[int, int]] = []
    for entry in raw.split(","):
        try:
            pairs.append(parse_layer_datatype_strict(entry))
        except ValueError:
            raise error_cls(
                f"{flag} entries must be '<layer>/<datatype>' with integer "
                f"layer/datatype, joined by ',' (got {entry!r})"
            ) from None
    return normalize_content_layers(pairs, flag, error_cls)


def content_layers_digest(pairs: Sequence[tuple[int, int]]) -> str:
    """The ``sha256:``-prefixed digest of a *normalized* selection: the
    version tag followed by one ``layer/datatype`` line per pair. It depends
    on the set alone -- not on the order or the repetitions the caller used
    to spell it."""
    lines = [_CONTENT_LAYERS_DIGEST_VERSION]
    lines.extend(f"{layer}/{datatype}" for layer, datatype in pairs)
    return content_hash_bytes("\n".join(lines).encode())


def content_selection(
    layout: Any,
    content_layers: Sequence[Sequence[int]] | None,
    error_cls: ErrorFactory,
) -> ContentSelection:
    """Resolve ``content_layers`` (``None`` = the default every-non-
    annotation-layer selection) against the stream ``layout``."""
    defined: dict[tuple[int, int], int] = {}
    for li in layout.layer_indexes():
        info = layout.get_info(li)
        defined[(info.layer, info.datatype)] = li

    if content_layers is None:
        selected = tuple(sorted(set(defined) - reserved_annotation_pairs(layout)))
        source = "default"
    else:
        selected = normalize_content_layers(
            content_layers, "--content-layers", error_cls
        )
        source = "explicit"
    missing = tuple(pair for pair in selected if pair not in defined)

    block: dict[str, Any] = {
        "source": source,
        "layers": [f"{layer}/{datatype}" for layer, datatype in selected],
        "missing": [f"{layer}/{datatype}" for layer, datatype in missing],
        "digest": content_layers_digest(selected),
    }
    return ContentSelection(block, tuple(defined[p] for p in selected if p in defined))
