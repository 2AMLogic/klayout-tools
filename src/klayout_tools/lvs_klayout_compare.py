"""KLayout netlist comparison and the results passed to LVS report assembly.

Per-pass ``NetlistComparer`` construction lives in
:mod:`klayout_tools.lvs_comparer_setup` (issue #9361's size split).
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from .lvs_combine_ids import drop_renewed_device_class_mismatches
from .lvs_comparer_setup import _ComparerSetup, _setup_comparer
from .lvs_device_class_pairs import (
    device_class_pair_disclosures,
    equivalent_class_names,
    resolve_device_class_pairs,
)
from .lvs_device_correspondence import build_device_correspondence
from .lvs_mom_size import apply_mom_size_compare, mom_size_disclosures
from .lvs_pass_through import pass_through_findings, prepare_pass_through
from .lvs_placeholder_values import _apply_layout_placeholder_values
from .lvs_progress import COMPARE, staged
from .lvs_resistor_bends import enable_bend_parameter_comparison
from .lvs_tolerance_passes import run_tolerance_passes

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks.extraction import ExtractionDeck
    from .extract_net_locations import LayoutNetLocations
    from .lvs import _ConstantNetBinding
    from .lvs_derived_anchors import _DerivedAnchors
    from .lvs_pin_anchors import _TopLevelPinAnchor
    from .lvs_reference_stage import _ReferenceStage
    from .lvs_run_options import _LvsRunOptions


@dataclass(kw_only=True)
class _CompareResult:
    """Engine outputs and disclosures. Netgen supplies only the common fields."""

    status: str
    mismatches: list[dict[str, Any]]
    engine_version: str | None
    netgen_binary: str | None
    net_correspondence: list[dict[str, Any]] | None
    counts: dict[str, dict[str, int]]
    placeholder_warnings: list[dict[str, Any]]
    bulk_warnings: list[dict[str, Any]] = field(default_factory=list)
    short_nets_warnings: list[dict[str, Any]] = field(default_factory=list)
    tolerance_warnings: list[dict[str, Any]] = field(default_factory=list)
    compare_parameter_warnings: list[dict[str, Any]] = field(default_factory=list)
    #: Issue #9361: one `device.class_paired` warning per declared pair.
    class_pair_warnings: list[dict[str, Any]] = field(default_factory=list)
    ignore_mos_bulk_warnings: list[dict[str, Any]] = field(default_factory=list)
    geometry_warnings: list[dict[str, Any]] = field(default_factory=list)
    anchor_warnings: list[dict[str, Any]] = field(default_factory=list)
    constant_warnings: list[dict[str, Any]] = field(default_factory=list)
    device_parameter_coverage: list[dict[str, Any]] | None = None
    equivalent_pins_applied: dict[str, list[list[str]]] = field(default_factory=dict)
    same_nets_hints: list[tuple[str, str]] = field(default_factory=list)
    anchored_pins: list[_TopLevelPinAnchor] = field(default_factory=list)
    constant_bindings: list[_ConstantNetBinding] = field(default_factory=list)
    passive_pairing: dict[str, Any] | None = None
    derived_anchors: _DerivedAnchors | None = None
    #: Issue #10568: ``None`` on the netgen engine, whose report pairs no devices.
    device_correspondence: list[dict[str, Any]] | None = None
    #: Issue #12104: `pin.grouping` errors, which `run_lvs` forces `mismatch` on.
    grouping_findings: list[dict[str, Any]] = field(default_factory=list)


@staged(COMPARE)
def _run_klayout_compare(
    *,
    request: dict[str, Any],
    opts: _LvsRunOptions,
    layout_netlist: kdb.Netlist,
    reference_netlist: kdb.Netlist,
    layout_circuit: kdb.Circuit,
    reference_circuit: kdb.Circuit,
    reference: _ReferenceStage,
    layout_deck_name: str | None,
    layout_deck: ExtractionDeck | None,
    reference_deck_name: str | None,
    combine_lineage: Any = None,
    layout_placeholder_classes: Mapping[str, str] | None = None,
    layout_net_locations: LayoutNetLocations | None = None,
    top_pin_texts: dict[int, list[str]] | None = None,
    wired_before_flatten: frozenset[int] = frozenset(),
) -> _CompareResult:
    """Apply the request hooks, compare the circuits and classify mismatches.

    ``layout_net_locations`` (issue #9502) is the inline extraction's
    net-shape handle, handed to the classification so its ``net.merged``/
    ``net.split`` entries can say where in the layout they are; ``None``
    for every layout shape but an inline ``layout.file``.
    """
    from . import lvs
    from .lvs_derived_anchors import derived_anchor_warnings
    from .lvs_passive_pairing import curated_pairing

    tolerance_warnings: list[dict[str, Any]] = []
    # Suppress property mismatches for every disabled (class, parameter) pair.
    # For coverage, track the source of each exclusion separately. A deck
    # default or caller option only narrows coverage for parameters that were
    # primary before the hook ran. Previously secondary parameters retain
    # their built-in reason (#2461, #2654).
    excluded_parameters: set[tuple[str, str]] = set()
    placeholder_excluded: set[tuple[str, str]] = set()
    deck_narrowed: set[tuple[str, str]] = set()
    compare_scoped_narrowed: set[tuple[str, str]] = set()

    # Issue #2653: resolve a mask-option (metal-option/probe-pad/e-fuse
    # trim) reference's behavioural option construct to one concrete drawn
    # state *before* anything else below -- every other reference-side
    # normalisation here (`device_bulk`, placeholder values,
    # `compare_parameters`, the coverage summary) should see the resolved
    # device/net set. Opt-in via `hints.short_nets`; a no-op (returns `[]`)
    # without it, so a reference with no option construct is unchanged.
    short_nets_warnings = lvs._apply_short_nets_hint(
        request.get("hints") or {},
        reference_netlist,
        reference_circuit,
    )

    # Issue #506: normalise the reference side's device classes up to the
    # layout side's terminal list *before* the comparer is constructed, so
    # a deck's bulk-terminal flavour (e.g. a `bulk_to_substrate` resistor's
    # three-terminal `RES_X`) can be compared against a schematic-derived
    # reference that does not model that terminal. Runs after the
    # `combine_devices()` step so combining still sees each side's own
    # classes, and returns the `warning` disclosures appended further down.
    bulk_warnings = lvs._apply_reference_device_bulk(
        reference.reference_device_bulk,
        layout_netlist,
        reference_netlist,
    )

    # Issue #1907: same placement rationale as `_apply_reference_device_bulk`
    # -- a `form: "subckt-call"` conversion's placeholder `0` value has to
    # leave the comparison *before* the comparer is constructed, since
    # `NetlistComparer` reads each class's `equal_parameters` when it seeds
    # device equivalence. Runs after `combine_devices()` for the same
    # reason, and returns the `warning` disclosures appended further down.
    # Issue #9361: the layout-side twin, for a placeholder a
    # `layout.form: "subckt-call"` conversion wrote (an empty spec on every
    # other layout shape, so those requests are unchanged).
    placeholder_warnings = lvs._apply_reference_placeholder_values(
        reference.reference_placeholder_classes,
        layout_netlist,
        reference_netlist,
        placeholder_excluded,
    ) + _apply_layout_placeholder_values(
        layout_placeholder_classes,
        layout_netlist,
        reference_netlist,
        placeholder_excluded,
    )

    # Issue #9361: `options.device_class_pairs` -- validated here, where
    # both netlists are resolved, and applied to every comparer pass below
    # (comparer state, like the hints and anchors). A typo is a request
    # error, never a class that silently pairs by name again.
    class_pairs = resolve_device_class_pairs(
        opts.device_class_pairs, layout_netlist, reference_netlist
    )
    # The same declarations as bare lower-cased name pairs: what the
    # report-side recovery of a device pair the comparer never made (issue
    # #282) reads, so it pairs classes exactly as the comparer just did.
    equivalent_classes = equivalent_class_names(class_pairs)

    # Issue #9428: a reference resistor card that states `b=`/`ps=` puts the
    # folded-body measurements in the compare for that class -- before the
    # scopes below, so an explicit `compare_parameters` still wins.
    enable_bend_parameter_comparison(layout_netlist, reference_netlist)

    # Issues #1928, #4312: same placement rationale -- `enable_parameter` has
    # to run before the comparer is built, after `combine_devices()`. The
    # deck's own ignored parameters go first and skip any class
    # `compare_parameters` names. Returns the disclosures appended below.
    compare_parameter_warnings = lvs.apply_deck_ignored_parameters(
        layout_deck,
        opts.compare_parameters,
        layout_netlist,
        reference_netlist,
        placeholder_excluded,
        excluded_parameters,
        deck_narrowed,
    ) + lvs.apply_compare_parameters(
        opts.compare_parameters,
        layout_netlist,
        reference_netlist,
        excluded_parameters,
        compare_scoped_narrowed,
        class_pairs,
    )
    # Issue #11832: `cap_cmomi` marker extents are never the PCell's `w`/`l`,
    # so that class's size is compared by the tiles each side would draw.
    apply_mom_size_compare(opts.compare_parameters, layout_netlist, reference_netlist)

    ignore_mos_bulk_warnings = lvs.apply_ignore_mos_bulk(
        opts.ignore_mos_bulk, layout_netlist, reference_netlist
    )

    # Issue #2461: read the two netlists' device-class state *after* every
    # hook above has had its say (`enable_parameter` flips `is_primary` in
    # place, so this has to run downstream of `apply_compare_parameters`
    # to describe the compare that is actually about to happen) and
    # *before* the comparer is built. Read-only -- it changes nothing
    # about the compare, it only records what the compare will cover.
    geometry_warnings, device_parameter_coverage = lvs._device_parameter_coverage(
        layout_netlist,
        reference_netlist,
        placeholder_excluded,
        deck_narrowed,
        compare_scoped_narrowed,
    )
    excluded_parameters.update(placeholder_excluded)

    # Issue #11197: `None` for `layout.netlist`, which has no drawn labels.
    label_positions = (
        None if layout_net_locations is None else layout_net_locations.label_positions
    )
    # Issue #12104: before any comparer pass reads the pins.
    pass_through = prepare_pass_through(
        layout_circuit,
        reference_circuit,
        enabled=reference.anchor_top_level_pins,
        top_pin_texts=top_pin_texts,
        wired_before_flatten=wired_before_flatten,
    )
    compare_started = time.monotonic()
    (
        comparer,
        logger,
        compare_budget,
        same_nets_hints,
        equivalent_pins_applied,
        constant_bindings,
        constant_warnings,
        anchored_pins,
        anchor_warnings,
        derived,
    ) = _setup_comparer(
        request.get("hints") or {},
        layout_circuit,
        reference_circuit,
        anchor_top_level_pins=reference.anchor_top_level_pins,
        derive_net_anchors=opts.derive_net_anchors,
        compare_timeout_s=opts.compare_timeout_s,
        device_class_pairs=class_pairs,
        label_positions=label_positions,
    )

    # 2-arg overload: `logger` is already bound to the comparer by `_setup_comparer`.
    compare_context = lvs._compare_context(layout_circuit, reference_circuit)
    compare_result, compare_timeout = compare_budget.guarded_compare(
        comparer, layout_netlist, reference_netlist, compare_context
    )

    if not compare_result and opts.parameter_tolerance is not None:
        # Issue #589: `options.parameter_tolerance` is opted in and the
        # engine said "mismatch". Snap every reference-side parameter whose
        # difference from its layout-side counterpart is within the
        # requested relative tolerance, then run a *second, real*
        # `compare()` -- the only thing that can legitimately move
        # `status`, since this module never re-derives the verdict from its
        # own event classification (see the module docstring). Skipped
        # entirely when the option is omitted, so the default path is
        # byte-identical to before. Issue #11339: the passes live in
        # `lvs_tolerance_passes`, which also recovers in-tolerance pairs the
        # comparer never made behind an unmatched device (proposed by
        # `lvs_tolerance_pairing`, kept only once a compare confirms them).
        outcome, tolerance_warnings = run_tolerance_passes(
            _ComparerSetup(
                comparer,
                logger,
                compare_budget,
                same_nets_hints,
                equivalent_pins_applied,
                constant_bindings,
                constant_warnings,
                anchored_pins,
                anchor_warnings,
                derived,
            ),
            first_result=compare_result,
            first_timeout=compare_timeout,
            tolerance=opts.parameter_tolerance,
            request_hints=request.get("hints") or {},
            layout_netlist=layout_netlist,
            reference_netlist=reference_netlist,
            layout_circuit=layout_circuit,
            reference_circuit=reference_circuit,
            compare_context=compare_context,
            anchor_top_level_pins=reference.anchor_top_level_pins,
            derive_net_anchors=opts.derive_net_anchors,
            compare_timeout_s=opts.compare_timeout_s,
            device_class_pairs=class_pairs,
            label_positions=label_positions,
            excluded_parameters=excluded_parameters,
            equivalent_classes=equivalent_classes,
        )
        (
            comparer,
            logger,
            compare_budget,
            same_nets_hints,
            equivalent_pins_applied,
            constant_bindings,
            constant_warnings,
            anchored_pins,
            anchor_warnings,
            derived,
        ) = outcome.setup
        compare_result, compare_timeout = outcome.result, outcome.timeout

    # Issues #4798, #10604: neutral-name retries for repeated-label pin
    # families, then for anonymous `$n` nets that share names across the sides
    # (see `_retry_with_neutral_family_names`). Hands the first-pass state
    # back unchanged unless the retry reaches a real `match`.
    (
        compare_result,
        logger,
        same_nets_hints,
        equivalent_pins_applied,
        constant_bindings,
        constant_warnings,
        anchored_pins,
        anchor_warnings,
        derived,
    ) = lvs._retry_with_neutral_family_names(
        request,
        layout_circuit,
        reference_circuit,
        layout_netlist,
        reference_netlist,
        first_pass=(
            compare_result,
            logger,
            same_nets_hints,
            equivalent_pins_applied,
            constant_bindings,
            constant_warnings,
            anchored_pins,
            anchor_warnings,
            derived,
        ),
        first_pass_timeout=compare_timeout,
        anchor_top_level_pins=reference.anchor_top_level_pins,
        derive_net_anchors=opts.derive_net_anchors,
        compare_timeout_s=opts.compare_timeout_s,
        compare_started=compare_started,
        compare_context=compare_context,
        device_class_pairs=class_pairs,
        label_positions=label_positions,
    )
    # Issue #9451: a device class rebuilt before combining leaves its emptied
    # original in the netlist; it is not a class the layout extracted.
    drop_renewed_device_class_mismatches(logger)

    mismatches = lvs._build_mismatches(
        logger,
        layout_netlist,
        reference_netlist,
        same_nets_hints=same_nets_hints,
        anchored_pins=[
            (anchor.layout_net, anchor.reference_net, anchor.pin)
            for anchor in anchored_pins
        ],
        constant_bindings=constant_bindings,
        derived_pairs=None if derived is None else derived.pairs,
        excluded_parameters=excluded_parameters,
        combine_lineage=combine_lineage,
        equivalent_classes=equivalent_classes,
        layout_net_locations=layout_net_locations,
        flattened=bool(opts.flatten_layout) or bool(opts.flatten_reference),
    )
    # Issue #4165: after a timeout nothing the (empty) logger produced
    # describes the design; report only the timeout.
    mismatches = lvs._timeout_mismatches(mismatches, compare_timeout, compare_context)
    if not compare_result and not mismatches:
        # Safety net for the correctness invariant this module's docstring
        # states: `compare()` is always authoritative. If the engine says
        # "mismatch" but this module's own event classification produced
        # nothing (a gap in event coverage, not a clean run), never let the
        # response silently look like a match -- report a generic, honest
        # finding instead of dropping the verdict.
        #
        # Built through `_mismatch()` like every other classification site
        # (issue #1132 review): a hand-rolled dict literal here silently
        # drifts out of the entry shape whenever a field is added -- it
        # went missing `circuit`/`instance`/`subcircuit` entirely (absent
        # keys, not `null`), breaking the "every entry carries the key,
        # never omitted" invariant `_mismatch`'s docstring and
        # docs/cli/lvs.md's field table both state.
        mismatches = [
            lvs._mismatch(
                lvs.CATEGORY_TOPOLOGY,
                "error",
                "netlists do not match (no further detail available "
                "from the comparer's event log)",
                "both",
            )
        ]
    status = "match" if compare_result else "mismatch"
    status = lvs.STATUS_INCONCLUSIVE if compare_timeout else status
    engine_version = lvs._engine_version()
    # Issue #2373: the `klayout` engine launches no subprocess, so the
    # field is present-and-null here rather than omitted -- the same
    # always-present-but-nullable convention the rest of `environment`
    # follows.
    netgen_binary = None
    net_correspondence = lvs._build_net_correspondence(
        logger, reference.supply_universe, layout_net_locations
    )
    counts = {
        "nets": {
            "layout": sum(1 for _ in layout_circuit.each_net()),
            "reference": sum(1 for _ in reference_circuit.each_net()),
            "matched": logger.matched_nets,
        },
        "devices": {
            "layout": sum(1 for _ in layout_circuit.each_device()),
            "reference": sum(1 for _ in reference_circuit.each_device()),
            "matched": len(logger.device_matches),
        },
        "pins": {
            "layout": layout_circuit.pin_count(),
            "reference": reference_circuit.pin_count(),
            "matched": logger.matched_pins,
        },
    }
    grouping_findings = pass_through_findings(pass_through, mismatches, status=status)
    passive_pairing = curated_pairing(
        (layout_deck_name, reference_deck_name),
        logger,
        counts["devices"],
        status,
        (layout_netlist, reference_netlist),
    )

    return _CompareResult(
        status=status,
        mismatches=mismatches,
        engine_version=engine_version,
        netgen_binary=netgen_binary,
        net_correspondence=net_correspondence,
        counts=counts,
        placeholder_warnings=placeholder_warnings,
        bulk_warnings=bulk_warnings,
        short_nets_warnings=short_nets_warnings,
        tolerance_warnings=[*tolerance_warnings, *mom_size_disclosures(logger)],
        compare_parameter_warnings=compare_parameter_warnings,
        class_pair_warnings=device_class_pair_disclosures(
            class_pairs, layout_netlist, reference_netlist
        ),
        ignore_mos_bulk_warnings=ignore_mos_bulk_warnings,
        geometry_warnings=geometry_warnings,
        anchor_warnings=[*anchor_warnings, *derived_anchor_warnings(derived)],
        constant_warnings=constant_warnings,
        device_parameter_coverage=device_parameter_coverage,
        equivalent_pins_applied=equivalent_pins_applied,
        same_nets_hints=same_nets_hints,
        anchored_pins=anchored_pins,
        constant_bindings=constant_bindings,
        passive_pairing=passive_pairing,
        derived_anchors=derived,
        device_correspondence=build_device_correspondence(logger),
        grouping_findings=grouping_findings,
    )
