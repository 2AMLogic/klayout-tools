"""Hard-macro abstraction for ``request.post_route_spef``'s extraction
(issue #9312).

``klt place-and-route`` with ``post_route_spef: true`` extracts parasitics
from the merged routed GDS through ``klt extract --parasitics``. A hard macro
declared in ``request.macros`` arrives in that GDS as a hierarchy of
thousands of leaf cells, and flat device recognition over one does not
complete in any practical bound, so a digital block that carries such a
macro could get neither a SPEF nor the SDF that depends on it. The pass
already had what it needs to treat the macro as a black box -- the master
name and the LEF abstract, both resolved at request validation -- but never
handed them to ``klt extract``.

:func:`abstract_cell_args` turns the validated ``request.macros`` records
into the two ``run_extract`` arguments that switch on
``klt extract --abstract-cells``'s cell-level black-box mode:

- ``abstract_cell_patterns`` -- one glob per macro master name, matched
  against instantiated cell types (a matched branch is never descended into);
- ``abstract_cell_lef_paths`` -- each macro's LEF, a pin source alongside any
  pin labels the macro's own GDS cell carries (a foundry macro may draw no
  ``klt extract``-style pin labels, a generated one may draw them but declare
  its LEF ports as ``PATH`` geometry the LEF parser does not read).

The platform's standard cells are abstracted the same way (issue #9324).
The pass never wants what a standard cell's interior yields -- it times the
top-level routing, and a standard cell's internal nodes never annotate -- so
every ``MACRO`` the platform's own cell LEF declares is a pattern too, with
that LEF as the pin source, always on: there is no request knob, because
this pass has one right answer. That is a statement about what is extracted,
not a runtime one: measured on a 120-cell top with one SRAM, device
recognition over the flat standard cells and fillers costs about 20 s, and
the pass's time is in the parasitics computation over the routing metal an
abstracted cell keeps.

What the mode does to the layout is ``klt extract``'s own contract (see
:func:`klayout_tools.extract.run_extract`'s ``abstract_cell_patterns``
paragraph): a matched cell's device-recognition layers are erased and its
instances become pin-only ``kdb.SubCircuit`` objects, while its routing,
via and label layers stay so a parent's connection to a pin still reaches
through. Everything not matched is extracted exactly as it is without the
mode. A macro's pins reach the written SPEF's ``*CONN`` entries through the
routed DEF's own ``NETS`` section (``def_net_connections``, issue #961) like
any other instance's, independently of the abstraction.

Headless invariant: ``klayout.db`` is imported lazily and only on the one
path that has to read the routed GDS (see :func:`abstract_cell_args`); no
GUI, no subprocess.
"""

from __future__ import annotations

import glob
from collections.abc import Collection, Mapping, Sequence
from typing import Any

from .lef_header import read_lef_macro_pin_ports


