"""Stream-wide ignored geometry and directly drawn top-level pin text."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks import ExtractionDeck


def layers_in_set(
    layout: kdb.Layout, layer_set: frozenset[tuple[int, int]], *, invert: bool = False
) -> list[dict[str, int]]:
    """Count shapes once per cell definition, as in the default layers report."""
    cells = list(layout.each_cell())
    result = []
    for index in layout.layer_indexes():
        info = layout.get_info(index)
        if ((info.layer, info.datatype) in layer_set) == invert:
            continue
        count = sum(cell.shapes(index).size() for cell in cells)
        if count:
            result.append(
                {"layer": info.layer, "datatype": info.datatype, "shapes": count}
            )
    return sorted(result, key=lambda row: (row["layer"], row["datatype"]))


def capture_layout_coverage(
    target: dict[str, Any] | None,
    layout: kdb.Layout,
    top: kdb.Cell,
    deck: ExtractionDeck,
    label_scope: str | None = None,
    *,
    label_layers: Mapping[str, tuple[int, int] | None] | None = None,
) -> None:
    """Fill ``target`` -- ``klt lvs``'s ``ignored_layers``/``warnings``/
    ``substrate_net`` coverage block -- for the stream under ``top``; a no-op
    for ``None``. ``warnings`` carries the "top cell has no label text"
    notice, the issue #11715 entries for ``label_layers`` overrides whose
    conductor the hierarchy never draws (``label_layers``, the request's own
    mapping), and under ``label_scope="top"`` (issue #9298) the disclosure
    that extraction is flat and named nets from top-cell labels alone."""
    if target is None:
        return
    import klayout.db as kdb

    from .extract_label_scope import (
        LABEL_SCOPE_TOP,
        dangling_label_override_warnings,
        flat_extraction_notice,
    )

    label_layers_in_use = {deck.well_label, deck.poly_label, *deck.metal_labels}
    text_layers = set()
    for index in layout.layer_indexes():
        if next(top.shapes(index).each(kdb.Shapes.STexts), None) is not None:
            info = layout.get_info(index)
            text_layers.add((info.layer, info.datatype))
    warnings = []
    if text_layers and not text_layers.intersection(label_layers_in_use):
        pairs = ", ".join(
            f"{layer}/{datatype}" for layer, datatype in sorted(text_layers)
        )
        warnings.append(
            f"Top cell '{top.name}' has no text on the deck's pin label layers. "
            f"Text is drawn on {pairs}. Check layout.label_layers."
        )
    warnings.extend(
        dangling_label_override_warnings(
            layout, top, deck, label_layers, flag="layout.label_layers"
        )
    )
    if label_scope == LABEL_SCOPE_TOP:
        warnings.append(
            flat_extraction_notice(layout, top, deck, flag="layout.label_scope")
        )
    target.update(
        ignored_layers=layers_in_set(layout, deck.connectivity_layers, invert=True),
        warnings=warnings,
        substrate_net=deck.substrate_net,
    )


def _unread_stream_layers(
    layout: kdb.Layout, deck: ExtractionDeck
) -> list[tuple[int, tuple[int, int]]]:
    """Every ``(layer_index, (layer, datatype))`` present in ``layout`` that
    is a **different purpose of a GDS layer number this deck does read** --
    the candidate set :func:`_unpromoted_def_pin_geometry` tests a label's
    position against (issue #2473).

    Not simply "everything in ``run_extract``'s stream-side
    ``ignored_layers``", deliberately. A real DEF->GDS merge always carries
    at least one full-die marker polygon that the connectivity graph also
    never reads -- open_pdks' own ``sky130A.map`` ends with ``DIEAREA ALL
    235 4``, so ``235/4`` covers the whole die and therefore sits under
    *every* pin label. Reporting it would attach a second, misleading
    ``(layer, datatype)`` to the very scenario this check exists for.

    Restricting to another datatype of a layer number already in
    :attr:`ExtractionDeck.connectivity_layers` is exactly the mechanism
    being diagnosed: the port rectangle lands on its own layer's LEF
    ``PIN``/``LEFPIN`` *purpose* instead of its conductor purpose (sky130's
    ``li1``: ``67/16`` rather than ``67/20``, both layer ``67``; the same
    holds for ``met1``..``met5`` at ``68/16``..``72/16``). A die outline,
    an ``areaid``, or any other marker on a layer number the deck has no
    conductor on is excluded by construction."""
    connectivity = deck.connectivity_layers
    read_layer_numbers = {layer for layer, _datatype in connectivity}
    unread: list[tuple[int, tuple[int, int]]] = []
    for layer_index in layout.layer_indexes():
        info = layout.get_info(layer_index)
        pair = (info.layer, info.datatype)
        if pair not in connectivity and info.layer in read_layer_numbers:
            unread.append((layer_index, pair))
    return unread
