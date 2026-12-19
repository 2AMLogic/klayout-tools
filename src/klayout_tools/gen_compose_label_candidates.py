"""Label-text collection for ``ports_from_labels`` (``klt gen-compose``).

:func:`_label_candidates` returns every text shape on the requested layers,
keyed by label text, in the top cell's frame. Split out of
``gen_compose_port_access.py`` to keep it under the per-file size ratchet (as
#5608 and #9528 did for the landing search and the landing warnings): the
function moved here unchanged. It reads only the layout it is given, so it
imports nothing from its siblings at run time (``_LayerPair`` is a type-only
import, as in ``gen_compose_port_search.py``).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .gen_compose_port_access import _LayerPair


def _label_candidates(
    src_layout: Any, src_cell: Any, layers: list[_LayerPair]
) -> dict[str, list[tuple[_LayerPair, int, int]]]:
    """``{label text: [(layer, x_dbu, y_dbu), ...]}`` for every text shape on
    ``layers`` (flattened to the top cell frame), sorted for determinism."""
    import klayout.db as kdb

    found: dict[str, list[tuple[_LayerPair, int, int]]] = {}
    for pair in layers:
        index = src_layout.find_layer(pair[0], pair[1])
        if index is None:
            continue
        it = src_cell.begin_shapes_rec(index)
        while not it.at_end():
            shape = it.shape()
            if shape.is_text():
                text = shape.text
                point = it.trans() * kdb.Point(text.x, text.y)
                found.setdefault(text.string, []).append((pair, point.x, point.y))
            it.next()
    for entries in found.values():
        entries.sort(key=lambda e: (e[1], e[2], e[0]))
    return found
