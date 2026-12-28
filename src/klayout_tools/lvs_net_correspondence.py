"""``net_correspondence[]`` construction for ``klt lvs`` (issue #311).

Moved out of :mod:`klayout_tools.lvs_mismatch` verbatim (issue #9810): that
file sits at its per-file size-ratchet ceiling, and the owning-circuit and
anchor keys this builder now threads through :func:`~klayout_tools.\
lvs_net_identity.pair` would have grown it. ``lvs_mismatch`` re-exports
:func:`_build_net_correspondence`, so ``lvs._build_net_correspondence`` and
every existing import keep resolving.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .lvs_net_identity import _name_or_none, name_key, pair
from .lvs_supply_universe import (
    _is_unverified_supply_correspondence,
    _SupplyPinUniverse,
)

if TYPE_CHECKING:
    from .extract_net_locations import LayoutNetLocations


def _build_net_correspondence(
    logger: Any,
    supply_universe: _SupplyPinUniverse | None = None,
    layout_net_locations: LayoutNetLocations | None = None,
) -> list[dict[str, Any]]:
    """Turn ``logger.net_matches`` (every successful net pairing the
    comparer produced -- unambiguous and ambiguous alike) into the
    documented ``net_correspondence[]`` response field (issue #311).

    Each entry names the layout net and its reference counterpart via
    :func:`_name_or_none` (``expanded_name()``, the same helper
    ``mismatches[].net`` already uses -- so a label-merged net's ``A|B``
    alias join is represented identically here), plus a ``pin`` boolean:
    whether the *layout* net is one of the circuit's declared pins
    (``Net.pin_count() > 0``). Issue #5833 adds each side's per-report
    stable net id as ``layout_id``/``reference_id`` (cross-circuit display-
    name collisions stay joinable) and #9342 the net's own attachment list as
    ``*_structural_id`` (which also separates same-named nets of one circuit).
    Issue #9810 adds each side's owning circuit (``*_circuit``) and, where
    ``layout_net_locations`` can read the inline extraction back, the layout
    net's drawn ``layout_anchor`` -- one lookup per layout net, shared with
    the mismatch entries that name it (see :func:`pair`).
    ``same_circuits`` pins the layout/reference
    top circuits together before the compare runs (see ``run_lvs``), so a
    matched pair's declared-pin status agrees on both sides by
    construction -- reading it off the layout side is not a side/bias
    choice.

    A net can only be matched once per circuit, but the comparer logs one
    event per circuit scope; deduplicated on ``(scope, layout name,
    reference name)`` -- the same ``scope``-qualified identity
    ``_net_key`` uses elsewhere in this class. Scoping the key by circuit
    is essential: two distinct subcircuits routinely share a local net
    name (an internal ``MID``/``OUT``/``A``), and a name-only key would
    silently merge those unrelated nets into one entry -- dropping the
    other's correspondence and reporting the wrong ``pin`` flag for
    whichever won the dedup race (issue #311). Sorted by ``(reference,
    layout)`` so repeated runs against the same inputs diff clean,
    matching this module's existing determinism guarantee for
    ``mismatches[]`` (see ``_sort_key``).

    ``supply_universe`` (issue #2136, ``None`` for every ``reference.form``
    other than ``"gate-level-verilog"`` and for any run whose library
    pin orders could not be resolved) adds a ``heuristic`` boolean to every
    entry: ``True`` for a pairing that puts a layout supply net opposite a
    reference net that is not itself a supply pin (see
    :func:`_is_unverified_supply_correspondence`), ``False`` otherwise. The
    key is **omitted entirely** when ``supply_universe`` is ``None``, so a
    caller can tell "checked, and this pairing is genuine" (``False``) apart
    from "no supply universe was derivable, so nothing here was checked"
    (absent) -- and so every other reference form's output stays
    byte-identical to what it was before this issue.
    """
    net_ids = getattr(logger, "net_ids", None)
    seen: dict[tuple[int, str | None, str | None], dict[str, Any]] = {}
    for scope, layout_net, reference_net in logger.net_matches:
        layout_name = _name_or_none(layout_net)
        reference_name = _name_or_none(reference_net)
        key = (scope, layout_name, reference_name)
        if key in seen:
            continue
        entry = pair(
            net_ids,
            layout_net,
            reference_net,
            (name_key(scope, layout_net), name_key(scope, reference_net)),
            layout_net_locations,
        )
        entry["pin"] = bool(layout_net is not None and layout_net.pin_count() > 0)
        if supply_universe is not None:
            entry["heuristic"] = _is_unverified_supply_correspondence(
                layout_name, reference_name, supply_universe
            )
        seen[key] = entry
    return sorted(
        seen.values(),
        key=lambda entry: (entry["reference"] or "", entry["layout"] or ""),
    )
