"""Layout resolve stage of :func:`klayout_tools.lvs.run_lvs` (issue #5157).

Stage 1/6 of the ``run_lvs`` split (#5144). Split out of ``lvs.py`` so the
per-file size ratchet holds. The helpers that still live in ``lvs.py`` are
imported from it at module level; ``lvs.py`` imports this module only inside
``run_lvs`` so the import graph stays acyclic (the same direction
``lvs_run_options`` documents).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, NamedTuple

from ._provenance import INPUT_ROLE_LAYOUT, INPUT_ROLE_NETLIST
from .extract_net_locations import LayoutNetLocations
from .lvs import (
    _reachable_circuits,
    _resolve_layout,
    select_circuit,
)
from .lvs_checkpoint import PORT_LABELS_STATE
from .lvs_combine import (
    _combine_circuit_devices_safely,
    _correct_combine_parameters,
    _resolve_combine_devices_per_circuit_targets,
    _unmatched_combine_devices_per_circuit_warnings,
)
from .lvs_coverage import _implausible_dimensions
from .lvs_crash_diagnostics import crash_stage
from .lvs_extraction_deck import ExtractionDeck, read_extraction_deck
from .lvs_finfet import apply_finfet_bulk_hierarchy
from .lvs_finfet_flatten import flatten_layout_netlist
from .lvs_flatten import flatten_reference, root_selected_circuit
from .lvs_flatten_black_boxes import layout_black_boxes, reference_flatten
from .lvs_ignore_devices import ignore_devices_warnings
from .lvs_known_limits import count_unsupported_asap7_instances
from .lvs_layout_short_nets import apply_layout_short_nets
from .lvs_mos_options import split_layout_mos_flavours
from .lvs_pin_interface import (
    _CellPins,
    _declared_cell_pins,
    _subcircuit_wired_pin_names,
)
from .lvs_stack_normalise import (
    is_flat,
    normalise_stacks_pairs,
    pairs_cover_devices,
)
from .lvs_supply import supply_fragmentation_findings
from .netlist_normalize_scan import spice_name_key

if TYPE_CHECKING:
    import klayout.db as kdb

    from .lvs_run_options import _LvsRunOptions


class LayoutCircuitNames(NamedTuple):
    """Layout declarations and the subset used by the selected top before flattening."""

    declared: set[str]
    reachable: set[str]


class _LayoutStage(NamedTuple):
    """Everything `run_lvs` reads after the layout resolve + snapshot stage
    (issue #5157, stage 1/6 of the `run_lvs` split, #5144)."""

    layout_netlist: kdb.Netlist
    layout_hash_source: str
    extracted_netlist_path: str | None
    layout_pin_renames: Any
    layout_abstracted_cells: Any
    layout_pin_options_echo: dict[str, Any]
    supply_findings: list[dict[str, Any]]
    dimensions: list[dict[str, Any]]
    layout_input_role: str
    flatten_warnings: list[dict[str, Any]]
    power_only_pruning_warnings: list[dict[str, Any]]
    gate_level_port_alias_warnings: list[dict[str, Any]]
    combine_per_circuit_warnings: list[dict[str, Any]]
    layout_circuit_names: LayoutCircuitNames
    finfet_bulk_records: Any
    layout_known_limit_counts: dict[str, int]
    layout_short_nets_warnings: list[dict[str, Any]]
    #: Issue #9246: the selected top's pin names whose net touched a
    #: subcircuit pin before `flatten_layout`, or `None` when it does not run.
    subcircuit_wired_pins: set[str] | None
    layout_declared_cell_pins: dict[str, _CellPins]
    #: Issue #9361: the `layout.form: "subckt-call"` conversion's placeholder
    #: classes (`{}` for every other layout shape), excluded from the compare
    #: by the engine branches.
    layout_placeholder_classes: dict[str, str]
    #: Issue #9502: the inline extraction's net-shape handle -- it keeps that
    #: extraction's `LayoutToNetlist` alive so the `net.merged`/`net.split`
    #: entries can read layout locations back after the compare; `None` for
    #: the pre-extracted `layout.netlist` shape, which reads no layout.
    layout_net_locations: LayoutNetLocations | None
    layout_ignored_device_cells: list[dict[str, Any]]
    ignore_devices_warnings: list[dict[str, Any]]
    #: Issue #9923: the `device.deck_missing` warnings for a pre-extracted
    #: netlist read without a `layout.deck` whose `X` cards a curated deck
    #: would recover (`[]` for every other request).
    deck_missing_warnings: list[dict[str, Any]]
    extraction_deck: ExtractionDeck | None
    #: Issue #11647: what ``options.resume_extract`` did -- ``{}`` when it
    ## was not asked for.
    checkpoint: dict[str, Any]
    #: Issue #11759: the layout top's nets carrying two or more top-cell
    #: labels, for `pin.short` (`[]` for every engine but `"klayout"`).
    port_label_nets: list[dict[str, Any]]


@crash_stage("layout resolution")
def _resolve_layout_stage(
    layout_spec: dict[str, Any],
    reference_spec: dict[str, Any],
    request_dir: str,
    opts: _LvsRunOptions,
    progress: bool | str,
    coverage: dict[str, Any] | None = None,
    *,
    extractor_out: list[kdb.LayoutToNetlist] | None = None,
) -> _LayoutStage:
    """Resolve the layout netlist and take the pre-flatten snapshots.

    Pure extraction from `run_lvs` (issue #5157): layout resolve, supply
    findings, per-circuit combine, FinFET bulk policy and the optional
    `flatten_layout`. Returns the locals later stages read; the warning lists
    are created here and appended to later (collect-early/append-late).
    `extraction_deck` (issue #11045) is the deck of the `layout.extract_report`
    a pre-extracted request names, bound to the resolved netlist, else `None`."""
    # Issue #9502: the handle the inline extraction keeps its
    # `LayoutToNetlist` in for the compare's `net.merged`/`net.split`
    # locations; there is no layout to read back for the `layout.netlist`
    # shape, so it never gets one.
    net_locations = None if "netlist" in layout_spec else LayoutNetLocations()
    ignored_device_cells: list[dict[str, Any]] = []
    deck_missing_warnings: list[dict[str, Any]] = []
    checkpoint: dict[str, Any] = {}
    port_labels: list[dict[str, Any]] = []  # issue #11759, for `pin.short`
    (
        layout_netlist,
        # Issue #2659: the request's own verbatim `layout.file`/
        # `layout.netlist` echo is no longer what the response reports --
        # `layout` is now built from `layout_hash_source` (the resolved
        # path) via `env_provenance.repo_relative_path`, so the field is portable across
        # checkouts. `_resolve_layout` still returns the echo for callers
        # that want it.
        _layout_echo,
        layout_hash_source,
        extracted_netlist_path,
        layout_net_label_positions,
        layout_pin_renames,
        layout_abstracted_cells,
        layout_pin_options_echo,
        layout_placeholder_classes,
    ) = _resolve_layout(
        layout_spec,
        request_dir,
        opts.keep_extracted,
        opts.combine_devices_enabled,
        opts.deck_options,
        opts.label_layers,
        reference_spec.get("deck"),
        opts.layout_abstraction,
        opts.def_net_names,
        opts.def_pins,
        progress,
        coverage,
        join_same_named_nets=opts.join_same_named_nets,
        net_locations=net_locations,
        extractor_out=extractor_out,
        engine=opts.engine,
        ignore_devices_in_cells=opts.ignore_devices_in_cells,
        ignored_device_cells_out=ignored_device_cells,
        apply_resistor_fixed_offset=opts.apply_resistor_fixed_offset,
        deck_missing_findings_out=deck_missing_warnings,
        hierarchical=opts.hierarchical,
        resume_extract=opts.resume_extract,
        checkpoint_out=checkpoint,
        port_labels_out=port_labels,
    )
    if checkpoint.get("resumed"):
        # A retained netlist carries no drawn label and no extractor: as
        # `layout.netlist`, the compare reads no locations back.
        net_locations = None
        port_labels = checkpoint["record"]["state"][PORT_LABELS_STATE]
    if net_locations is not None:
        net_locations.label_positions = layout_net_label_positions
    extraction_deck = read_extraction_deck(opts.extract_report, layout_hash_source)
    ignored_warnings = ignore_devices_warnings(
        opts.ignore_devices_in_cells, ignored_device_cells
    )
    # Inspect original scoped nets before any transform can discard a power
    # island or flatten independent child definitions into a shared scope.
    supply_findings = supply_fragmentation_findings(
        select_circuit(layout_netlist, layout_spec.get("top"), "layout"),
        opts.supply_nets,
        layout_net_label_positions,
    )

    dimensions = _implausible_dimensions(
        layout_netlist,
        _reachable_circuits(layout_netlist, layout_spec.get("top"), "layout"),
        "layout",
    )
    split_layout_mos_flavours(layout_netlist, opts.compare_mos_flavour)

    # Issue #5632: `hints.layout_short_nets` joins named layout nets on the
    # selected top circuit before anything below can consume the joined
    # result -- before the per-circuit and whole-netlist `combine_devices`
    # steps, before `flatten_layout` (which merges sub-cell nets by
    # connectivity, so a tie made here survives it -- the constraint
    # `apply_finfet_bulk_hierarchy`'s docstring records for a layout-side
    # `join_nets`), and before the gate-level power-only prune. A no-op
    # (empty list) unless the request declares the hint.
    layout_short_nets_warnings = apply_layout_short_nets(
        opts.layout_short_nets,
        select_circuit(layout_netlist, layout_spec.get("top"), "layout"),
    )

    # Issue #2027: which *kind* of artifact `layout_hash_source` is, for
    # `provenance.input.role`. `_resolve_layout` returns the original
    # GDS/OASIS stream for the `layout.file` (inline extraction) shape and
    # the caller-supplied SPICE file for the pre-extracted `layout.netlist`
    # shape -- byte-identical to what `klt drc` hashes in the first case, a
    # netlist in the second. `klt signoff`'s provenance cross-check compares
    # `input.content_hash` only within one role, so declaring this is what
    # stops a pre-extracted LVS report from "disagreeing" with the DRC
    # report of the very same design. `_resolve_layout` has already rejected
    # a spec with both keys (or neither), so this mirrors its own branch.
    layout_input_role = (
        INPUT_ROLE_NETLIST if "netlist" in layout_spec else INPUT_ROLE_LAYOUT
    )

    flatten_warnings: list[dict[str, Any]] = []
    # Issue #1622/#2244: disclosure for `_prune_power_only_circuits`, filled
    # in once `reference_netlist` is available below (only ever nonempty for
    # `reference.form: "gate-level-verilog"`).
    power_only_pruning_warnings: list[dict[str, Any]] = []
    # Issue #2021: disclosure for `_apply_gate_level_port_aliases`, filled in
    # once `reference_netlist` is available below (only ever nonempty for
    # `reference.form: "gate-level-verilog"`, and then only when the
    # reference declares an `assign`-aliased port).
    gate_level_port_alias_warnings: list[dict[str, Any]] = []
    # Issue #1552: `options.combine_devices_per_circuit`'s per-macro combine
    # choices must run *before* either side's optional structural flatten
    # (`options.flatten_layout`/`options.flatten_reference`, issue #1085)
    # collapses the very circuit boundaries this option scopes against --
    # see `_combine_circuit_devices_safely`'s docstring. Applies only to a
    # `layout.netlist` (pre-extracted, possibly hierarchical) shape's own
    # circuits; a `layout.file` inline extraction always produces a single
    # flat circuit (no boundary yet to scope against -- see #1085), so this
    # is a no-op there regardless of what the map names.
    combine_per_circuit_warnings: list[dict[str, Any]] = []
    # Issue #1557: the whole-netlist `Netlist.dup()` snapshot taken *before*
    # any per-circuit combining runs on this side -- the pre-combine input
    # `_correct_combine_parameters` needs below, mirroring the
    # whole-netlist `combine_devices` path's own `layout_snapshot`/
    # `reference_snapshot` (taken the same way, for the same reason, further
    # down). `layout_combined_circuits` collects the subset of
    # `layout_targets` that combined *cleanly* (see
    # `_combine_circuit_devices_safely`'s return contract) -- both are
    # populated below only when `combine_devices_per_circuit` is set, and
    # consumed once both sides have finished combining (after the net purge
    # below) and again once `layout_deck` is resolved further down (the
    # deferred resistor `fixed_offset_ohm` correction, issue #559/#585).
    layout_pre_combine_snapshot: kdb.Netlist | None = None
    layout_combined_circuits: list[str] = []
    if opts.combine_devices_per_circuit is not None:
        layout_targets, layout_unmatched = _resolve_combine_devices_per_circuit_targets(
            opts.combine_devices_per_circuit, layout_netlist
        )
        layout_pre_combine_snapshot = layout_netlist.dup()
        layout_warnings, layout_combined_circuits = _combine_circuit_devices_safely(
            layout_netlist,
            "layout",
            layout_targets,
            opts.combine_devices_max_attempts,
        )
        combine_per_circuit_warnings.extend(layout_warnings)
        combine_per_circuit_warnings.extend(
            _unmatched_combine_devices_per_circuit_warnings(layout_unmatched, "layout")
        )

        # Issue #1497/#1557/#2374: the same post-combine parameter-
        # conservation correction the whole-netlist `combine_devices` path
        # applies (further down, gated on `combine_devices_enabled`), scoped
        # here to just the circuit(s) this side actually combined *cleanly*
        # -- a circuit left uncombined (named `False`, unmatched, or not
        # named at all) or whose combine was reported
        # `device.combine_incomplete` is never touched. Applied here,
        # immediately, rather than deferred alongside the reference side's
        # own correction below (where it would be more symmetric-looking):
        # `flatten_layout` runs immediately after this block, and once it
        # collapses this side's circuit boundaries away,
        # `_combine_parameter_expectations`'s per-circuit-name grouping key
        # can no longer line up a post-combine device's
        # (now-`layout_spec.get("top")`-named) circuit against the
        # pre-combine snapshot's original circuit name -- silently matching
        # nothing and leaving a corrupted parameter uncorrected (caught by
        # this fix's own end-to-end test after initially placing this call
        # after `flatten_layout`, alongside the reference side's).
        if layout_combined_circuits:
            layout_parameter_correction = _correct_combine_parameters(
                layout_pre_combine_snapshot,
                layout_netlist,
                "layout",
                circuit_names=layout_combined_circuits,
            )
            if layout_parameter_correction is not None:
                combine_per_circuit_warnings.append(layout_parameter_correction)

    # Issue #4514: the FinFET bulk policy runs per circuit *before* the layout
    # flatten, so rail labels drawn in sub-cells resolve inside their own cell.
    finfet_bulk_records = _apply_finfet_bulk_policy(
        layout_netlist, layout_spec, opts.finfet_layout, opts.finfet_bulk
    )
    # Issue #6931: census of pinned unsupported ASAP7 masters beneath the
    # selected top, taken while the netlist still carries its hierarchy --
    # the FinFET extractor names each circuit after its GDS cell (verified:
    # `LayoutToNetlist` with a `RecursiveShapeIterator` keeps per-cell
    # circuits and one subcircuit entry per placement), and the optional
    # flatten right below is what discards it. Consumed by `note_known_limit`
    # only on a mismatching FinFET compare; gathered unconditionally because
    # the walk is O(circuits + subcircuit edges).
    layout_known_limit_counts = count_unsupported_asap7_instances(
        layout_netlist, layout_spec.get("top")
    )
    # Issue #12238: the black boxes `flatten_layout` leaves in place.
    black_boxes = layout_black_boxes(
        layout_netlist, layout_spec.get("top"), reference_spec, opts
    )
    # Issue #9246: the selected top's pins whose net touches a subcircuit
    # pin, read before `flatten_layout` inlines those subcircuits -- else
    # `pin.open` (#9194) reads a pin wired only through an abstracted cell as
    # a cut wire. Not read when black boxes are kept (a pin bare then is cut).
    # Under `normalize_stacks` nothing before the deferred flatten rewires them.
    subcircuit_wired_pins = (
        _subcircuit_wired_pin_names(
            select_circuit(layout_netlist, layout_spec.get("top"), "layout")
        )
        if opts.flatten_layout and not black_boxes
        else None
    )
    # Issue #9160: what each abstracted cell's circuit declares, taken before
    # the flatten below can remove it -- the layout half of what
    # `_abstract_cell_pin_findings` reads for a cell both flattens removed.
    # Scoped to the circuits reachable from the compared top, as the compare
    # is. Under `normalize_stacks` that flatten is `_stack_normalise`'s,
    # after this stage returns, so this one point precedes it in every mode.
    reachable = _reachable_circuits(layout_netlist, layout_spec.get("top"), "layout")
    layout_declared_cell_pins = _declared_cell_pins(reachable, layout_abstracted_cells)
    # Unresolved SPICE calls check all layout declarations (#2952). Missing
    # Verilog cells check only the hierarchy being compared (#11995).
    layout_circuit_names = LayoutCircuitNames(
        {circuit.name.upper() for circuit in layout_netlist.each_circuit()},
        {spice_name_key(circuit.name) for circuit in reachable},
    )
    # Issue #8191: with `options.normalize_stacks` the flatten waits until the
    # reference has been read, so the normalisation sees both sides' circuits
    # (`_normalise_stacks_and_flatten`, called by `run_lvs`).
    if opts.flatten_layout and not opts.normalize_stacks:
        if "netlist" in layout_spec:
            root_selected_circuit(layout_netlist, layout_spec.get("top"))
        flatten_layout_netlist(
            layout_netlist,
            opts.finfet_layout,
            flatten_warnings,
            layout_spec.get("top"),
            keep=black_boxes,
        )
    return _LayoutStage(
        layout_netlist,
        layout_hash_source,
        extracted_netlist_path,
        layout_pin_renames,
        layout_abstracted_cells,
        layout_pin_options_echo,
        supply_findings,
        dimensions,
        layout_input_role,
        flatten_warnings,
        power_only_pruning_warnings,
        gate_level_port_alias_warnings,
        combine_per_circuit_warnings,
        layout_circuit_names,
        finfet_bulk_records,
        layout_known_limit_counts,
        layout_short_nets_warnings,
        subcircuit_wired_pins,
        layout_declared_cell_pins,
        layout_placeholder_classes,
        net_locations,
        ignored_device_cells,
        ignored_warnings,
        deck_missing_warnings,
        extraction_deck,
        checkpoint,
        port_labels,
    )


def _apply_finfet_bulk_policy(
    layout_netlist: kdb.Netlist,
    layout_spec: Mapping[str, Any],
    finfet_layout: bool,
    finfet_bulk: Mapping[str, str] | None,
) -> list[dict[str, Any]]:
    """Run ``options.finfet_bulk`` per circuit; a no-op (no top lookup) unless
    the layout is FinFET and the policy is set."""
    if not (finfet_layout and finfet_bulk):
        return []
    with crash_stage("FinFET bulk join"):
        return apply_finfet_bulk_hierarchy(
            select_circuit(layout_netlist, layout_spec.get("top"), "layout"),
            finfet_bulk,
            deck_name=layout_spec["deck"],
        )


def _stack_normalise(
    netlists: tuple[kdb.Netlist, kdb.Netlist],
    request: Mapping[str, Any],
    opts: _LvsRunOptions,
    flatten_warnings: list[dict[str, Any]],
    *,
    expanded_subckts: frozenset[str] = frozenset(),
) -> list[dict[str, Any]]:
    """Issue #8191: with ``options.normalize_stacks`` both stages leave their
    optional flatten to here, so the reduction sees every circuit pair the
    two netlists share by name while both still carry their hierarchy (the
    cost is per library cell, not per placement). ``netlists`` is
    ``(layout, reference)``. Returns the normalisation records; a no-op
    (``[]``) without the option, the stages having flattened themselves.

    A flat side against a hierarchical one has no per-cell pairs; it is
    reduced only once both flattens have made every device sit in the two
    tops, and not at all when the request keeps such sides as they are (the
    compare would report the hierarchy difference regardless, and rewriting
    one side alone could turn a matching stack into a mismatching one)."""
    if not opts.normalize_stacks:
        return []
    layout_netlist, reference_netlist = netlists
    layout_spec, reference_spec = request["layout"], request["reference"]
    layout_top, reference_top = layout_spec.get("top"), reference_spec.get("top")
    covered = pairs_cover_devices(
        layout_netlist, reference_netlist, layout_top, reference_top
    )
    records = (
        normalise_stacks_pairs(
            layout_netlist, reference_netlist, layout_top, reference_top
        )
        if covered
        else []
    )
    gate_level = reference_spec.get("form") == "gate-level-verilog"
    layout_reachable: set[str] = set()
    if opts.flatten_reference is True and gate_level:
        # Capture the compared hierarchy before layout flattening inlines it.
        layout_reachable = {
            spice_name_key(circuit.name)
            for circuit in _reachable_circuits(layout_netlist, layout_top, "layout")
        }
    # Issue #12238: both flattens apply the keep-lists the stages apply.
    layout_names = {circuit.name.upper() for circuit in layout_netlist.each_circuit()}
    if opts.flatten_layout:
        # `layout.netlist` is refused on a FinFET deck, so the
        # `root_selected_circuit` branch of `_resolve_layout_stage` cannot apply.
        keep = layout_black_boxes(layout_netlist, layout_top, reference_spec, opts)
        flatten_layout_netlist(
            layout_netlist, opts.finfet_layout, flatten_warnings, layout_top, keep
        )
    if opts.flatten_reference:
        warning = flatten_reference(
            reference_netlist,
            reference_top,
            reference_flatten(
                reference_spec, reference_netlist, layout_netlist, layout_names, opts
            ),
            layout_netlist,
            gate_level=gate_level,
            supply_nets=opts.supply_nets,
            expanded_subckts=expanded_subckts,
            layout_top=layout_top,
            layout_reachable=layout_reachable,
        )
        if warning is not None:
            flatten_warnings.append(warning)
    if (
        not covered
        and is_flat(layout_netlist, layout_top)
        and is_flat(reference_netlist, reference_top)
    ):
        records = normalise_stacks_pairs(
            layout_netlist, reference_netlist, layout_top, reference_top
        )
    return records
