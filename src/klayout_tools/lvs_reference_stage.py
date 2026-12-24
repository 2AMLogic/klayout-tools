"""Reference-read stage of ``run_lvs`` (issue #5158, stage 2 of the split).

Split out of :mod:`klayout_tools.lvs` to keep that file under its per-file
size ceiling. Every helper it needs is still looked up on the ``lvs`` module
at call time (``_lvs.<name>``), so existing monkeypatching of those helpers
keeps working and no import cycle is created at module load.
"""

from __future__ import annotations

from typing import Any, NamedTuple

from . import lvs as _lvs
from ._instance_parameters import recording
from .lvs_coverage import _implausible_dimensions
from .lvs_flatten import resolved_keep, root_selected_circuit
from .lvs_gate_level_preparation import _GateLevelPreparation, _prepare_reference_stage
from .lvs_known_limits import count_unsupported_asap7_instances
from .lvs_pin_interface import _CellPins, _declared_cell_pins
from .lvs_progress import REFERENCE_PREPARATION, staged
from .lvs_reference_parameters import reference_parameter_report
from .lvs_source_cards import SourceCard, apply_source_cards
from .lvs_substrate import layout_substrate_bulk
from .netlist_normalize import sim_model_classes


class _ReferenceStage(NamedTuple):
    """Values `run_lvs` reads after the reference-read stage (issue #5158)."""

    reference_netlist_path: str
    reference_form: str
    anchor_top_level_pins: bool
    power_connectivity: dict[str, Any]
    reference_device_bulk: dict[str, Any] | None
    reference_pdk_info: dict[str, Any] | None
    reference_pin_order_sources: list[dict[str, Any]]
    reference_placeholder_classes: dict[str, str]
    reference_gate_level_case_folds: list[dict[str, str]]
    supply_universe: _lvs._SupplyPinUniverse | None
    forced_mismatch_findings: list[dict[str, Any]]
    precompare_findings: list[dict[str, Any]]
    reference_pin_order_files: list[str]
    reference_netlist: Any
    reference_known_limit_counts: dict[str, int]
    declared_cell_pins: dict[str, _CellPins]
    reference_source_card_findings: list[dict[str, Any]]
    reference_parameter_coverage: list[dict[str, Any]] | None


def _flatten_reference(
    netlist: Any,
    top: str | None,
    flatten: bool | list[str],
    layout_netlist: Any,
    gate_level: bool,
) -> dict[str, Any] | None:
    """Make a selected interior circuit the root before inlining its descendants.

    Issue #9935: a boolean ``flatten`` spares the pin-only stubs that pair
    with the layout's abstracted black boxes (``resolved_keep``)."""
    root_selected_circuit(netlist, top)
    return _lvs._flatten_netlist_safely(
        netlist,
        "reference",
        keep=resolved_keep(flatten, netlist, layout_netlist, gate_level),
        top=top,
    )


