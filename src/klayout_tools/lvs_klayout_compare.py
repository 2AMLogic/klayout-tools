"""KLayout netlist comparison and the results passed to LVS report assembly."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, NamedTuple

from .lvs_timeout import CompareBudget, CompareTimeout

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks.extraction import ExtractionDeck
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


class _ComparerSetup(NamedTuple):
    """One pass's fresh ``NetlistComparer`` and the disclosures its setup
    produced (issue #8811): what a pass hands its ``compare()`` and the
    report assembly afterwards. ``budget`` (issue #9163) is what is left of
    the pass's ``options.compare_timeout_s`` once the setup is paid from it."""

    comparer: Any
    logger: Any
    budget: CompareBudget
    same_nets_hints: list[tuple[str, str]]
    equivalent_pins_applied: dict[str, list[list[str]]]
    constant_bindings: list[_ConstantNetBinding]
    constant_warnings: list[dict[str, Any]]
    anchored_pins: list[_TopLevelPinAnchor]
    anchor_warnings: list[dict[str, Any]]
    derived: _DerivedAnchors | None = None


def _setup_comparer(
    hints: dict[str, Any],
    layout_circuit: kdb.Circuit,
    reference_circuit: kdb.Circuit,
    *,
    anchor_top_level_pins: bool,
    derive_net_anchors: bool = False,
    compare_timeout_s: float | None = None,
) -> _ComparerSetup:
    """Build one pass's fresh ``NetlistComparer`` and apply the request's
    explicit pairings to it in the one order every pass of the ``klayout``
    engine's compare shares (issue #8811): the top circuits, then the
    ``hints.same_nets``/``equivalent_pins`` declarations, then the
    ``hints.constant_nets`` bindings, then the top-level pin anchors, then
    the connectivity-derived anchors (issue #9146).

    That order is a precedence rule, not a list of independent steps: a
    hand-written ``hints.same_nets`` pair is the authority on the nets it
    names, so it goes first and each automatic step after it is told what was
    already declared (``declared=``) and leaves those nets alone.

    Every pass calls this -- the first compare, the
    ``options.parameter_tolerance`` re-pass and the repeated-label retry
    alike -- because hints, bindings and anchors are *comparer* state, not
    netlist state. A fresh comparer that skipped this setup would silently
    drop the caller's hints, compare on topology alone, and could reach a
    ``match`` the anchored first pass had already refused (#2692, #3014).

    ``compare_timeout_s`` (issue #9163) starts the pass's budget right
    before the derivation; a derivation that outlives it leaves that budget
    spent on the returned setup instead of raising (see ``CompareBudget``).
    """
    import klayout.db as kdb

    from . import lvs
    from .lvs_derived_anchors import apply_derived_net_anchors

    logger = lvs._make_compare_logger(layout_circuit, reference_circuit)
    comparer = kdb.NetlistComparer(logger)
    # `select_circuit` + `_prune_extra_top_circuits` above already guarantee
    # `layout_circuit`/`reference_circuit` are each netlist's *sole*
    # remaining top circuit, so these two are unambiguously the pair the
    # request declared -- pin that pairing explicitly instead of leaving it
    # to `NetlistComparer`'s default name-based matching, which silently
    # degrades to a generic "could not be matched to a counterpart" finding
    # on both sides whenever `layout.top`/`reference.top` name different
    # circuits (issue #231). Safe unconditionally: there is no other
    # circuit either one could be confused with post-pruning.
    comparer.same_circuits(layout_circuit, reference_circuit)
    same_nets_hints, equivalent_pins_applied = lvs._apply_hints(
        comparer, hints, layout_circuit, reference_circuit
    )
    # Issue #2692: applied *after* `_apply_hints` so a hand-written
    # `hints.same_nets` pair stays the authority on the nets it names (see
    # `_apply_top_level_pin_anchors`'s `declared` argument), and before
    # `compare()` for the same reason `same_nets` itself must be: the
    # assertions are comparer state read during the compare, not netlist
    # state.
    # Issue #3014: applied after `_apply_hints` (a hand-written
    # `hints.same_nets` pair stays the authority on the nets it names) and
    # before the pin anchors, which then leave a bound net alone.
    constant_bindings, constant_warnings = lvs._apply_constant_nets(
        comparer,
        hints,
        layout_circuit,
        reference_circuit,
        declared=same_nets_hints,
    )
    anchored_pins, anchor_warnings = lvs._apply_top_level_pin_anchors(
        comparer,
        layout_circuit,
        reference_circuit,
        enabled=anchor_top_level_pins,
        declared=[
            *same_nets_hints,
            *lvs._constant_binding_pairs(constant_bindings),
        ],
    )
    budget = CompareBudget(compare_timeout_s)
    derived = None
    if derive_net_anchors:
        try:
            derived = apply_derived_net_anchors(
                comparer,
                layout_circuit,
                reference_circuit,
                hints=hints,
                occupied=[
                    *same_nets_hints,
                    *lvs._constant_binding_pairs(constant_bindings),
                    *[(pin.layout_net, pin.reference_net) for pin in anchored_pins],
                ],
                check=budget.check,
            )
            budget.check()
        except CompareTimeout:  # the checkpoint recorded the expiry on `budget`
            pass
    return _ComparerSetup(
        comparer,
        logger,
        budget,
        same_nets_hints,
        equivalent_pins_applied,
        constant_bindings,
        constant_warnings,
        anchored_pins,
        anchor_warnings,
        derived,
    )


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
) -> _CompareResult:
    """Apply the request hooks, compare the circuits and classify mismatches."""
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
    placeholder_warnings = lvs._apply_reference_placeholder_values(
        reference.reference_placeholder_classes,
        layout_netlist,
        reference_netlist,
        placeholder_excluded,
    )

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
    )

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
    )

    # `logger` is already bound to the comparer by `_setup_comparer` above,
    # so the 2-arg overload is used here (not the 3-arg one, which would
    # pass a second, redundant logger reference).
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
        # byte-identical to before.
        for _pass in range(lvs._MAX_TOLERANCE_PASSES):
            snaps = lvs._collect_tolerance_snaps(
                logger, opts.parameter_tolerance, excluded_parameters
            )
            if not snaps:
                break
            lvs._apply_tolerance_snaps(reference_netlist, snaps)
            tolerance_warnings.extend(
                lvs._tolerance_disclosure(snap, opts.parameter_tolerance)
                for snap in snaps
            )
            # The fresh comparer goes through the same setup as the first pass
            # (hints, bindings and anchors are comparer state, not netlist
            # state); re-validation cannot raise here -- the first pass already
            # accepted every hint against these same circuits.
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
            )
            compare_result, compare_timeout = compare_budget.guarded_compare(
                comparer, layout_netlist, reference_netlist, compare_context
            )
            if compare_result or compare_timeout:
                break

    # Issue #4798: one neutral-name retry for repeated-label pin families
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
        compare_context=compare_context,
    )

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
        logger, reference.supply_universe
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
            "matched": logger.matched_devices,
        },
        "pins": {
            "layout": layout_circuit.pin_count(),
            "reference": reference_circuit.pin_count(),
            "matched": logger.matched_pins,
        },
    }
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
        tolerance_warnings=tolerance_warnings,
        compare_parameter_warnings=compare_parameter_warnings,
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
    )
