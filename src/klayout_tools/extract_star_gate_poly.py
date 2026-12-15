"""Where a lumped net's dead-end gate poly belongs in the star (issue #9918).

``klt extract --parasitics`` measures each net's series R as a sum over
conductor roles and distributes that total as a star, one leg per device
terminal, weighted by terminal position. The poly role subtracts the MOS
gate *channel* (issue #226) but keeps every other poly shape of the net: the
gate leads, the comb that ties a multi-finger device's fingers together, the
poly run into a resistor head. On a net that ties several gates to terminals
carrying DC current -- a resistor divider node with eight gate fingers on it
-- those shapes made the poly term 90-99 % of ``resistance_ohm``, and the
star then put tens of kiloohms in series with the resistor heads, whose own
metal path is under a hundred ohms. Gate poly carries no DC current: it is
a dead-end branch off the net's backbone, and a lumped star has exactly one
thing it can do with it -- give it to the gate legs, and only to them.

Not every poly ohm of such a net is dead-end, though: a strip joining two
resistor heads carries the current, and moving it onto the gate legs would
*remove* real path resistance. So the star moves only the **dead-end share**
Pass 1 measured from the geometry
(:func:`klayout_tools.extract_poly_dead_end.poly_dead_end_ohm`, the net
entry's ``poly_dead_end_ohm``); the rest of the poly term stays in the
backbone with the metal.

:func:`star_leg_resistances` is the drop-in leg computation for
:func:`klayout_tools.extract_parasitics_emit.emit_star_topology`. A net with
at least one MOS gate terminal *and* at least one non-gate terminal splits
its total into a **dead-end** part and a **backbone** part (the metal and the
through poly). The backbone keeps today's position weights over every leg;
the dead-end part is re-weighted over the gate legs alone, so a non-gate leg
carries backbone only. The legs still sum back to the net's total, the
invariant the star has always kept. Every other net -- no gate, no non-gate
terminal, no dead-end poly, or no measurement -- gets the pre-#9918 legs
byte-for-byte.

The dead-end share is applied as a fraction of the net's own ``by_layer[]``
total, so a net whose ``resistance_ohm`` another model replaced
(``--mom-net``, ``klt pex``'s graph-selected scalar) still splits
proportionally and still sums to the replaced total. The poly and metal role
terms, with a census of the net's gate and non-gate legs, also feed the
``poly_dominance`` integrity finding (:func:`poly_dominance_fields`).

This is a **private implementation module, not part of the public API**,
and a leaf like its siblings: it imports only
:mod:`klayout_tools.extract_parasitic_body` and
:mod:`klayout_tools.extract_terminal_topology`, never ``extract`` or
``extract_parasitics``.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

from .extract_parasitic_body import body_adjusted_star_weights
from .extract_terminal_topology import (
    _terminal_star_positions_um,
    _terminal_star_weights,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

#: The ``by_layer[].layer`` name of the poly role, as ``_build_net_by_layer``
#: reports it (the ``ParasiticsDeck`` field the coefficient came from).
POLY_ROLE = "poly"

#: The ``by_layer[].layer`` name prefix of the metal roles (``metal0``,
#: ``metal1``, ...).
METAL_ROLE_PREFIX = "metal"


def gate_terminal_flags(terminal_refs: Sequence[Any]) -> list[bool]:
    """Parallel per-terminal flags: which of ``terminal_refs`` (KLayout
    ``DeviceTerminalRef`` objects, as ``Net.each_terminal()`` yields) are a
    MOS gate -- the ``G`` terminal of a ``DeviceClassMOS3Transistor`` or its
    ``MOS4`` subclass, the same classification
    :func:`klayout_tools.extract_graph_mos.shared_net_gates` applies. Every
    other terminal -- S/D/B, a resistor or capacitor plate, a BJT pin -- is a
    non-gate terminal."""
    import klayout.db as kdb

    return [
        ref.terminal_def().name == "G"
        and isinstance(ref.device().device_class(), kdb.DeviceClassMOS3Transistor)
        for ref in terminal_refs
    ]


def _term_ohm(entry: Mapping[str, Any]) -> float:
    """One ``by_layer[]`` entry's series-R term, ``0.0`` when absent."""
    return float(entry.get("resistance_ohm") or 0.0)


def poly_resistance_ohm(by_layer: Iterable[Mapping[str, Any]] | None) -> float:
    """The net's poly series-R term from ``by_layer[]`` (ohms); ``0.0`` for
    a net whose entry carries no ``by_layer`` or no poly role."""
    return math.fsum(
        _term_ohm(entry) for entry in by_layer or () if entry.get("layer") == POLY_ROLE
    )


def metal_resistance_ohm(by_layer: Iterable[Mapping[str, Any]] | None) -> float:
    """The net's summed ``metal<i>`` series-R terms from ``by_layer[]``
    (ohms). Any other non-poly role (an optional ``diffusion`` term) is
    neither here nor in :func:`poly_resistance_ohm`."""
    return math.fsum(
        _term_ohm(entry)
        for entry in by_layer or ()
        if str(entry.get("layer", "")).startswith(METAL_ROLE_PREFIX)
    )


def dead_end_share(
    by_layer: Iterable[Mapping[str, Any]] | None, dead_end_ohm: float | None
) -> float:
    """The dead-end poly's fraction of a net's summed ``by_layer[]`` series
    R, clamped to ``[0, 1]``; ``0.0`` when nothing was measured
    (``dead_end_ohm`` is ``None``), the breakdown is absent or sums to
    nothing. The dead-end part is a part of the poly term, so it is capped
    at the breakdown's own poly term: a breakdown with no poly role never
    splits, whatever figure it is handed. Applied to the leg budget rather
    than used as an ohm value, so a replaced ``resistance_ohm`` still splits
    proportionally (see the module docstring)."""
    entries = list(by_layer or ())
    total = math.fsum(_term_ohm(entry) for entry in entries)
    if total <= 0.0 or not dead_end_ohm or dead_end_ohm <= 0.0:
        return 0.0
    return min(dead_end_ohm, poly_resistance_ohm(entries)) / total