@staged(REFERENCE_PREPARATION)
def _read_reference_stage(
    reference_spec: dict[str, Any],
    layout_spec: dict[str, Any],
    request_dir: str,
    opts: Any,
    layout_netlist: Any,
    layout_circuit_names: Any,
    flatten_warnings: list[dict[str, Any]],
    gate_level_port_alias_warnings: list[dict[str, Any]],
    power_only_pruning_warnings: list[dict[str, Any]],
    combine_per_circuit_warnings: list[dict[str, Any]],
    preparation: _GateLevelPreparation | None = None,
    layout_abstracted_cells: list[dict[str, Any]] | None = None,
) -> _ReferenceStage:
    """Read the reference netlist and apply its pre-compare conversions

    (issue #5158, stage 2 of the `run_lvs` split): path/form validation,
    pin-order resolution, the read, gate-level alias/prune, per-circuit
    combine and optional flatten. The warning lists are appended to in place.

    ``preparation`` (issue #7822) is what :func:`_prepare_reference_stage`
    returned before extraction started -- the gate-level reference already
    converted, with its pin-order resolution, port aliases and case folds.
    Given, this stage reuses all of it (never re-resolving or re-converting)
    so the two calls together do exactly the work one unprepared call did.
    """
    reference_netlist_path = _lvs._require_path(
        reference_spec, "netlist", "reference", request_dir
    )
    reference_form = reference_spec.get("form", "plain-element")
    if reference_form not in _lvs._REFERENCE_FORMS:
        raise _lvs.LvsError(
            f"request.reference.form must be one of "
            f"{', '.join(repr(f) for f in _lvs._REFERENCE_FORMS)}; got "
            f"{reference_form!r}"
        )
    # Issue #2692: resolved here, the first point both the caller's own
    # `options.anchor_top_level_pins` and the `reference.form` its default
    # depends on are known -- see `_anchor_top_level_pins_enabled` for why the
    # default is form-dependent (on for `gate-level-verilog`, off elsewhere).
    anchor_top_level_pins = _lvs._anchor_top_level_pins_enabled(
        opts.anchor_top_level_pins_requested, reference_form
    )
    # Issue #1952: the `power_connectivity` report block, replaced below for
    # a `gate-level-verilog` reference. Every other form's reference is
    # arbitrary SPICE that carries its own power nets and pins, so the
    # comparer already checks them as ordinary connectivity -- there is no
    # signal-only gap for this check to fill, and nothing licenses calling
    # any pin name a power pin (the same restriction that scopes
    # `_prune_power_only_circuits`). Emitted as an explicit
    # `"unchecked"` carrying a reason rather than omitted, so the question
    # "did this run verify power connectivity?" is answerable from any
    # `klt lvs` report on its own.
    power_connectivity: dict[str, Any] = _lvs._power_connectivity_unchecked(
        f"reference.form is {reference_form!r}, whose reference netlist "
        "carries its own power/ground pins and nets -- they take part in "
        "the ordinary compare, so this check (which exists to cover the "
        "signal-only 'gate-level-verilog' form) does not apply"
    )
    reference_device_map = reference_spec.get("device_map")
    if reference_device_map is not None and not isinstance(reference_device_map, dict):
        raise _lvs.LvsError("request.reference.device_map must be a JSON object")
    reference_device_bulk = reference_spec.get("device_bulk")
    if reference_device_bulk is not None and not isinstance(
        reference_device_bulk, dict
    ):
        raise _lvs.LvsError(
            "request.reference.device_bulk must be a JSON object mapping a "
            "device-class/model name to the reference net its implicit bulk "
            "terminal carries"
        )
    binding = preparation or _prepare_reference_stage(reference_spec, request_dir, opts)
    reference_pin_orders = reference_pdk_info = converted_text = None
    reference_pin_order_files: list[str] = []
    reference_pin_order_sources: list[dict[str, Any]] = []
    reference_placeholder_classes: dict[str, str] = {}
    reference_gate_level_port_aliases: dict[str, dict[str, str]] = {}
    reference_gate_level_case_folds: list[dict[str, str]] = []
    if binding is not None:
        reference_pin_orders = binding.pin_orders
        reference_pdk_info = binding.pdk_info
        converted_text = binding.converted_text
        reference_pin_order_files = binding.pin_order_files
        reference_pin_order_sources = binding.sources
        reference_gate_level_port_aliases = binding.port_aliases
        reference_gate_level_case_folds = binding.case_folds
    # Issue #2136: the library-derived power-pin universe plus the layout
    # nets those pins land on, used below to mark a `net_correspondence[]`
    # entry that pairs a layout supply net with a reference net that is not
    # itself a supply pin. Derived only in the `gate-level-verilog` branch
    # (the one reference form whose netlist carries no power/ground pins at
    # all), and left `None` everywhere else -- which keeps every other
    # form's `net_correspondence[]` byte-identical to before.
    supply_universe: _lvs._SupplyPinUniverse | None = None
    # Issue #9183: every card `reference.source_cards` removed from the
    # reference text, filled by the read below.
    reference_source_card_records: list[SourceCard] = []
    # Issue #10538: record which instance parameters the conversion of a
    # `subckt-call` reference reads from each card it converts.
    with recording() as converted_cards:
        reference_netlist = _lvs.read_reference_netlist(
            reference_netlist_path,
            form=reference_form,
            deck=reference_spec.get("deck"),
            device_map=reference_device_map,
            library=reference_spec.get("library"),
            pdk_variant=reference_spec.get("pdk"),
            pdk_root=reference_spec.get("pdk_root"),
            pin_orders=reference_pin_orders,
            placeholder_value_classes=reference_placeholder_classes,
            resistor_value_classes=_lvs._resistor_value_classes(
                opts.compare_parameters
            ),
            deck_options=(
                opts.deck_options
                if layout_spec.get("deck") == reference_spec.get("deck")
                else None
            ),
            gate_level_port_aliases=reference_gate_level_port_aliases,
            gate_level_port_case_folds=reference_gate_level_case_folds,
            gate_level_converted=converted_text,
            finfet=opts.finfet_layout,
            finfet_top=reference_spec.get("top"),
            mos_flavour_classes=opts.compare_mos_flavour,
            source_cards=opts.source_cards,
            source_card_records=reference_source_card_records,
        )
    # Issue #9183: a removed card's `"short"` treatment joins its two nets in
    # the circuit that owns it -- right after the read, before anything below
    # reads the reference topology (the dimension scan, the X-card guard,
    # combine, flatten, the power-only prune, the comparer). An `"open"`
    # changes nothing. One warning per removed card, never a `status` change.
    reference_source_card_findings = apply_source_cards(
        reference_source_card_records, reference_netlist
    )
    dimensions = _implausible_dimensions(
        reference_netlist,
        _lvs._reachable_circuits(
            reference_netlist, reference_spec.get("top"), "reference"
        ),
        "reference",
    )
    # Issue #5676: the mirror image of the X-card form guard inside
    # `read_reference_netlist` -- a plain-element reference whose `M` cards
    # name the PDK's own simulation models cannot pair with a curated-deck
    # extraction's class names, so refuse it here rather than let the compare
    # spend a full unmatched-device/net cascade on it.
    _reject_unpairable_sim_model_classes(
        reference_netlist,
        layout_netlist,
        deck=reference_spec.get("deck"),
        form=reference_form,
    )
    # Issue #2952: scanned now, before any flatten/prune below erases the
    # hierarchy that names each offending instance. Appended to
    # `mismatches[]` and applied to `status` at the end of the compare.
    unresolved_subckt_call_findings = _lvs._unresolved_reference_subckt_calls(
        reference_netlist,
        layout_circuit_names,
        form=reference_form,
        top=reference_spec.get("top"),
        reference_path=reference_netlist_path,
    )
    parameters = reference_parameter_report(
        converted_cards, reference_form, opts.strict_reference_parameters
    )

    if reference_form == "gate-level-verilog" and opts.finfet_layout:
        # Issue #4462: the expanded reference carries the cells' own rails, so
        # only the port-alias join applies (no stub power report / prune).
        gate_level_port_alias_warnings.extend(
            _lvs._apply_gate_level_port_aliases(
                reference_gate_level_port_aliases, reference_netlist
            )
        )
        power_connectivity = _lvs._power_connectivity_unchecked(
            "reference.form is 'gate-level-verilog' on a FinFET layout.deck: "
            "each library cell was expanded to its transistor-level CDL body "
            "with its own power/ground pins, so supply connectivity takes part "
            "in the ordinary compare (a 'match' evidences it) and the "
            "stub-form power-pin check does not apply"
        )

    if reference_form == "gate-level-verilog" and not opts.finfet_layout:
        # Issue #2021: joins every `assign`-aliased reference port's net onto
        # its canonical target's net -- run first, before anything else below
        # reads `reference_netlist`'s topology (the power connectivity report,
        # the power-only prune, and the comparer itself all need the
        # corrected shape).
        gate_level_port_alias_warnings.extend(
            _lvs._apply_gate_level_port_aliases(
                reference_gate_level_port_aliases, reference_netlist
            )
        )
        # Issue #2136: derived here, before the power-only prune below, for
        # the same reason `_power_pin_connections` must run before it -- the
        # prune removes exactly the filler/tap instances whose power pins are
        # part of the evidence that the layout's rails are supply nets. Not
        # gated on `options.power_connectivity`: this is a disclosure about
        # what the *compare* did or did not verify, which a caller who turned
        # the separate power-connectivity check off needs at least as much.
        supply_universe = _lvs._supply_pin_universe(
            layout_netlist, reference_netlist, reference_pin_orders
        )
        # Issue #1952: the power/ground half of the compare, run *before*
        # the power-only prune below -- see `_power_pin_connections`'s
        # docstring for why that order is load-bearing (the prune removes
        # exactly the filler/tap instances whose power connectivity is the
        # only thing about them any check could verify).
        power_connectivity = _lvs._stub_gate_level_power_connectivity(
            opts.power_connectivity_enabled,
            layout_netlist,
            reference_netlist,
            reference_pin_orders,
            expected_nets=opts.power_connectivity_expected_nets,
            domains=opts.power_connectivity_domains,
            layout_abstraction=opts.layout_abstraction,
            layout_netlist_path=(
                _lvs.resolve_relative(layout_spec["netlist"], request_dir)
                if "netlist" in layout_spec
                else None
            ),
            layout_abstracted_cells=layout_abstracted_cells,
            # Issue #8325: called only when `expected_nets` names a
            # substrate-layer LEF pin -- a flat extraction of the same GDS.
            substrate_bulk=lambda: layout_substrate_bulk(
                layout_spec, request_dir, opts
            ),
        )
        # Issue #1622 (layout side) / #2244 (reference side, symmetric): a
        # `klt place-and-route` `verilog_path` reference never instantiates a
        # power-only cell (filler/tap) at all -- but a DEF-derived reference
        # Verilog (any other `write_verilog` consumer) can, with an empty
        # connection list per instance. See
        # `_prune_power_only_circuits`'s docstring for why both sides must
        # be pruned before `compare()` runs, rather than only suppress the
        # resulting mismatch report after the fact. Run right after
        # `reference_netlist` is read (the earliest point the
        # library-derived power-pin universe is available), and before the
        # `combine_devices_per_circuit`/flatten/`combine_devices` steps
        # below, none of which have anything to do with a power-only
        # circuit's own (device-less) content.
        power_only_pruning_warning = _lvs._prune_power_only_circuits(
            layout_netlist,
            reference_netlist,
            reference_pin_orders,
            layout_keep_name=layout_spec.get("top"),
            reference_keep_name=reference_spec.get("top"),
        )
        if power_only_pruning_warning is not None:
            power_only_pruning_warnings.append(power_only_pruning_warning)

    if opts.combine_devices_per_circuit is not None:
        reference_targets, reference_unmatched = (
            _lvs._resolve_combine_devices_per_circuit_targets(
                opts.combine_devices_per_circuit, reference_netlist
            )
        )
        # Issue #1557: mirrors `layout_pre_combine_snapshot`/
        # `layout_combined_circuits` above, taken here (immediately before
        # this side's own combine call) rather than up where the layout
        # side's snapshot was taken, so it reflects *this* netlist's own
        # pre-combine state.
        reference_pre_combine_snapshot = reference_netlist.dup()
        (
            reference_warnings,
            reference_combined_circuits,
        ) = _lvs._combine_circuit_devices_safely(
            reference_netlist,
            "reference",
            reference_targets,
            opts.combine_devices_max_attempts,
        )
        combine_per_circuit_warnings.extend(reference_warnings)
        combine_per_circuit_warnings.extend(
            _lvs._unmatched_combine_devices_per_circuit_warnings(
                reference_unmatched, "reference"
            )
        )
        # Issue #500, scoped down from the whole-netlist combine's own purge
        # (see `_purge_emptied_nets`'s docstring): a combined circuit's own
        # interior nodes left with nothing attached after the fold are
        # cleaned up on both sides here, once, after both sides' per-circuit
        # combining has finished -- not per call above -- so a circuit
        # touched only on one side does not leave the other side's
        # `counts.nets.*` looking stale by comparison.
        _lvs._purge_emptied_nets(layout_netlist)
        _lvs._purge_emptied_nets(reference_netlist)

        # Issue #1497/#1557: the reference side's own capacitor `C`
        # sum-conservation correction -- the layout side's equivalent
        # already ran, further up, before `flatten_layout` could collapse
        # its circuit boundaries (see the comment there for why the two
        # sides cannot share this same call site). The reference side has
        # no such ordering hazard here: `flatten_reference` does not run
        # until after this whole block, so this is still scoped correctly.
        if reference_combined_circuits:
            reference_parameter_correction = _lvs._correct_combine_parameters(
                reference_pre_combine_snapshot,
                reference_netlist,
                "reference",
                circuit_names=reference_combined_circuits,
            )
            if reference_parameter_correction is not None:
                combine_per_circuit_warnings.append(reference_parameter_correction)

    # Issue #6931: census of pinned unsupported ASAP7 masters beneath the
    # selected reference top, taken while the netlist still carries its
    # hierarchy (one SubCircuit per X card; `sliced_reference_file` has
    # already restricted a FinFET reference read to the compared top's own
    # subtree) -- the optional flatten right below is what discards it.
    # Consumed by `note_known_limit` only on a mismatching FinFET compare.
    reference_known_limit_counts = count_unsupported_asap7_instances(
        reference_netlist, reference_spec.get("top")
    )
    # Issue #9160: what each abstracted cell's stub declares, taken before
    # the flatten below can remove it -- the reference half of what
    # `_abstract_cell_pin_findings` reads for a cell both flattens removed.
    # Scoped to the circuits reachable from the compared top, as the compare
    # is. Under `normalize_stacks` that flatten is `_stack_normalise`'s,
    # after this stage returns, so this one point precedes it in every mode.
    reference_declared_cell_pins = _declared_cell_pins(
        _lvs._reachable_circuits(
            reference_netlist, reference_spec.get("top"), "reference"
        ),
        layout_abstracted_cells or [],
    )
    # Issue #8191: with `options.normalize_stacks` the flatten waits until the
    # layout has been normalised against this netlist
    # (`lvs_layout_stage._stack_normalise`).
    if opts.flatten_reference and not opts.normalize_stacks:
        reference_flatten_warning = _flatten_reference(
            reference_netlist,
            reference_spec.get("top"),
            opts.flatten_reference,
            layout_netlist,
            gate_level=reference_form == "gate-level-verilog",
        )
        if reference_flatten_warning is not None:
            flatten_warnings.append(reference_flatten_warning)
    return _ReferenceStage(
        reference_netlist_path=reference_netlist_path,
        reference_form=reference_form,
        anchor_top_level_pins=anchor_top_level_pins,
        power_connectivity=power_connectivity,
        reference_device_bulk=reference_device_bulk,
        reference_pdk_info=reference_pdk_info,
        reference_pin_order_sources=reference_pin_order_sources,
        reference_placeholder_classes=reference_placeholder_classes,
        reference_gate_level_case_folds=reference_gate_level_case_folds,
        supply_universe=supply_universe,
        # Both move `status`: an unresolved call (#2952) and, under
        # `options.strict_reference_parameters`, a dropped parameter.
        forced_mismatch_findings=(unresolved_subckt_call_findings + parameters.errors),
        precompare_findings=dimensions + parameters.warnings,
        reference_pin_order_files=reference_pin_order_files,
        reference_netlist=reference_netlist,
        reference_known_limit_counts=reference_known_limit_counts,
        declared_cell_pins=reference_declared_cell_pins,
        reference_source_card_findings=reference_source_card_findings,
        reference_parameter_coverage=parameters.coverage,
    )


