"""The layout-side resistor ``fixed_offset_ohm`` correction of ``klt lvs``
and the request option that switches it off (issues #559, #585, #3017 and
#9923).

Whenever ``layout.deck`` names a deck, ``klt lvs`` applies each opted-in
resistor row's width correction to the folded resistance, then adds its head
term (``fixed_offset_ohm`` plus ``end_term_ohm_um / W``) once per device: after
``Netlist.combine_devices()`` under ``options.combine_devices`` (issue #559
for inline extraction, #585 for the pre-extracted ``layout.netlist`` shape),
netlist-wide under ``options.combine_devices_per_circuit`` (issue #1557).
That couples two independent things to the one field: since #1157 a
bulk-bearing drawn resistor's ``X`` card is read back as a resistor device
only through ``layout.deck``, and that same field switches the correction
on. A pre-extracted netlist written the default way already carries one head
term per written ``r`` (``klt extract`` applied it per primitive), so a
caller comparing a series chain against a reference that states the chained
per-primitive resistance could recover the devices or compare ``R`` as
written, never both.

``options.apply_resistor_fixed_offset`` (issue #9923, default ``true``)
separates the two: ``false`` keeps every deck-driven recovery and skips the
correction, so the written ``r`` values are compared as they stand. Parsed
by :func:`parse_apply_resistor_fixed_offset`, echoed and replayed through
:func:`apply_resistor_fixed_offset_option`, and applied through
:func:`apply_layout_resistor_offset` /
:func:`post_combine_resistor_offset` -- so the two call sites in ``lvs.py``
carry no branch of their own for it.

The fold disclosure that correction makes possible,
:func:`_series_fold_offset_absorbed_warnings` (issue #3017), lives here too:
``lvs_combine`` only ever reached it through this correction. Its parallel
counterpart (issue #12413) is :mod:`klayout_tools.lvs_resistor_parallel_fold`.

Split out of ``lvs.py``/``lvs_combine.py`` so the per-file size ratchet
holds. Nothing here imports ``lvs`` back, so ``lvs.py`` imports this module
at module level like ``lvs_combine``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from .extract_device_corrections import apply_resistor_fixed_offset_corrections
from .lvs_base import CATEGORY_DEVICE_SERIES_FOLD_OFFSET_ABSORBED, LvsError
from .lvs_mismatch import _mismatch
from .lvs_resistor_parallel_fold import parallel_fold_offset_absorbed_warnings

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks import ExtractionDeck
    from .lvs_combine_lineage import FoldLineage
    from .lvs_run_options import _LvsRunOptions


def parse_apply_resistor_fixed_offset(options: Mapping[str, Any]) -> bool:
    """``options.apply_resistor_fixed_offset`` (issue #9923, default
    ``True``): whether this run applies the layout deck's resistor
    ``fixed_offset_ohm`` correction at all. A non-boolean is a request
    error."""
    value = options.get("apply_resistor_fixed_offset", True)
    if not isinstance(value, bool):
        raise LvsError("options.apply_resistor_fixed_offset must be a JSON boolean")
    return value


def apply_resistor_fixed_offset_option(value: Any) -> dict[str, Any]:
    """``{"apply_resistor_fixed_offset": False}`` when ``value`` is ``False``
    (the effective option, or the committed report's echo of it), else
    ``{}``.

    Used both to echo the option and to replay it -- the
    ``_compare_timeout_replay_options`` convention (issue #4165): ``true`` is
    the default, so a request without the option leaves the report and the
    reconstructed request byte-identical to before, while a committed report
    that switched the correction off re-runs with it off instead of running
    the corrected compare and reporting its different verdict as drift.
    """
    return {"apply_resistor_fixed_offset": False} if value is False else {}


def apply_layout_resistor_offset(
    netlist: kdb.Netlist, deck: ExtractionDeck, opts: _LvsRunOptions
) -> None:
    """The netlist-wide correction ``options.combine_devices_per_circuit``
    applies before any combine (issue #1557) -- unless
    ``options.apply_resistor_fixed_offset`` is ``false`` (issue #9923)."""
    if opts.apply_resistor_fixed_offset:
        apply_resistor_fixed_offset_corrections(netlist, deck)


def post_combine_resistor_offset(
    pre_combine_netlist: kdb.Netlist,
    netlist: kdb.Netlist,
    deck: ExtractionDeck,
    opts: _LvsRunOptions,
    lineage: FoldLineage,
    *,
    combine_incomplete: bool,
) -> list[dict[str, Any]]:
    """Apply the deferred correction once per surviving device (issues #559/#585).

    After a symmetric rollback the correction applies to each restored
    primitive, and ``combine_incomplete`` suppresses the series fold
    disclosure (issue #3017); ``lineage``, the run's fold lineage, is empty
    then, which suppresses the parallel one (issue #12413). Turning off
    ``options.apply_resistor_fixed_offset`` skips the correction and both
    disclosures (issue #9923).
    """
    if not opts.apply_resistor_fixed_offset:
        return []
    apply_resistor_fixed_offset_corrections(netlist, deck)
    return [
        *_series_fold_offset_absorbed_warnings(
            pre_combine_netlist, netlist, deck, combine_incomplete=combine_incomplete
        ),
        *parallel_fold_offset_absorbed_warnings(
            pre_combine_netlist, netlist, deck, lineage.sides["layout"].parallel
        ),
    ]


def _series_chain_lengths(pre_circuit: Any, class_name: str, interior: set[str]):
    """Map ``(net_a, net_b)`` (sorted expanded net names) to the lengths of
    every pure series chain of ``class_name`` devices in `pre_circuit`
    running between those two non-interior nets through `interior` nets
    only (a lone device between two non-interior nets is a chain of 1)."""
    edges: dict[str, list[tuple[Any, str]]] = {}
    for device in pre_circuit.each_device():
        if device.device_class().name != class_name:
            continue
        net_a, net_b = device.net_for_terminal(0), device.net_for_terminal(1)
        if net_a is None or net_b is None:
            continue
        name_a, name_b = net_a.expanded_name(), net_b.expanded_name()
        edges.setdefault(name_a, []).append((device, name_b))
        edges.setdefault(name_b, []).append((device, name_a))

    chains: dict[tuple[str, str], list[int]] = {}
    for start, incident in edges.items():
        if start in interior:
            continue
        for first_device, first_next in incident:
            length, previous, here = 1, first_device, first_next
            while here in interior:
                onward = [e for e in edges.get(here, []) if e[0] is not previous]
                if len(onward) != 1:
                    break  # a branch or dead end, not a pure series chain
                previous, here = onward[0]
                length += 1
            else:
                key = (min(start, here), max(start, here))
                # Each chain is walked from both ends; keep one direction.
                if start <= here:
                    chains.setdefault(key, []).append(length)
    return chains


def _resistor_head_term_ohm(device: Any, fixed_offset: float, end_term: float) -> float:
    """``fixed_offset_ohm + end_term_ohm_um / W`` for one resistor `device`
    (the head term the #559 correction charges once; ``end_term_ohm_um`` is
    skipped when the class has no usable ``W``, as the correction does)."""
    width = device.parameter("W") if end_term else None
    return fixed_offset + (end_term / width if width else 0.0)


def _series_fold_offset_absorbed_warnings(
    pre_combine_netlist: Any,
    netlist: Any,
    deck: Any,
    *,
    combine_incomplete: bool = False,
) -> list[dict[str, Any]]:
    """One ``severity: "warning"``
    :data:`CATEGORY_DEVICE_SERIES_FOLD_OFFSET_ABSORBED` entry per post-combine
    resistor that is a fold of N>1 series primitives of a class with a
    nonzero ``fixed_offset_ohm`` (issue #3017).

    The deferred correction (#559, ``apply_resistor_fixed_offset_corrections``)
    charges the offset once per surviving device, so a fold of a netlist
    extracted with the correction deferred absorbs ``(N-1) *
    fixed_offset_ohm`` the drawn chain physically carries. A
    default-extracted netlist instead carries one head term per *written*
    ``r``. The correction rescales the entire folded sum for the deck's
    width offset before adding a head term (issue #9923). The entry names
    both readings rather than asserting the
    deferred pairing's arithmetic for a run that cannot tell them apart, and
    is not emitted at all when ``options.apply_resistor_fixed_offset`` left
    the correction off. N is derived from `pre_combine_netlist` topology: the
    survivor's two end nets are walked back through the nets the fold
    emptied. Only a **pure series chain** is reported -- when more than one
    chain (or a parallel primitive) joins the same two end nets, N cannot be
    attributed to the survivor, so no entry is emitted rather than a guessed
    one.

    Call after the correction ran, so ``fraction_of_r`` uses the final ``R``.
    Returns ``[]`` when `combine_incomplete` (a symmetric degrade folded
    nothing).
    """

    offsets = {
        resistor.name.lower(): resistor
        for resistor in deck.resistors
        if resistor.fixed_offset_ohm or resistor.end_term_ohm_um
    }
    if combine_incomplete or not offsets:
        return []

    warnings: list[dict[str, Any]] = []
    for circuit in netlist.each_circuit():
        pre_circuit = pre_combine_netlist.circuit_by_name(circuit.name)
        if pre_circuit is None:
            continue
        post_nets = {net.expanded_name() for net in circuit.each_net()}
        interior = {net.expanded_name() for net in pre_circuit.each_net()} - post_nets
        if not interior:
            continue
        chain_cache: dict[str, Any] = {}
        for device in circuit.each_device():
            device_class = device.device_class()
            resistor = offsets.get(device_class.name.lower())
            if resistor is None:
                continue
            fixed_offset = resistor.fixed_offset_ohm
            offset = _resistor_head_term_ohm(
                device, fixed_offset, resistor.end_term_ohm_um
            )
            net_a, net_b = device.net_for_terminal(0), device.net_for_terminal(1)
            if net_a is None or net_b is None:
                continue
            if device_class.name not in chain_cache:
                chain_cache[device_class.name] = _series_chain_lengths(
                    pre_circuit, device_class.name, interior
                )
            name_a, name_b = net_a.expanded_name(), net_b.expanded_name()
            key = (min(name_a, name_b), max(name_a, name_b))
            lengths = chain_cache[device_class.name].get(key, [])
            if len(lengths) != 1 or lengths[0] < 2:
                continue
            folded = lengths[0]
            absorbed = (folded - 1) * offset
            r_final = device.parameter("R")
            fraction = absorbed / r_final if r_final else None
            width_correction = (
                "The correction first scales the folded resistance by W / "
                "(W + width_offset_um) when both widths are nonzero "
                f"(width_offset_um = {resistor.width_offset_um:g} µm). "
                if resistor.width_offset_um
                else ""
            )
            warnings.append(
                _mismatch(
                    CATEGORY_DEVICE_SERIES_FOLD_OFFSET_ABSORBED,
                    "warning",
                    f"options.combine_devices folded {folded} series "
                    f"{device_class.name} primitives in circuit "
                    f"{circuit.name!r} into one device ({device.name or '<unnamed>'}) "
                    f"with a final layout R of {r_final:.12g} ohm. {width_correction}"
                    "The correction charged the head term "
                    f"({offset!r} ohm: fixed_offset_ohm + end_term_ohm_um / W) once. "
                    "With deferred extraction (klt extract "
                    "--defer-resistor-fixed-offset), the written r values carry only "
                    f"body resistance, so the extra {absorbed!r} ohm ((N-1) * head "
                    "term) was not charged to the compare. "
                    "With a default-extracted netlist, each written r already includes "
                    "its own head term. The correction acts on that entire sum before "
                    "adding one more head term. To compare the written r values "
                    "as they stand, set options.apply_resistor_fixed_offset to false "
                    "(see docs/cli/lvs.md, "
                    "'device.series_fold_offset_absorbed')",
                    "layout",
                    details={
                        "circuit": circuit.name,
                        "device": device.name or None,
                        "class": device_class.name,
                        "folded_primitives": folded,
                        "fixed_offset_ohm": fixed_offset,
                        "end_term_ohm": offset - fixed_offset,
                        "absorbed_offset_ohm": absorbed,
                        "fraction_of_r": fraction,
                    },
                )
            )
    return warnings
