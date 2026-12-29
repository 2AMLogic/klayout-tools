"""Label diagnostics for an extraction that read no net name (issue #11864).

A curated deck reads pin text from one datatype per label role, and a stream
may carry its names on another: ``klt place-and-route`` for IHP writes them on
datatype 25 while ``sg13cmos5l`` reads datatype 2. This module names that
unread text, and keeps the issue #1385 zero-label entry
(:func:`~klayout_tools.extract_label_scope.zero_label_warning`) truthful when
the response reports pins anyway, for example under ``--def-net-names``.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks import ExtractionDeck


#: How every zero-label wording starts, and how every
#: :func:`unread_label_purpose_warning` entry starts.
ZERO_LABEL_MARK = "found 0 pin-name label(s)"
UNREAD_PURPOSE_MARK = "text on datatype(s) this deck does not read"

_LVS_UNANCHORED = (
    "`klt lvs` will have no net/device anchor to seed a match against a "
    "reference netlist"
)
_OTHER_PIN_NAMES = (
    "the top-level pin(s) this response reports take their names from another "
    "source (`--def-net-names` DEF net names, or a net the deck synthesizes "
    "such as its substrate global), and only those can anchor a `klt lvs` match"
)

#: The consequence clause of each zero-label wording (recursive, then ``"top"``
#: scope) paired with the one that replaces it when the response does report a
#: pin. A one-to-one swap, so the ``--check --rerun`` view can map a fresh
#: entry back onto a report committed before it.
PIN_CLAUSE_SWAPS = (
    (
        "no net can be named, so 0 top-level pins will be promoted below and "
        + _LVS_UNANCHORED,
        f"no net can be named from label text; {_OTHER_PIN_NAMES}",
    ),
    (
        "no net can be named, so no label-named net will be promoted to a "
        "top-level pin below and " + _LVS_UNANCHORED,
        f"no net can be named from label text under this scope; {_OTHER_PIN_NAMES}",
    ),
)


def _label_roles(
    deck: ExtractionDeck,
) -> Iterator[tuple[str, tuple[int, int] | None, tuple[int, int]]]:
    """``(role, declared label layer, conductor)`` for every
    ``--label-layer`` role of ``deck``."""
    yield "well", deck.well_label, deck.nwell
    yield "poly", deck.poly_label, deck.poly
    labels = [*deck.metal_labels, *[None] * len(deck.metals)]
    for index, conductor in enumerate(deck.metals):
        yield f"metal{index}", labels[index], conductor


def unread_label_purpose_warning(
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    deck: ExtractionDeck,
    *,
    top_only: bool = False,
) -> list[str]:
    """The ``warnings[]`` entry (at most one) naming the text a zero-label run
    skipped: text on another datatype of a GDS layer number one of this deck's
    label roles reads (or, for a role with no label layer, draws its conductor
    on), with the ``--label-layer`` overrides that read it. ``top_only``
    (``--label-scope top``) looks at the top cell's own text only, matching
    what an override would then read."""
    from .extract_top_cell_pins import _label_layer_strings

    present = sorted(
        (info.layer, info.datatype)
        for info in map(layout.get_info, layout.layer_indexes())
    )
    claimed = {deck.well_label, deck.poly_label, *deck.metal_labels}
    found: list[str] = []
    options: list[str] = []
    for role, declared, conductor in _label_roles(deck):
        number = (declared or conductor)[0]
        counts: dict[tuple[int, int], int] = {}
        for pair in present:
            if pair[0] != number or pair in claimed:
                continue
            strings = _label_layer_strings(
                layout, top_cell, [pair], recursive=not top_only
            )
            if strings:
                counts[pair] = len(strings)
        if not counts:
            continue
        claimed.update(counts)
        pairs = ", ".join(f"{layer}/{datatype}" for layer, datatype in counts)
        read_from = f"{declared[0]}/{declared[1]}" if declared else "no layer"
        found.append(f"{pairs} (label role '{role}', read from {read_from})")
        # One layer per role: suggest the purpose carrying the most names.
        layer, datatype = max(counts, key=counts.__getitem__)
        options.append(f"--label-layer {role}={layer}/{datatype}")
    if not found:
        return []
    return [
        f"{UNREAD_PURPOSE_MARK} named no net in '{top_cell.name}': "
        f"{'; '.join(found)}. If it holds net names, read it with "
        f"`{' '.join(options)}` (each replaces that role's label layer, it "
        "does not add one). For a `klt place-and-route` layout, `klt extract "
        "--def-net-names` also names routed nets from the DEF net names their "
        "metal carries (issue #11864)"
    ]


def reconcile_zero_label_warnings(
    warnings: list[str], nets: Sequence[Mapping[str, Any]]
) -> list[str]:
    """``warnings`` with each zero-label entry reworded when ``nets`` -- the
    response's own ``nets[]``, which ``pin_count`` counts -- holds a pin, so
    no entry predicts zero pins beside a nonzero ``pin_count``.

    The entry is written before pin promotion, while names can still arrive
    from ``--def-net-names`` or a synthesized global. With no pin the wording
    stands and ``warnings`` is returned as is."""
    if not any(net["pin"] for net in nets):
        return warnings
    return [_swap_zero_label_clause(text, PIN_CLAUSE_SWAPS) for text in warnings]


def _swap_zero_label_clause(text: Any, swaps: Sequence[tuple[str, str]]) -> Any:
    """``text`` with each ``(old, new)`` of ``swaps`` applied, if it is a
    zero-label entry; anything else is returned untouched."""
    if not (isinstance(text, str) and text.startswith(ZERO_LABEL_MARK)):
        return text
    for old, new in swaps:
        text = text.replace(old, new)
    return text


def restore_original_label_warnings(report: dict[str, Any]) -> dict[str, Any]:
    """The ``--check --rerun`` diff view of these diagnostics: the
    unread-datatype entry is dropped and a reworded zero-label entry gets its
    original clause back, so a report committed before either reruns as
    ``match``. Both are fixed by the ``file`` digest, the ``label_layers`` and
    ``label_scope`` echoes, the deck and ``nets[]``, which the diff still
    compares. ``report`` itself is returned when nothing changes."""
    warnings = report.get("warnings")
    if not isinstance(warnings, list):
        return report
    restore = [(new, old) for old, new in PIN_CLAUSE_SWAPS]
    restored = [
        _swap_zero_label_clause(text, restore)
        for text in warnings
        if not (isinstance(text, str) and text.startswith(UNREAD_PURPOSE_MARK))
    ]
    if restored == warnings:
        return report
    return {**report, "warnings": restored}
