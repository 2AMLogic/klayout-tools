"""The ``options.parameter_tolerance`` passes of the ``klayout`` engine
(issue #589): snap, re-compare, and -- since issue #11339 -- confirm, restore
and disclose the pairs proposed from an unmatched cascade.

The caller enters with the first compare's "mismatch". Each pass snaps what
the previous compare showed to be within the tolerance and runs a *second,
real* ``compare()`` -- the only thing that can move ``status``, since the
verdict is never re-derived from the event classification. An ordinary snap
was proposed on a pair the previous compare had already paired, so it is
disclosed as it always was. A cascade pair
(:mod:`klayout_tools.lvs_tolerance_pairing`) was only *proposed*, so it is
disclosed only once the compare confirms it.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from typing import TYPE_CHECKING, Any, NamedTuple

from .lvs_base import _MAX_TOLERANCE_PASSES
from .lvs_comparer_setup import _ComparerSetup, _setup_comparer
from .lvs_mismatch_tolerance import _ToleratedParam
from .lvs_timeout import CompareBudget, CompareTimeout
from .lvs_tolerance_pairing import _cascade_pairs, _CascadePair, _pair_key

if TYPE_CHECKING:
    from .lvs_mismatch import ExcludedParameters


class _ToleranceOutcome(NamedTuple):
    """The pass whose verdict and event log the report is built from."""

    setup: _ComparerSetup
    result: bool
    timeout: CompareTimeout | None


def _settle_cascade_pairs(
    trial: Sequence[_CascadePair], logger: Any
) -> tuple[list[_ToleratedParam], list[_ToleratedParam]]:
    """Split a trial's snap records into those whose device pair the
    re-run compare matched, and the rest."""
    matched = {
        key
        for a, b in (getattr(logger, "device_matches", None) or ())
        if (key := _pair_key(a, b)) is not None
    }
    kept: list[_ToleratedParam] = []
    reverted: list[_ToleratedParam] = []
    for pair in trial:
        key = _pair_key(pair.layout_device, pair.reference_device)
        (kept if key is not None and key in matched else reverted).extend(pair.records)
    return kept, reverted


def _apply_and_compare(
    snaps: list[_ToleratedParam],
    *,
    trial: list[_CascadePair],
    before: _ToleranceOutcome,
    budget: CompareBudget | None,
    compare: Callable[[CompareBudget | None], _ToleranceOutcome],
    reference_netlist: Any,
    tolerance: float,
) -> tuple[_ToleranceOutcome, list[dict[str, Any]]]:
    """Snap, run the next ``compare()``, and return its outcome with the
    disclosures it confirmed.

    An ordinary snap was proposed on a pair the previous compare had already
    paired, so it is disclosed as before (issue #589). A trial pair is
    disclosed only when this compare matched it *and* matched strictly more
    devices than the pass before it: a snap that only moves the failure to
    another device -- a rewired passive the comparer pairs once its values
    agree, at the expense of the device it was rewired off -- gained nothing,
    so every trial record is restored, the netlists are what the previous pass
    saw, that pass's outcome stands and nothing is disclosed. Otherwise the
    records of the pairs it did not match are restored, followed by one more
    compare when there were any, so the outcome reflects the restored values.

    The snap helpers are called through the :mod:`klayout_tools.lvs` facade,
    as the passes always have: it is the seam the retry tests stub.
    """
    from . import lvs

    lvs._apply_tolerance_snaps(reference_netlist, snaps)
    outcome = compare(budget)
    if not trial:
        return outcome, [lvs._tolerance_disclosure(snap, tolerance) for snap in snaps]
    kept, reverted = _settle_cascade_pairs(trial, outcome.setup.logger)
    if not kept or _matched_devices(outcome) <= _matched_devices(before):
        lvs._apply_tolerance_snaps(reference_netlist, snaps, to_layout=False)
        return before, []
    lvs._apply_tolerance_snaps(reference_netlist, reverted, to_layout=False)
    if reverted:
        outcome = compare(None)
    return outcome, [lvs._tolerance_disclosure(snap, tolerance) for snap in kept]


def _matched_devices(outcome: _ToleranceOutcome) -> int:
    return len(getattr(outcome.setup.logger, "device_matches", None) or ())


def run_tolerance_passes(
    first: _ComparerSetup,
    *,
    first_result: bool,
    first_timeout: CompareTimeout | None,
    tolerance: float,
    request_hints: dict[str, Any],
    layout_netlist: Any,
    reference_netlist: Any,
    layout_circuit: Any,
    reference_circuit: Any,
    compare_context: Mapping[str, Any],
    anchor_top_level_pins: bool,
    derive_net_anchors: bool,
    compare_timeout_s: float | None,
    device_class_pairs: Sequence[tuple[Any, Any]],
    label_positions: Mapping[int, list[dict[str, Any]]] | None,
    excluded_parameters: ExcludedParameters | None = None,
    equivalent_classes: AbstractSet[tuple[str, str]] | None = None,
) -> tuple[_ToleranceOutcome, list[dict[str, Any]]]:
    """Snap-and-recompare until ``compare()`` agrees or nothing is left to
    snap; the pass that supplied the verdict and every disclosure.

    The caller enters with the first compare's "mismatch". Each pass snaps
    what the previous compare showed to be within ``tolerance`` and runs a
    *second, real* ``compare()`` -- the only thing that can move ``status``,
    since the verdict is never re-derived from the event classification. The
    cascade recovery of issue #11339 runs once, on the first pass that has
    nothing else to snap. The default path never gets here: without the
    option the caller runs the single compare it always did.
    """
    from . import lvs

    def compare(budget: CompareBudget | None) -> _ToleranceOutcome:
        setup = _setup_comparer(
            request_hints,
            layout_circuit,
            reference_circuit,
            anchor_top_level_pins=anchor_top_level_pins,
            derive_net_anchors=derive_net_anchors,
            compare_timeout_s=compare_timeout_s,
            device_class_pairs=device_class_pairs,
            label_positions=label_positions,
            budget=budget,
        )
        result, timeout = setup.budget.guarded_compare(
            setup.comparer, layout_netlist, reference_netlist, compare_context
        )
        return _ToleranceOutcome(setup, result, timeout)

    outcome = _ToleranceOutcome(first, first_result, first_timeout)
    warnings: list[dict[str, Any]] = []
    cascade_tried = False
    for _pass in range(_MAX_TOLERANCE_PASSES):
        snaps = lvs._collect_tolerance_snaps(
            outcome.setup.logger, tolerance, excluded_parameters, equivalent_classes
        )
        trial: list[_CascadePair] = []
        budget = None
        if not snaps and not cascade_tried:
            cascade_tried = True
            try:
                trial, budget = _cascade_pairs(
                    outcome.setup.logger,
                    tolerance,
                    excluded_parameters=excluded_parameters,
                    equivalent_classes=equivalent_classes,
                    hints=request_hints,
                    compare_timeout_s=compare_timeout_s,
                )
            except CompareTimeout as spent:
                # The re-pass's refinement outlived its budget: the same
                # outcome a `derive_net_anchors` refinement reports, with no
                # compare launched for the pass.
                return _ToleranceOutcome(outcome.setup, False, spent), warnings
            snaps = [record for pair in trial for record in pair.records]
        if not snaps:
            break
        outcome, disclosed = _apply_and_compare(
            snaps,
            trial=trial,
            before=outcome,
            budget=budget,
            compare=compare,
            reference_netlist=reference_netlist,
            tolerance=tolerance,
        )
        warnings.extend(disclosed)
        if outcome.result or outcome.timeout:
            break
    return outcome, warnings
