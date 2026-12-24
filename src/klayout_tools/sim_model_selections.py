"""The model ``.lib`` cards each corner of a request selects, in deck order.

Split out of ``sim_staging_models.py``, which stages the files they reach.
"""

from __future__ import annotations

from typing import Any


def _process_cards(entry: Any, default: str | None) -> list[tuple[str | None, str]]:
    """``(library ref, section)`` per ``.lib`` card a process entry's deck
    carries, in declaration order: a bare string is one section of
    ``models.lib``; a bundle names each section, optionally against its own
    library (issue #2522). A fleet shard's wire entry (``_explicit_points[]``)
    carries those libraries in ``process_section_libs``."""
    if isinstance(entry, str):
        return [(None, entry)]
    if not isinstance(entry, dict):
        return []
    sections = entry.get("sections")
    libs: Any = []
    if sections is None:
        sections = entry.get("process_sections")
        if sections is None:
            return _process_cards(entry.get("process"), default)
        libs = entry.get("process_section_libs") or []
    cards = []
    for index, section in enumerate(sections if isinstance(sections, list) else []):
        lib = None
        if isinstance(section, dict):
            lib, section = section.get("lib"), section.get("section")
        elif index < len(libs):
            lib = libs[index]
        if isinstance(section, str) and section:
            cards.append((lib if isinstance(lib, str) and lib else None, section))
    return cards


def model_selections(request: dict[str, Any]) -> list[list[tuple[str, str | None]]]:
    """For every corner of ``request``, the ``.lib <file> <section>`` cards
    its deck carries, in deck order, as ``(library as declared, section)``
    with ``models.param_file`` (the deck's own ``.include``) leading: what
    the engine expands for that corner. Identical corners appear once, in
    declaration order; a request without a process axis has none."""
    models = request.get("models") or {}
    default = models.get("lib")
    param_file = models.get("param_file")
    lead: list[tuple[str, str | None]] = [(param_file, None)] if param_file else []
    explicit = request.get("_explicit_points")
    corners = request.get("corners") or {}
    entries = (
        explicit
        if isinstance(explicit, list)
        else [
            *(corners.get("process") or []),
            *(
                unit.get("process")
                for unit in corners.get("units") or []
                if isinstance(unit, dict)
            ),
        ]
    )
    selections: list[list[tuple[str, str | None]]] = []
    for entry in entries:
        cards: list[tuple[str, str | None]] = list(lead)
        for lib, section in _process_cards(entry, default):
            ref = lib or default
            if ref:
                cards.append((ref, section.lower()))
        if len(cards) > len(lead) and cards not in selections:
            selections.append(cards)
    return selections