def poly_dominance_fields(
    by_layer: Iterable[Mapping[str, Any]] | None,
    terminal_refs: Sequence[Any],
    dead_end_ohm: float | None = None,
    hub_only: frozenset[int] = frozenset(),
) -> dict[str, Any]:
    """The ``IntegrityRecordBuilder.add_net`` keyword arguments the
    ``poly_dominance`` finding reads (issue #9918): ``poly_resistance_ohm``
    and ``metal_resistance_ohm`` (:func:`poly_resistance_ohm` /
    :func:`metal_resistance_ohm` over ``by_layer``), ``poly_dead_end_ohm``
    (the measured dead-end part of the poly term, ``None`` when Pass 1 did
    not measure one), ``gate_terminal_count`` (:func:`gate_terminal_flags`
    over ``terminal_refs``) and ``non_gate_terminals`` (each non-gate
    terminal as ``"<device>.<terminal>"``, in ``terminal_refs`` order -- the
    spelling the finding lists).

    The census is of the **legs the net emits**, the same set
    :func:`star_leg_resistances` splits over: a terminal in ``hub_only``
    (every terminal under ``drop-r``, the body terminals under
    ``drop-r-body``) stays on the hub with no leg, so it is neither a gate
    leg nor a non-gate leg here -- a gate-plus-body net under
    ``drop-r-body`` is a gate-only net, as far as the star is concerned.

    Call it before anything edits the circuit: a terminal ref picked up from
    ``Net.each_terminal()`` need not still resolve to its terminal once the
    emitters have moved terminals and created devices."""
    gate_flags = gate_terminal_flags(terminal_refs)
    legs = [
        (ref, gate)
        for i, (ref, gate) in enumerate(zip(terminal_refs, gate_flags, strict=True))
        if i not in hub_only
    ]
    return {
        "poly_resistance_ohm": poly_resistance_ohm(by_layer),
        "metal_resistance_ohm": metal_resistance_ohm(by_layer),
        "poly_dead_end_ohm": dead_end_ohm,
        "gate_terminal_count": sum(gate for _, gate in legs),
        "non_gate_terminals": tuple(
            f"{ref.device().expanded_name()}.{ref.terminal_def().name}"
            for ref, gate in legs
            if not gate
        ),
    }


def _splits_gate_poly(gate_flags: Sequence[bool], hub_only: frozenset[int]) -> bool:
    """Whether the gate-poly split applies: the leg set has at least one
    gate leg *and* at least one non-gate leg. A net whose legs are all gates
    keeps the plain star (every leg is a poly lead anyway), and a net with no
    gate keeps it too (its poly is its own current path)."""
    legs = [flag for i, flag in enumerate(gate_flags) if i not in hub_only]
    return any(legs) and not all(legs)


def star_leg_resistances(
    r_total_ohm: float,
    entry: Mapping[str, Any],
    terminal_refs: Sequence[Any],
    hub_only: frozenset[int],
) -> list[float]:
    """One series resistance per terminal of ``terminal_refs`` (ohms),
    ``0.0`` for every ``hub_only`` index -- the values
    :func:`klayout_tools.extract_parasitics_emit.emit_star_topology` writes
    as the star's legs (before its own minimum-resistance clamp).

    Default: the pre-#9918 star, ``r_total_ohm`` times the position weights
    of :func:`klayout_tools.extract_parasitic_body.
    body_adjusted_star_weights` (so a ``drop-r-body`` net keeps its
    signal-only re-normalization). When Pass 1 measured a dead-end part of
    the net's poly term (``entry["poly_dead_end_ohm"]``, a share of
    ``entry["by_layer"]``'s total) and the legs mix MOS gates with non-gate
    terminals, the budget is split instead:

    - ``backbone = r_total_ohm * (1 - share)`` -- the metal and every poly
      ohm on a path between non-gate ports -- keeps the position weights over
      every leg: a terminal's strap is part of its own path whatever it is;
    - ``dead_end = r_total_ohm * share`` is re-weighted over the gate legs
      only, by each gate's distance from the gate group's own centroid.

    A non-gate leg therefore carries ``backbone * weight`` and a gate leg
    ``backbone * weight + dead_end * gate_weight``; the two weights each sum
    to ``1.0`` over their own set, so the legs still sum to ``r_total_ohm``.
    """
    positions = _terminal_star_positions_um(list(terminal_refs))
    weights = body_adjusted_star_weights(positions, hub_only)
    legs = [r_total_ohm * weight for weight in weights]
    share = dead_end_share(entry.get("by_layer"), entry.get("poly_dead_end_ohm"))
    gate_flags = gate_terminal_flags(terminal_refs)
    if share <= 0.0 or not _splits_gate_poly(gate_flags, hub_only):
        return legs
    backbone_ohm = r_total_ohm * (1.0 - share)
    dead_ohm = r_total_ohm * share
    gate_weights = iter(
        _terminal_star_weights(
            [
                position
                for i, position in enumerate(positions)
                if gate_flags[i] and i not in hub_only
            ]
        )
    )
    for i in range(len(legs)):
        if i in hub_only:
            continue
        legs[i] = backbone_ohm * weights[i]
        if gate_flags[i]:
            legs[i] += dead_ohm * next(gate_weights)
    return legs