def _reject_unpairable_sim_model_classes(
    reference_netlist: Any,
    layout_netlist: Any,
    deck: str | None,
    form: str,
) -> None:
    """Issue #5676: refuse a ``plain-element`` reference whose device classes
    are the PDK's own MOS **simulation model** names (each plain ``M`` card's
    model token, upper-cased by ``NetlistSpiceReader``) while the
    ``layout_netlist`` -- a curated-deck extraction -- names its MOS classes
    by the deck's generic names (``nfet``/``pfet``). The two class-name sets
    are disjoint, so the compare provably pairs nothing and would report a
    device/net-unmatched cascade that reads like a layout bug. Best-effort,
    like ``_reject_bare_deck_x_cards``: without a ``deck`` or for one
    with no curated model table, return early and leave validation to the
    reference read itself. Four clauses, all required:

    1. ``form`` is ``plain-element`` (the two conversion forms already
       rewrite the model tokens);
    2. ``deck``'s lower-cased model-name -> device-class table
       (:func:`klayout_tools.netlist_normalize.sim_model_classes`, issue
       #3882) is non-empty;
    3. some reference class name, case-folded, is a model in that table
       *and* the class it maps to is registered on the layout side -- the
       layout really does use the deck's generic class naming;
    4. the reference does *not* itself register a class of that mapped
       name -- a mixed reference (both ``sg13_lv_nmos`` and ``nfet``) keeps
       its generic-named devices pairable, so it is not refused.
    """
    if form != "plain-element" or not deck:
        return
    model_classes = sim_model_classes(deck)
    if not model_classes:
        return
    reference_names = _lvs._device_class_names(reference_netlist)
    reference_lowered = {name.lower() for name in reference_names}
    layout_lowered = {name.lower() for name in _lvs._device_class_names(layout_netlist)}
    offending = sorted(
        (name, target)
        for name in reference_names
        if (target := model_classes.get(name.lower())) is not None
        and target.lower() in layout_lowered
        and target.lower() not in reference_lowered
    )
    if not offending:
        return
    raise _lvs.LvsError(
        "reference netlist is in plain-element form but names PDK "
        "simulation model(s) "
        + ", ".join(name for name, _ in offending)
        + " as device classes, which cannot pair with the layout side's "
        "deck class name(s) "
        + ", ".join(target for _, target in offending)
        + " -- every device and net would come back unmatched. Set "
        'request.reference.form to "subckt-call", which rewrites an M '
        "card's model token to the deck's device class even when the "
        'reference contains no X cards -- see docs/cli/lvs.md, "Netlist '
        'form".'
    )
