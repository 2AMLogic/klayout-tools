"""What the hierarchical sky130 opt-in accepts (issue #11418).

Run before any device extraction: an input the deep path does not model is
refused by name, never extracted as a silently smaller netlist.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from ._annotation import is_reserved_annotation_layer
from ._layout import cells_in_hierarchy
from .extract_base import ExtractError

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks import ExtractionDeck

#: The decks :func:`extract_hierarchical_netlist` models: those whose core
#: MOS and interconnect derivation this module transcribes. Everything else
#: is refused by name.
HIERARCHICAL_DECKS: frozenset[str] = frozenset({"sky130"})


def _unmodelled_markers(deck: ExtractionDeck) -> frozenset[tuple[int, int]]:
    """Every layer whose shapes switch on a flat-path device family or
    classification this path does not transcribe."""
    markers: set[tuple[int, int]] = set()
    families = (
        *deck.resistors,
        *deck.diodes,
        *deck.bipolars,
        *deck.mos_flavours,
        *deck.inductors,
        *deck.mom_capacitors,
    )
    for spec in families:
        marker = getattr(spec, "marker", None)
        if marker is not None:
            markers.add(marker)
    for capacitor in deck.capacitors:
        if capacitor.top_plate is not None:
            markers.add(capacitor.top_plate)
    for optional in (deck.dummy, deck.substrate_isolation, deck.poly_interconnect):
        if optional is not None:
            markers.add(optional)
    return frozenset(markers)


def _unsupported_layers(
    layout: kdb.Layout, top_cell: kdb.Cell, deck: ExtractionDeck
) -> list[tuple[int, int]]:
    """Find marker geometry and reserved annotations under the selected top."""
    import klayout.db as kdb

    markers = _unmodelled_markers(deck)
    labels = {deck.well_label, deck.poly_label, *deck.metal_labels}
    hit = []
    for index in layout.layer_indexes():
        info = layout.get_info(index)
        pair = (info.layer, info.datatype)
        reserved = is_reserved_annotation_layer(*pair)
        if not reserved and pair not in markers:
            continue
        shapes = top_cell.begin_shapes_rec(index)
        if not reserved and pair in labels:
            # A label override permits text alongside a marker, not the marker itself.
            shapes.shape_flags = kdb.Shapes.SAll - kdb.Shapes.STexts
        if not shapes.at_end():
            hit.append(pair)
    return sorted(hit)


def _validate_instance_transforms(layout: kdb.Layout, top_cell: kdb.Cell) -> None:
    """Deep extraction measures devices in their defining cell's coordinates.

    Only a placement that maps the database grid onto itself keeps those
    dimensions: a magnified one rescales them, and one rotated off the 90
    degree grid rounds the flat geometry to different widths and lengths.
    """
    from .extract import ExtractError

    for cell in cells_in_hierarchy(layout, top_cell):
        for instance in cell.each_inst():
            trans = instance.cplx_trans
            if trans.mag != 1.0:
                what = f"magnification {trans.mag:g}"
            elif trans.is_complex():
                what = f"rotation of {trans.angle:g} degrees (not a multiple of 90)"
            else:
                continue
            raise ExtractError(
                f"layout.hierarchical does not support instance {what} on "
                f"'{instance.cell.name}' in '{cell.name}'; "
                "omit layout.hierarchical to extract flat"
            )


def _refuse_cross_type_shared_sd(
    nfet_gate: kdb.Region,
    nfet_sd: kdb.Region,
    pfet_gate: kdb.Region,
    pfet_sd: kdb.Region,
) -> None:
    """Refuse one diffusion shared between an NFET and a PFET gate.

    The flat path re-divides its AS/AD/PS/PD between the two extraction
    passes (``apportion_shared_sd``), which needs the flat geometry. Takes the
    deep regions, so it sees abutment across cell boundaries.
    """
    from .extract import ExtractError

    diffusion = (nfet_sd + pfet_sd).merged()
    if not diffusion.interacting(nfet_gate).interacting(pfet_gate).is_empty():
        raise ExtractError(
            "layout.hierarchical does not support a source/drain diffusion "
            "shared between an NFET and a PFET gate (it crosses the nwell "
            "edge); omit layout.hierarchical to extract flat"
        )


def _validate_hierarchical_request(
    deck_name: str,
    deck: ExtractionDeck,
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    *,
    unsupported: Mapping[str, bool],
) -> None:
    """Refuse, by name, every input the hierarchical path does not model.

    ``unsupported`` maps each request field to whether it is active; the
    first active one is named in the error, in the order given.
    """
    from .extract import ExtractError
    from .extract_finfet import is_finfet_deck

    if deck_name not in HIERARCHICAL_DECKS or is_finfet_deck(deck):
        raise ExtractError(
            "layout.hierarchical supports the curated sky130 deck only; "
            f"'{deck_name}' is extracted flat -- omit layout.hierarchical"
        )
    if deck.tap is None or deck.tap_nplus is not None or deck.tap_pplus is not None:
        raise ExtractError(
            "layout.hierarchical requires a deck with a drawn tap layer; "
            f"'{deck_name}' derives its taps, which this path does not model"
        )
    for field, active in unsupported.items():
        if active:
            raise ExtractError(
                f"layout.hierarchical does not support {field}; omit it, or "
                "omit layout.hierarchical to extract flat"
            )
    _validate_instance_transforms(layout, top_cell)
    hit = _unsupported_layers(layout, top_cell, deck)
    if hit:
        joined = ", ".join(f"{layer}/{datatype}" for layer, datatype in hit)
        raise ExtractError(
            "layout.hierarchical models the sky130 core MOS and interconnect "
            "layers only, and this layout draws device-recognition or reserved "
            "annotation geometry the flat path models and this path does not: "
            f"{joined} -- omit layout.hierarchical to extract flat"
        )


def _normalize_hierarchical_cells(
    hierarchical_cells: Sequence[str],
    *,
    parasitics: bool,
    subcircuit_cell: str | None,
    abstract_cell_patterns: tuple[str, ...],
    abstract_cell_lef_paths: tuple[str, ...],
) -> tuple[str, ...]:
    """Normalize ``--hierarchical-cells`` (issue #2722) to a sorted, de-duped
    tuple (``()`` when omitted) and reject the option combinations it does
    not support -- before the extraction engine runs."""
    names = tuple(sorted({name.strip() for name in hierarchical_cells}))
    if not hierarchical_cells:
        return ()
    if not all(names) or not names:
        raise ExtractError("--hierarchical-cells was given an empty cell name")
    from .extract_hierarchy import HierarchyError, reject_unsupported_combinations

    try:
        reject_unsupported_combinations(
            parasitics=parasitics,
            subcircuit_cell=subcircuit_cell,
            abstract_cell_patterns=abstract_cell_patterns,
            abstract_cell_lef_paths=abstract_cell_lef_paths,
        )
    except HierarchyError as exc:
        raise ExtractError(str(exc)) from exc
    return names


def _validate_hierarchical_selection(
    layout: Any, top_cell: Any, names: tuple[str, ...]
) -> None:
    """Validate ``--hierarchical-cells`` against the live hierarchy (absent /
    top / unreachable) before any extraction work (issue #2722).
    No-op when the option was omitted."""
    if not names:
        return
    from .extract_hierarchy import HierarchyError, validate_selection

    try:
        validate_selection(layout, top_cell, names)
    except HierarchyError as exc:
        raise ExtractError(str(exc)) from exc
