"""The request errors a rejected path selection becomes: how an entry's
selection is quoted back, and the rows the resolution block
(:func:`klayout_tools._sta_path_selectors.resolution_lines`) prints parsed
into a message naming the entry index.

Split from :mod:`klayout_tools._sta_path_selectors`, which keeps request
validation and the session Tcl.
"""

from __future__ import annotations

from typing import Any

from ._sta_path_selectors import SelectionField, selector_fields
from ._sta_request_diag import extract_block as _extract_block


def endpoint_text(entry: dict[str, Any], side: str) -> str:
    """One endpoint's selection as requested: ``from 'ff_fb'`` or, for a
    port selector, ``from_port 'clk_in'``, with ``from_edge 'fall'`` after it
    when the edge is qualified (#10036)."""
    return " ".join(
        f"{key} {value!r}" for key, value in selector_fields(entry, side).items()
    )


def selector_text(entry: dict[str, Any]) -> str:
    """A validated entry's whole selection as requested, the way a request
    error quotes it: ``from 'ff_fb' through 'u_mux/X' to 'ff_fb'``."""
    selection = endpoint_text(entry, "from")
    if entry["through"] is not None:
        selection += f" through {entry['through']!r}"
    return f"{selection} {endpoint_text(entry, 'to')}"


#: The in-session ``error`` of a connectivity probe -- ``klt sta``'s
#: ``false_paths`` block (:mod:`klayout_tools._sta_exceptions`) and ``klt
#: place-and-route``'s multicycle validation: a selection whose objects
#: exist but that no timed path runs through.
NO_TIMED_PATH = "no timed path connects the selection"


def no_timed_path_error(name: str, entry: dict[str, Any]) -> str:
    """The request error of an exception entry whose selection matches
    existing objects but no timed path -- an exception must select at least
    one timed path, never a silent no-op."""
    return (
        f"{name}[{entry['index']}] rejected: the selection ({selector_text(entry)}) "
        "matches existing objects but no timed path runs through it -- an "
        "exception must select at least one timed path"
    )


# --------------------------------------------------------------------------- #
# Stdout parsing: the request error a rejected selector becomes
# --------------------------------------------------------------------------- #


def _format_resolution_error(
    index: str, message: str, selection_field: SelectionField
) -> str:
    field = f"{selection_field.name}[{index}]"
    parts = message.split(None, 2)
    if parts[0] in ("from", "to", "through", "from_port", "to_port") and len(parts) > 1:
        key, problem = parts[0], parts[1]
        detail = parts[2] if len(parts) > 2 else ""
        if problem == "matched_nothing":
            noun = {"through": "pin", "from_port": "port", "to_port": "port"}.get(
                key, "register or pin"
            )
            return f"{field}.{key} matches no {noun} in the linked design"
        if problem == "unclocked_register":
            return (
                f"{field}.{key} selects unclocked register '{detail}' -- "
                f"{selection_field.purpose} needs a clocked launch and capture"
            )
    if message == NO_TIMED_PATH:
        return (
            f"{field} rejected: the selection matches existing objects but no "
            "timed path runs through it -- an exception must select at least "
            "one timed path"
        )
    return f"{field}: {message}"


def selection_request_error(stdout: str, selection_field: SelectionField) -> str | None:
    """The request-error message for a session whose selector resolution
    rejected entries (rows between the field's own markers), or ``None``.
    Names the entry index, like ``post_route_sta``'s own port-check messages
    do."""
    block = _extract_block(stdout, selection_field.begin, selection_field.end)
    if block is None:
        return None
    details = []
    for line in block.splitlines():
        parts = line.split("\t")
        if parts[0] != selection_field.row or len(parts) < 3:
            continue
        details.append(
            _format_resolution_error(parts[1], parts[2].strip(), selection_field)
        )
    if not details:
        return None
    return f"{selection_field.name} rejected: " + "; ".join(details)
