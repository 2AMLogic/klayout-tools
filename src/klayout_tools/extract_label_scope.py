"""Which cell's text may name a net in flat extraction (issue #9298).

Native extraction is flat: every conductor, via, device-recognition and label
layer is one flattened collection over the chosen top cell
(``Cell.begin_shapes_rec``), so a label drawn inside an instanced sub-cell
lands on whatever parent net touches that point and joins its string onto the
parent's own net name. A sub-cell's port names therefore leak into the
parent's naming -- ``A|Y`` on the net between two labelled child pins, a
promoted ``A|Y`` pin, split-label findings for ``A`` and ``Y`` -- and
``--top-cell-pins`` can only demote the result after the fact.

``label_scope="top"`` (``klt extract --label-scope top`` /
``request.layout.label_scope: "top"``) narrows the label inventory to the text
drawn *directly* in the resolved top cell before it is attached to the
connectivity graph. Conductor, via and device extraction stay recursive, the
layout is still inlined, and the report says so (:func:`flat_extraction_notice`).
``None`` (the default) is the recursive policy every request before the field
existed used, byte for byte.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, NamedTuple

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks import ExtractionDeck


#: The one non-default scope: only text drawn directly in the resolved top
#: cell names a net.
LABEL_SCOPE_TOP = "top"

#: Every accepted ``label_scope`` value, in help/error order.
LABEL_SCOPES = (LABEL_SCOPE_TOP,)

#: The ``klt extract`` spelling of the setting; ``klt lvs`` passes its own.
LABEL_SCOPE_FLAG = "--label-scope"

#: Distinct ignored label strings an echo lists before summarising the rest.
_SHOWN_IGNORED_STRINGS = 8


class LabelInventory(NamedTuple):
    """What :func:`label_inventory` read: the below-top label strings the
    issue #291 reconciliation demotes, every string that may name a net under
    the requested scope, and the ``warnings`` entries that disclose it."""

    below_top: set[str]
    strings: set[str]
    warnings: list[str]


def validate_label_scope(
    value: Any, *, error_cls: type[Exception], flag: str = LABEL_SCOPE_FLAG
) -> str | None:
    """``None`` (unset) or ``"top"``; any other value raises ``error_cls``.

    The CLI's ``choices`` already rejects a bad argv token as a usage error;
    this is the library-level check every other entry point (a request
    document, a replayed echo, ``klt lvs``) goes through, so no path can
    silently read a typo as the default policy.
    """
    if value is None or value == LABEL_SCOPE_TOP:
        return value
    raise error_cls(
        f"{flag} must be {LABEL_SCOPE_TOP!r} -- only text drawn directly in "
        f"the top cell names a net -- or omitted for the default recursive "
        f"policy (got {value!r})"
    )


def top_cell_texts(
    layout: kdb.Layout, cell: kdb.Cell, layer: tuple[int, int] | None
) -> kdb.Texts:
    """:func:`klayout_tools._layout.texts` restricted to the shapes drawn
    *directly* in ``cell`` (``cell.shapes``), or empty for a ``None`` layer
    or one absent from the stream -- the label collection ``"top"`` scope
    registers with the connectivity graph."""
    import klayout.db as kdb

    if layer is None:
        return kdb.Texts()
    layer_index = layout.find_layer(*layer)
    if layer_index is None:
        return kdb.Texts()
    return kdb.Texts(cell.shapes(layer_index))


def top_cell_label_anchors(
    layout: kdb.Layout, cell: kdb.Cell, deck: ExtractionDeck
) -> set[tuple[str, float, float]]:
    """``(text, x_um, y_um)`` of every label ``cell`` draws directly on
    ``deck``'s label layers, rounded as ``nets[].label_positions_um`` is, so
    ``klt lvs`` can tell a net's top-cell labels from a sub-cell's (#11759)."""
    return {
        (text.string, round(text.x * layout.dbu, 6), round(text.y * layout.dbu, 6))
        for layer in _deck_label_layers(deck)
        for text in top_cell_texts(layout, cell, layer).each()
    }


def label_scope_field(label_scope: str | None) -> dict[str, Any]:
    """The response field recording an applied scope (``{"label_scope":
    "top"}``), or ``{}`` so a request without the setting reports exactly the
    shape it did before the field existed."""
    if label_scope is None:
        return {}
    return {"label_scope": label_scope}


def _deck_label_layers(deck: ExtractionDeck) -> list[tuple[int, int] | None]:
    return [deck.well_label, deck.poly_label, *deck.metal_labels]


def _label_text_counts(
    layout: kdb.Layout, cell: kdb.Cell, layers: list[tuple[int, int] | None]
) -> tuple[int, int, set[str]]:
    """``(texts drawn directly in the cell, texts drawn below it, the distinct
    strings of those below it)`` over ``layers``; absent/``None`` layers read
    as empty."""
    import klayout.db as kdb

    direct = below = 0
    below_strings: set[str] = set()
    for layer in layers:
        if layer is None:
            continue
        layer_index = layout.find_layer(*layer)
        if layer_index is None:
            continue
        direct += kdb.Texts(cell.shapes(layer_index)).count()
        iterator = cell.begin_shapes_rec(layer_index)
        iterator.min_depth = 1
        below_texts = kdb.Texts(iterator)
        below += below_texts.count()
        below_strings.update(text.string for text in below_texts.each())
    return direct, below, below_strings


def flat_extraction_notice(
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    deck: ExtractionDeck,
    *,
    flag: str = LABEL_SCOPE_FLAG,
) -> str:
    """The ``warnings[]`` entry disclosing that extraction is flat and named
    nets from top-cell labels alone: how many labels the scope read, how many
    it ignored inside instanced sub-cells, and which strings those were."""
    layers = _deck_label_layers(deck)
    direct, below, below_strings = _label_text_counts(layout, top_cell, layers)
    if len(below_strings) <= _SHOWN_IGNORED_STRINGS:
        named = ", ".join(sorted(below_strings))
        listing = f" ({named})" if named else ""
    else:
        shown = ", ".join(sorted(below_strings)[:_SHOWN_IGNORED_STRINGS])
        hidden = len(below_strings) - _SHOWN_IGNORED_STRINGS
        listing = f" ({shown}, ... and {hidden} more distinct string(s))"
    return (
        f"extraction is flat: every cell under '{top_cell.name}' is inlined "
        "into the top circuit, and "
        f"{flag} {LABEL_SCOPE_TOP} named nets from the {direct} label "
        f"text(s) drawn directly in '{top_cell.name}' on this deck's label "
        f"layers only -- {below} label text(s) inside instanced sub-cells"
        f"{listing} were ignored. Name a parent net with a label drawn in "
        f"'{top_cell.name}' itself, and compare the flat result against a "
        "flat reference (`klt lvs` options.flatten_reference) (issue #9298)"
    )


def zero_label_warning(
    top_cell_name: str,
    label_layers: list[tuple[int, int] | None],
    *,
    label_scope: str | None = None,
    flag: str = LABEL_SCOPE_FLAG,
    ignored_below_top: int = 0,
) -> str:
    """The issue #1385 "no net can be named" entry. Under the default
    recursive scope it is the pre-existing whole-tree message, byte for byte;
    under ``"top"`` it says the top cell itself carries no label and how many
    sub-cell labels the scope ignored."""
    scanned = ", ".join(
        f"{layer[0]}/{layer[1]}" for layer in label_layers if layer is not None
    )
    if label_scope == LABEL_SCOPE_TOP:
        return (
            f"found 0 pin-name label(s) drawn directly in '{top_cell_name}' "
            f"on any of this deck's label layers ({scanned}) under {flag} "
            f"{LABEL_SCOPE_TOP} -- no net can be named, so no label-named "
            "net will be promoted to a top-level pin below and `klt lvs` "
            "will have no net/device anchor to seed a match against a "
            "reference netlist. "
            f"{ignored_below_top} label text(s) inside instanced sub-cells "
            "were ignored by this scope: name the top cell's nets with "
            f"labels drawn in '{top_cell_name}' itself, or omit {flag} to "
            "read labels recursively (issue #1385, issue #9298)"
        )
    return (
        "found 0 pin-name label(s) on any of this deck's label layers "
        f"({scanned}) anywhere in '{top_cell_name}' -- no net can be "
        "named, so 0 top-level pins will be promoted below and `klt "
        "lvs` will have no net/device anchor to seed a match against a "
        "reference netlist. Compare the layers `klt layers` reports for "
        "this GDS against the list above; for a `klt place-and-route` "
        "layout in particular, check that request.io.layer_h/layer_v "
        "chose a layer this --deck actually scans for pin labels "
        "(issue #1385)"
    )


def label_inventory(
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    deck: ExtractionDeck,
    *,
    label_scope: str | None = None,
    flag: str = LABEL_SCOPE_FLAG,
) -> LabelInventory:
    """The label strings that may name a net under ``label_scope``, the
    below-top subset the issue #291 reconciliation demotes, and the
    ``warnings`` entries disclosing both.

    Recursive (``None``): ``strings`` is every label string under
    ``top_cell`` and ``below_top`` the ones never drawn directly in it.
    ``"top"``: ``strings`` is the top cell's own text and ``below_top`` is
    empty -- nothing below an instance boundary reaches the graph, so there
    is nothing left to demote. The zero-label diagnostic (issue #1385) reads
    the scoped inventory either way, so a top with label text only in
    children is reported as the zero-label case it now is.
    """
    from .extract_top_cell_pins import _label_layer_strings

    layers = _deck_label_layers(deck)
    top_strings = _label_layer_strings(layout, top_cell, layers, recursive=False)
    warnings: list[str] = []
    if label_scope == LABEL_SCOPE_TOP:
        strings = top_strings
        _, ignored, _ = _label_text_counts(layout, top_cell, layers)
        if not strings:
            warnings.append(
                zero_label_warning(
                    top_cell.name,
                    layers,
                    label_scope=label_scope,
                    flag=flag,
                    ignored_below_top=ignored,
                )
            )
        warnings.append(flat_extraction_notice(layout, top_cell, deck, flag=flag))
        return LabelInventory(set(), strings, warnings)
    strings = _label_layer_strings(layout, top_cell, layers, recursive=True)
    if not strings:
        warnings.append(zero_label_warning(top_cell.name, layers))
    return LabelInventory(strings - top_strings, strings, warnings)
