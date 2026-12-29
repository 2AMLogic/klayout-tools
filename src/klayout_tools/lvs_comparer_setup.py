"""Per-pass ``NetlistComparer`` construction for the ``klayout`` engine
(issue #8811).

Split out of :mod:`klayout_tools.lvs_klayout_compare` so that file stays
under its size ceiling when issue #9361 added ``options.device_class_pairs``
to the setup. Both callers (``lvs_klayout_compare`` and the repeated-label
retry in ``lvs_pin_anchors``) import ``_setup_comparer`` from here.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any, NamedTuple

from .lvs_timeout import CompareBudget, CompareTimeout

if TYPE_CHECKING:
    import klayout.db as kdb

    from .lvs import _ConstantNetBinding
    from .lvs_derived_anchors import _DerivedAnchors
    from .lvs_pin_anchors import _TopLevelPinAnchor


class _ComparerSetup(NamedTuple):
    """One pass's fresh ``NetlistComparer`` and the disclosures its setup
    produced (issue #8811): what a pass hands its ``compare()`` and the
    report assembly afterwards. ``budget`` (issue #9163) is what is left of
    the pass's ``options.compare_timeout_s`` after anchor derivation."""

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


def _net_key(net: Any) -> tuple[Any, ...]:
    """Tells ``net`` from the other nets of its circuit. A name can be shared
    (issue #12048) and each lookup returns a new proxy, which ``==`` tells
    apart; a terminal or pin connection is on one net only."""
    terminals = ((r.device().id(), r.terminal_id()) for r in net.each_terminal())
    pins = ((r.subcircuit().id(), r.pin_id()) for r in net.each_subcircuit_pin())
    own_pins = (r.pin().id() for r in net.each_pin())
    first = (next(refs, None) for refs in (terminals, pins, own_pins))
    return (net.cluster_id, net.expanded_name(), *first)


class _PairingRecorder:
    """Stands in for the pass's comparer while the request's declarations,
    bindings and pin anchors are asserted on it, keeping the two nets of each.
    The derived anchors must leave those nets alone, and the names reported
    for them cannot say which they are: a ``hints.same_nets`` position
    selector picks one of several nets that share a name (issue #12048)."""

    def __init__(self, comparer: Any) -> None:
        self._comparer = comparer
        self.paired: list[tuple[Any, Any]] = []

    def same_nets(self, circuit_a, circuit_b, net_a, net_b, must_match) -> None:
        self._comparer.same_nets(circuit_a, circuit_b, net_a, net_b, must_match)
        self.paired.append((net_a, net_b))

    def __getattr__(self, name: str) -> Any:
        return getattr(self._comparer, name)


def _setup_comparer(
    hints: dict[str, Any],
    layout_circuit: kdb.Circuit,
    reference_circuit: kdb.Circuit,
    *,
    anchor_top_level_pins: bool,
    derive_net_anchors: bool = False,
    compare_timeout_s: float | None = None,
    device_class_pairs: Sequence[tuple[Any, Any]] = (),
    budget: CompareBudget | None = None,
    label_positions: Mapping[int, list[dict[str, Any]]] | None = None,
) -> _ComparerSetup:
    """Build one pass's fresh ``NetlistComparer`` and apply the request's
    explicit pairings to it in the one order every pass of the ``klayout``
    engine's compare shares (issue #8811): the top circuits, then the
    ``options.device_class_pairs`` declarations (issue #9361), then the
    ``hints.same_nets``/``equivalent_pins`` declarations, then the
    ``hints.constant_nets`` bindings, then the top-level pin anchors, then the
    connectivity-derived anchors (issue #9146).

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
    ``device_class_pairs`` is comparer state the same way
    (:func:`~klayout_tools.lvs_device_class_pairs.apply_device_class_pairs`).

    ``label_positions`` (issue #11197) is inline extraction's drawn labels,
    which ``hints.same_nets`` position selectors resolve against; every pass
    needs it, since each one resolves the hints again.

    ``compare_timeout_s`` (issue #9163) starts the pass's budget right
    before the derivation; a derivation that outlives it leaves that budget
    spent on the returned setup instead of raising (see ``CompareBudget``).
    ``budget`` (issue #11339) is a budget the caller already started for
    this pass -- one a refinement that precedes the setup has been charging
    -- so the compare runs on what is left of it; omitted, the budget starts
    here.
    """
    import klayout.db as kdb

    from . import lvs
    from .lvs_derived_anchors import apply_derived_net_anchors
    from .lvs_device_class_pairs import apply_device_class_pairs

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
    # Issue #9361: the caller's device-class equivalences, declared before
    # the net pairings below so every one of them seeds this pass's compare.
    apply_device_class_pairs(comparer, device_class_pairs)
    recorder: Any = _PairingRecorder(comparer)
    same_nets_hints, equivalent_pins_applied = lvs._apply_hints(
        recorder, hints, layout_circuit, reference_circuit, label_positions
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
        recorder,
        hints,
        layout_circuit,
        reference_circuit,
        declared=same_nets_hints,
    )
    anchored_pins, anchor_warnings = lvs._apply_top_level_pin_anchors(
        recorder,
        layout_circuit,
        reference_circuit,
        enabled=anchor_top_level_pins,
        declared=[
            *same_nets_hints,
            *lvs._constant_binding_pairs(constant_bindings),
        ],
    )
    if budget is None:
        budget = CompareBudget(compare_timeout_s)
    derived = None
    if derive_net_anchors:
        try:
            derived = apply_derived_net_anchors(
                comparer,
                layout_circuit,
                reference_circuit,
                hints=hints,
                occupied=recorder.paired,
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
