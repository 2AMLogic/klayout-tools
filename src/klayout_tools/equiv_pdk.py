"""The top-level ``pdk`` selector of a ``klt equiv`` request (issue #10194).

A gate-level pair needs its cell library, but a request could name a liberty
only by path, so a committed request carried one host's install layout. An
optional ``pdk: {"cell_library": ..., "corner": ...}`` now names it the way
``klt synthesize`` and ``klt sta`` do: resolved through the shared
installed-PDK lookup
(:func:`klayout_tools.pdk_cells.resolve_liberty_for_cell_library`) and used
as the ``liberty`` of either side that omits its own. A side's explicit
``liberty`` keeps precedence and its request-relative/absolute semantics,
and an unusable selector is a request error, never a silent no-op.

Leaf module of the ``equiv`` group, like ``equiv_aux``: it imports nothing
else from the group, so ``equiv_report`` can use it without a cycle. It holds
the whole selector path -- validation, resolution, application to the sides
and the provenance arguments -- rather than ``equiv_report`` itself, which
sits against the file-size ratchet.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ._request_fields import check_known_fields
from .equiv_errors import EquivError
from .pdk_cells import resolve_liberty_for_cell_library

#: The selector's whole surface -- the two keys ``klt synthesize``'s own
#: ``pdk`` block has.
_PDK_SELECTOR_KEYS = ("cell_library", "corner")


@dataclass(frozen=True)
class _PdkLiberty:
    """A resolved ``request.pdk`` selector: the Liberty file the installed PDK
    ships for ``cell_library`` at ``corner`` (the *resolved* corner -- the
    library's nominal one when the request gave none), and ``pdk_info``, the
    :func:`klayout_tools.pdk.find_pdk` result naming the install it came
    from."""

    cell_library: str
    corner: str
    liberty_path: str
    pdk_info: dict[str, Any]


def _resolve_pdk_selector(request_doc: dict[str, Any]) -> _PdkLiberty | None:
    """``request.pdk`` resolved, or ``None`` when the request gives no
    selector (absent or ``null``).

    Raises :class:`EquivError` for every unusable selector, naming the field
    or the selection that failed: not an object, a missing/empty
    ``cell_library``, a malformed ``corner``, an unknown key (the shared
    :func:`~klayout_tools._request_fields.check_known_fields`), or a library
    or corner no installed PDK ships -- the shared lookup's own "liberty not
    found for deck" message, prefixed with the request field that asked.
    """
    spec = request_doc.get("pdk")
    if spec is None:
        return None
    if not isinstance(spec, dict):
        raise EquivError("request.pdk must be a JSON object")
    check_known_fields(
        spec, _PDK_SELECTOR_KEYS, verb="equiv", error_cls=EquivError, section="pdk"
    )
    cell_library = spec.get("cell_library")
    if not isinstance(cell_library, str) or not cell_library:
        raise EquivError("request.pdk.cell_library is required")
    corner = spec.get("corner")
    if corner is not None and not (isinstance(corner, str) and corner):
        raise EquivError("request.pdk.corner must be a non-empty string when given")
    try:
        liberty_path, resolved_corner, pdk_info = resolve_liberty_for_cell_library(
            cell_library, corner, EquivError
        )
    except EquivError as exc:
        raise EquivError(f"request.pdk: {exc}") from exc
    return _PdkLiberty(cell_library, resolved_corner, liberty_path, pdk_info)


def _resolve_request_sides(
    request_doc: dict[str, Any],
    request_dir: str,
    resolve_side: Callable[..., dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any], _PdkLiberty | None]:
    """``request.gold``/``request.gate`` resolved by ``resolve_side`` -- the
    side resolver a run and cheap ``--check`` share, injected so this leaf
    never imports ``equiv_report`` -- with the selector's Liberty on each
    side that omits its own.

    Returns ``(gold, gate, selector)``, the third being the selector that
    supplied a side's ``liberty``: ``None`` when the request gave none, and
    also when both sides named an explicit ``liberty``. Such a selector is
    still validated first (an unusable one is a request error), but nothing
    of it was read, so no run records it.
    """
    selector = _resolve_pdk_selector(request_doc)
    gold = resolve_side(request_doc.get("gold"), request_dir, "gold")
    gate = resolve_side(request_doc.get("gate"), request_dir, "gate")
    if selector is None:
        return gold, gate, None
    selected = selector.liberty_path
    for side in (gold, gate):
        if side["liberty"] is None:
            side["liberty"] = selected
    supplied = selector if selected in (gold["liberty"], gate["liberty"]) else None
    return gold, gate, supplied


def _pdk_provenance_kwargs(selector: _PdkLiberty | None) -> dict[str, Any]:
    """The keyword arguments
    :func:`klayout_tools._provenance.build_provenance` needs to record
    ``selector``: its Liberty file as the run's deck, named
    ``<cell_library>__<corner>`` exactly as ``klt synthesize`` names it, with
    the resolved install as the PDK. ``{}`` for ``None``, which leaves
    ``provenance.pdk``/``provenance.deck`` ``null`` as an explicit-only
    request always has."""
    if selector is None:
        return {}
    return {
        "deck_name": f"{selector.cell_library}__{selector.corner}",
        "deck_path": selector.liberty_path,
        "pdk": selector.pdk_info,
    }
