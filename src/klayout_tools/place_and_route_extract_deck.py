"""``request.library.extract_deck`` (issue #11834): the ``klt extract`` deck a
``klt place-and-route`` request names for its own cell library.

The built-in table (``place_and_route_base._EXTRACT_DECK_FOR_CELL_LIBRARY``)
is keyed on the library name, so a custom library on a supported process has
no entry. The request field supplies one. Both consumers of the deck -- the
``post_route_spef`` extraction and the pin-connectivity audit -- resolve it
through :func:`~klayout_tools.place_and_route_base._extract_deck_for`.

Three refusals, none of which needs an engine: an unregistered or non-string
name, a name that contradicts the library's own table entry, and a deck whose
process family is not the resolved PDK's.
"""

from __future__ import annotations

from typing import Any

from .decks import known_extraction_deck_names
from .pdk_cells import resolve_liberty_for_cell_library
from .pdk_families import pdk_variant_family
from .place_and_route_base import _EXTRACT_DECK_FOR_CELL_LIBRARY, PlaceAndRouteError

_WHERE = "request.library.extract_deck"


def validate_extract_deck_name(value: Any) -> str:
    """``value`` as a deck name ``klt extract --parasitics`` accepts. Every
    registered extraction deck carries a parasitics table."""
    names = known_extraction_deck_names()
    if not isinstance(value, str) or value not in names:
        raise PlaceAndRouteError(
            f"{_WHERE} must be one of: {', '.join(names)} (got {value!r})"
        )
    return value


def check_extract_deck_matches_table(cell_library: str, named: str | None) -> None:
    """Refuse a ``named`` deck that contradicts ``cell_library``'s built-in
    entry. Repeating the entry's own deck is accepted."""
    builtin = _EXTRACT_DECK_FOR_CELL_LIBRARY.get(cell_library)
    if named is not None and builtin is not None and named != builtin:
        raise PlaceAndRouteError(
            f"{_WHERE} is '{named}', but cell_library '{cell_library}' has the "
            f"built-in extract deck '{builtin}' -- omit the field or name "
            f"'{builtin}'"
        )


def check_extract_deck_family(
    library: dict[str, Any] | None,
    cell_library: str,
    requested_corner: str | None,
    *,
    variant: str | None,
    root: str | None,
) -> None:
    """Refuse a named deck whose process family is not the resolved PDK's.

    Such a deck reads the wrong GDS layers, so its extraction would annotate
    little or nothing while the run still succeeded. An unrecognised PDK
    variant has no family and is refused too: the match cannot be verified.

    The PDK is the one liberty resolution picks. When that resolution fails,
    nothing is judged here: the flow reports the failure itself, and a batch
    submitter need not have the library installed.
    """
    named = (library or {}).get("extract_deck")
    if named is None:
        return
    try:
        _path, _corner, pdk_info = resolve_liberty_for_cell_library(
            cell_library,
            requested_corner,
            PlaceAndRouteError,
            variant=variant,
            root=root,
        )
    except PlaceAndRouteError:
        return
    if pdk_variant_family(pdk_info["variant"]) != named:
        raise PlaceAndRouteError(
            f"{_WHERE} is '{named}', but the resolved PDK variant "
            f"'{pdk_info['variant']}' is not of the '{named}' process family "
            "(a variant's family is read from its name)"
        )