def abstract_cell_args(
    macros: Sequence[Mapping[str, Any]],
    gds_path: str | None = None,
    deck_name: str | None = None,
    cell_lef: str | None = None,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """``(abstract_cell_patterns, abstract_cell_lef_paths)`` for the
    ``request.macros`` records ``macros`` and the platform's cell LEF
    ``cell_lef``: every macro the extraction can resolve a black box's pins
    for, as ``(glob.escape(<master name>), <LEF path>)`` pairs in request
    order, then every ``MACRO`` the cell LEF declares (issue #9324) and that
    LEF. Empty tuples when there is nothing to abstract.

    Each macro record carries ``cell_name`` and ``lef`` as
    :func:`~klayout_tools.place_and_route._validate_macros` resolved them:
    the master name is cross-checked against the LEF's own ``MACRO`` name
    and the path is absolute, so the two lists stay index-aligned and a
    pattern can never name a cell type its own LEF does not describe.

    A pattern is an ``fnmatch`` glob to ``klt extract --abstract-cells``, but
    a master name is a literal, so it is escaped: unescaped, a master such as
    ``bank[0]`` is a character class that matches ``bank0`` and silently
    misses the real cell -- the stall this issue fixes, under another name.

    ``klt extract`` resolves an abstracted cell type's pins from **either**
    of two sources -- pin labels drawn directly on the cell in the GDS, or
    the ``PORT`` geometry of its ``--abstract-cell-lef`` ``MACRO`` -- and
    refuses (after device recognition has already run) a matched cell type
    that has neither. That refusal would turn a pass that used to complete
    (flat, slowly) into a failure the request has no field to remedy -- the
    patterns are not a request knob -- so a macro with neither source is left
    out entirely and extracted flat exactly as before this issue. This
    function applies the same test, source by source:

    - the LEF check uses the parser ``run_extract`` resolves
      ``--abstract-cell-lef`` pins with (``PORT`` ``RECT``/``POLYGON`` boxes
      only), so the two never disagree about what counts as ``PORT``
      geometry;
    - the label check, made only for a macro the LEF check did not settle,
      reads the master's own cell in the routed GDS ``gds_path`` through the
      deck ``deck_name`` names, with the same
      :func:`~klayout_tools.extract_abstract.in_cell_pin_labels` the
      extractor resolves in-cell pins with. Without ``gds_path`` and
      ``deck_name`` it cannot run, and a macro the LEF alone does not settle
      is left flat; a GDS that cannot be read counts as no labels (the
      extraction that follows reports the real read error).

    The common case -- a LEF that declares readable ``PORT`` boxes -- never
    reads the GDS.

    A standard cell is held to the opposite rule. Every ``MACRO`` of
    ``cell_lef`` -- the merged library LEF the flow already linked and merged
    against, so the set is exactly the platform's standard cells, whatever
    their naming convention -- becomes a pattern whether or not its LEF
    settles it, and none is ever left flat on this function's say-so: a cell
    the extractor cannot resolve fails the pass by name
    (:func:`~klayout_tools.place_and_route_sta._post_route_spef_metrics`).
    The extractor refuses to abstract such a cell, and leaving it flat would
    quietly put one cell's internal devices back into a SPEF whose nets are
    meant to carry none. Most of a library draws its own pin labels anyway,
    which the extractor reads first. A cell LEF that declares no ``MACRO``
    adds no LEF path either: ``run_extract`` refuses a ``--abstract-cell-lef``
    with no ``--abstract-cells`` to apply it to.
    """
    patterns: list[str] = []
    lef_paths: list[str] = []
    labelled: Collection[str] | None = None
    for macro in macros:
        cell_name = macro["cell_name"]
        lef_path = macro["lef"]
        lef_pins = read_lef_macro_pin_ports(lef_path).get(cell_name, {})
        if not any(lef_pins.values()):
            if labelled is None:
                labelled = _masters_with_pin_labels(
                    gds_path, deck_name, [m["cell_name"] for m in macros]
                )
            if cell_name not in labelled:
                continue
        patterns.append(glob.escape(cell_name))
        lef_paths.append(lef_path)
    if cell_lef is not None:
        library = tuple(
            glob.escape(name) for name in read_lef_macro_pin_ports(cell_lef)
        )
        if library:
            patterns.extend(library)
            lef_paths.append(cell_lef)
    return tuple(patterns), tuple(lef_paths)


def _masters_with_pin_labels(
    gds_path: str | None, deck_name: str | None, masters: Sequence[str]
) -> frozenset[str]:
    """The names in ``masters`` whose own cell in ``gds_path`` carries at
    least one pin label on ``deck_name``'s label layers -- the in-cell pin
    source ``klt extract --abstract-cells`` resolves a black box's pins from
    before it consults a LEF. Empty when the GDS or the deck is not given,
    or when the GDS cannot be read."""
    if gds_path is None or deck_name is None:
        return frozenset()

    # Imported lazily, matching `place_and_route_sta`'s own `run_extract`
    # use: this module is imported on every `klt place-and-route` run, the
    # GDS read below on very few.
    from ._layout import load_layout
    from .decks import get_extraction_deck
    from .extract_abstract import in_cell_pin_labels

    try:
        layout = load_layout(gds_path, ValueError)
    except ValueError:
        return frozenset()
    deck = get_extraction_deck(deck_name)
    labelled: set[str] = set()
    for master in masters:
        cell = layout.cell(master)
        if cell is not None and in_cell_pin_labels(layout, cell, deck):
            labelled.add(master)
    return frozenset(labelled)
