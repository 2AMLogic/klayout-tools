"""Request-option parsing for :func:`klayout_tools.lvs.run_lvs` (issue #4126).

Split out of ``lvs.py`` so the per-file size ratchet holds. The parsers that
still live in ``lvs.py`` are imported from it at module level; ``lvs.py``
imports this module only inside ``run_lvs`` so the import graph stays acyclic
(the same direction ``lvs_short_nets`` documents).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from ._request_fields import check_known_fields
from .lvs import (
    LvsError,
    _parse_anchor_top_level_pins,
    _parse_compare_mos_flavour,
    _parse_layout_abstract_cells,
    _parse_layout_def_net_names,
    _parse_layout_def_pins,
    _parse_layout_label_layers,
    _parse_strict_top_level_pin_count,
)
from .lvs_combine import (
    _parse_combine_devices,
    _parse_combine_devices_max_attempts,
    _parse_combine_devices_per_circuit,
)
from .lvs_compare_parameters import parse_compare_parameters
from .lvs_composite_reference import refuse_unsupported_engine
from .lvs_derived_anchors import parse_derive_net_anchors
from .lvs_device_class_pairs import parse_device_class_pairs
from .lvs_extraction_deck import parse_extract_report
from .lvs_finfet import prepare_finfet_request
from .lvs_ignore_devices import parse_ignore_devices_in_cells
from .lvs_layout_short_nets import parse_layout_short_nets
from .lvs_mismatch import _parse_parameter_tolerance
from .lvs_mos_options import parse_ignore_mos_bulk
from .lvs_netgen_sources import SERIALIZED_ROUTE_OPTION
from .lvs_pin_options import _parse_layout_label_scope
from .lvs_power import _parse_power_connectivity
from .lvs_power_domains import parse_power_domains
from .lvs_reference_parameters import parse_strict_reference_parameters
from .lvs_replay import _layout_conversion_echo
from .lvs_resistor_offset import parse_apply_resistor_fixed_offset
from .lvs_runset import _ALLOWED_OPTIONS as _RUNSET_OPTIONS
from .lvs_runset import RUNSET_ENGINE, RUNSET_ONLY_OPTIONS
from .lvs_source_cards import parse_source_cards
from .lvs_supply import parse_supply_nets
from .lvs_timeout import parse_compare_timeout

_REQUEST_FIELDS = (
    "deck_file",
    "deck_vars",
    "engine",
    "hints",
    "layout",
    "omit_mismatches",
    "options",
    "portable_paths",
    "reference",
)
_REQUEST_SECTION_FIELDS = {
    "layout": (
        "abstract_cell_lef",
        "abstract_cell_pins",
        "abstract_cells",
        "deck",
        "deck_options",
        "declared_pins",
        "def_net_names",
        "def_pins",
        "device_map",
        "extract_report",
        "file",
        "form",
        "ignore_devices_in_cells",
        "join_same_named_nets",
        "label_layers",
        "label_scope",
        "netlist",
        "pin_source_cells",
        "rename_declared_pins",
        "top",
        "top_cell_pins",
    ),
    "reference": (
        "deck",
        "device_bulk",
        "device_map",
        "form",
        "gate_level_verilog",
        "library",
        "netlist",
        "pdk",
        "pdk_root",
        "pin_order_files",
        "source_cards",
        "top",
    ),
    "options": (
        "anchor_top_level_pins",
        "apply_resistor_fixed_offset",
        "combine_devices",
        "combine_devices_max_attempts",
        "combine_devices_per_circuit",
        "compare_mos_flavour",
        "compare_parameters",
        "compare_timeout_s",
        "derive_net_anchors",
        "device_class_pairs",
        "finfet_bulk",
        "flatten_layout",
        "flatten_reference",
        "ignore_mos_bulk",
        "netgen_binary",
        "netgen_setup",
        "netgen_timeout_s",
        "normalize_stacks",
        "parameter_tolerance",
        "strict_reference_parameters",
        "strict_top_level_pin_count",
        "supply_nets",
        "resume_extract",  # Issue #11647: read the retained extraction.
        SERIALIZED_ROUTE_OPTION,  # Reconstructed by --check --rerun for old reports.
        # Lists what both engines share too: power_connectivity, keep_extracted.
        *_RUNSET_OPTIONS,
    ),
    "hints": (
        "constant_nets",
        "equivalent_pins",
        "layout_short_nets",
        "same_nets",
        "short_nets",
    ),
}


def _validate_request_fields(request: dict[str, Any]) -> None:
    """Check field names before engine-specific parsing."""
    check_known_fields(request, _REQUEST_FIELDS, verb="lvs", error_cls=LvsError)
    refuse_unsupported_engine(request)
    for section, known in _REQUEST_SECTION_FIELDS.items():
        if section == "reference" and request.get("engine") == "klayout-runset":
            known = (*known, "ideal_passives")
        spec = request.get(section)
        if isinstance(spec, dict):
            check_known_fields(
                spec, known, verb="lvs", error_cls=LvsError, section=section
            )


@dataclass(frozen=True)
class _LvsRunOptions:
    """Request options parsed by `_parse_lvs_run_options` (issue #4126).

    Every field is a resolved value `run_lvs` reads later; the fields keep
    the names the former inline locals had.
    """

    deck_options: Any
    label_layers: Any
    join_same_named_nets: bool
    layout_abstraction: Any
    ignore_devices_in_cells: tuple[str, ...]
    def_net_names: Any
    def_pins: Any
    def_pins_echo: Any
    options: Any
    finfet_layout: Any
    finfet_bulk: Any
    normalize_stacks: bool
    keep_extracted: Any
    resume_extract: bool
    combine_devices: Any
    combine_device_classes: Any
    combine_devices_enabled: Any
    combine_devices_max_attempts: Any
    combine_devices_per_circuit: Any
    apply_resistor_fixed_offset: bool
    parameter_tolerance: Any
    compare_parameters: Any
    device_class_pairs: Any
    power_connectivity_enabled: Any
    power_connectivity_expected_nets: Any
    power_connectivity_domains: Any
    power_connectivity_echo: Any
    anchor_top_level_pins_requested: Any
    anchor_top_level_pins_echo: Any
    derive_net_anchors: bool
    strict_top_level_pin_count: Any
    compare_mos_flavour: Any
    ignore_mos_bulk: Any
    supply_nets: Any
    flatten_reference: Any
    compare_timeout_s: Any
    flatten_layout: Any
    netgen_setup_echo: Any
    layout_short_nets: Any
    layout_conversion_echo: Any
    source_cards: dict[str, str] | None
    extract_report: str | None
    engine: str = "klayout"
    strict_reference_parameters: bool = False  # issue #10538


def _parse_flatten_reference(
    options: dict[str, Any], default: bool
) -> bool | list[str]:
    """``options.flatten_reference``: a bool, or a list of circuit-name globs
    to keep un-flattened (issue #5322; e.g. pin-only stubs of abstracted
    cells). A non-empty list means "flatten everything except these"."""

    value = options.get("flatten_reference", default)
    if isinstance(value, list):
        if not all(isinstance(g, str) and g for g in value):
            raise LvsError(
                "options.flatten_reference list must contain only non-empty "
                "circuit-name glob strings"
            )
        return list(value) if value else False
    return bool(value)


def _parse_join_same_named_nets(layout_spec: dict[str, Any]) -> bool:
    value = layout_spec.get("join_same_named_nets", False)
    if not isinstance(value, bool):
        raise LvsError("request.layout.join_same_named_nets must be a boolean")
    if value and not (layout_spec.get("file") and layout_spec.get("deck")):
        raise LvsError(
            "request.layout.join_same_named_nets requires inline extraction "
            "with request.layout.file and request.layout.deck"
        )
    return value


def _refuse_runset_only_options(options: Any, engine: str) -> None:
    """Refuse an ``options`` key only the ``klayout-runset`` engine reads
    (issue #9697) when the request resolved to another engine.

    A recognized-but-inert key is the same silent failure as an unknown one:
    the caller believes ``options.klayout_binary`` or
    ``options.runset_timeout_s`` was applied and gets the unoptioned verdict.
    Key *presence* decides, so a neutral value (``false``) is refused too. A
    non-object ``options`` is left for the parsers below to report.
    """
    if not isinstance(options, dict):
        return
    wrong = [key for key in options if key in RUNSET_ONLY_OPTIONS]
    if wrong:
        raise LvsError(
            f"options.{wrong[0]} is not supported by engine '{engine}' "
            f"(it only applies to engine '{RUNSET_ENGINE}')"
        )


def _parse_lvs_run_options(
    request: dict[str, Any],
    request_dir: str,
    engine: str,
    layout_spec: dict[str, Any],
    reference_spec: dict[str, Any],
) -> _LvsRunOptions:
    """Parse and validate the request-option block of `run_lvs`.

    Pure parsing: no file IO and no netlist access. Evaluation order and every
    `LvsError` message are unchanged from when this was inline in `run_lvs`,
    except that a ``klayout-runset``-only option is refused first (issue #9697).
    """
    _refuse_runset_only_options(request.get("options"), engine)
    deck_options = layout_spec.get("deck_options")
    if deck_options is not None:
        if not isinstance(deck_options, dict) or not all(
            isinstance(key, str) and isinstance(value, str)
            for key, value in deck_options.items()
        ):
            raise LvsError(
                "request.layout.deck_options must be a JSON object mapping "
                "string keys to string values"
            )
        if deck_options and not layout_spec.get("deck"):
            # Meaningless without a deck to resolve against, like
            # `top_cell_pins`/`declared_pins` -- but `deck_options` also applies to
            # `layout.netlist` + `layout.deck` (issue #585), so `layout.deck`, not
            # `layout.file`, is the requirement.
            raise LvsError("request.layout.deck_options requires request.layout.deck")

    # Issue #2686: `layout.label_layers` mirrors `klt extract --label-layer`
    # (request field `label_layers`, issue #2656) for inline extraction only
    # -- see `_parse_layout_label_layers` for the shape and the
    # extraction-only rule. `None` when omitted/`null`.
    label_layers = _parse_layout_label_layers(layout_spec)
    # Issue #9298: `layout.label_scope` is validated here for every request
    # shape -- it rejects the pre-extracted `layout.netlist` shape outright,
    # so it must not be silently dropped there the way the pin options are.
    # The resolved value is read by `parse_layout_pin_options` inline.
    _parse_layout_label_scope(layout_spec)
    # Issue #2853: `layout.abstract_cells`/`abstract_cell_lef` mirror `klt
    # extract --abstract-cells`/`--abstract-cell-lef`. `abstract_cells` is
    # inline-extraction only; `abstract_cell_lef` is also accepted alone on
    # the `layout.netlist` shape, disclosure-only (#5842) -- see the parser.
    layout_abstraction = _parse_layout_abstract_cells(layout_spec, request_dir)
    ignore_devices_in_cells = parse_ignore_devices_in_cells(layout_spec)
    # Issue #4347: `layout.def_net_names`/`def_pins` mirror `klt extract
    # --def-net-names`/`--def-pins` for inline extraction only.
    def_net_names = _parse_layout_def_net_names(layout_spec)
    def_pins, def_pins_echo = _parse_layout_def_pins(layout_spec, request_dir)

    options = request.get("options") or {}
    # Issue #2813: a FinFET extraction deck's devices are only correct with
    # their geometry-counted `nfin` compared exactly -- every request shape or
    # option that would drop or relax it is refused up front, and the
    # nfin-preserving reference reader is selected below. `normalize_stacks`
    # (issue #8191) is parsed in the same call and refused on a planar deck.
    finfet_layout, finfet_bulk, normalize_stacks = prepare_finfet_request(
        layout_spec, reference_spec, options, engine
    )
    keep_extracted = bool(options.get("keep_extracted", False))
    # Issue #11647: read the retained extraction of an earlier run of this
    # request instead of extracting again -- the inline `layout.file` shape
    # of the `klayout` engine alone, the one shape that extracts.
    resume_extract = _parse_resume_extract(options, layout_spec, engine)
    # Issue #1370: `true`/`false` (the original shape) or a list of
    # device-class names restricting which classes are combined at all --
    # see `_parse_combine_devices`. `combine_devices` below is the resolved
    # value (echoed back verbatim in the response's `options` block);
    # `combine_device_classes` is the restriction (`None` for the bool
    # shape), and `combine_devices_enabled` is the plain "does combining run
    # at all" predicate every downstream branch already keyed on.
    combine_devices = _parse_combine_devices(options)
    combine_device_classes = (
        combine_devices if isinstance(combine_devices, list) else None
    )
    combine_devices_enabled = bool(combine_devices)
    # Issue #1412: caller-configurable retry budget for
    # `_combine_devices_safely`'s bounded-retry mitigation (issue #1185) --
    # previously a private `_COMBINE_DEVICES_MAX_ATTEMPTS` module constant
    # tuned against one small fixture, with no way for a caller working
    # against a much larger/complex netlist to raise it, or a caller
    # iterating on a small one to lower it. Parsed unconditionally (like
    # `flatten_layout`/`flatten_reference` above) so a malformed value is a
    # clean request error even when `combine_devices` is off, but only
    # consulted below when combining actually runs.
    combine_devices_max_attempts = _parse_combine_devices_max_attempts(options)
    # Issue #1552: per-subcircuit override of the whole-request
    # `combine_devices` boolean above -- lets a composed design give each of
    # its own macros its own combine_devices choice, honored simultaneously.
    # Mutually exclusive with a truthy `combine_devices` (bool `true` or a
    # non-empty device-class list): `combine_devices_per_circuit` already
    # lets an unmatched circuit fall back to a chosen default (name it with a
    # catch-all glob, e.g. `"*"`), so there is no combination of the two
    # options that is not ambiguous about which setting wins for a matched
    # circuit. An explicit `combine_devices: false` alongside it is a
    # harmless no-op (that is already every unmatched circuit's default), so
    # only a truthy value raises.
    combine_devices_per_circuit = _parse_combine_devices_per_circuit(options)
    if combine_devices_per_circuit is not None and combine_devices_enabled:
        raise LvsError(
            "request.options.combine_devices and "
            "request.options.combine_devices_per_circuit are mutually "
            "exclusive when combine_devices is truthy -- name every circuit "
            "combine_devices_per_circuit should combine explicitly (a "
            'catch-all `"*": true` glob included, if that is the intent) '
            "instead of also setting the whole-request combine_devices"
        )
    # Issue #9923: `apply_resistor_fixed_offset` (default `true`) switches
    # off the layout deck's post-combine resistor `fixed_offset_ohm`
    # correction without giving up the deck's device-class recovery. Parsed
    # unconditionally so a malformed value is a clean request error for every
    # shape; see `lvs_resistor_offset` for what the two call sites do with it.
    apply_resistor_fixed_offset = parse_apply_resistor_fixed_offset(options)
    parameter_tolerance = _parse_parameter_tolerance(options)
    # Issue #1928: the resolved `{<device-class>: [<parameter>, ...]}`
    # mapping, or `None` when the option was omitted -- see
    # `parse_compare_parameters`. Class/parameter names are validated once
    # each netlist is resolved (`apply_compare_parameters`, further down),
    # the same two-stage split `options.combine_devices`'s list shape uses.
    compare_parameters = parse_compare_parameters(options)
    # Issue #9361: the resolved `{<layout class>: <reference class>}` mapping,
    # or `None` when omitted. Class names are validated once each netlist is
    # resolved (`resolve_device_class_pairs`), the same two-stage split.
    device_class_pairs = parse_device_class_pairs(options, engine)
    # Issue #1952: the per-cell-instance power/ground pin-to-net check that
    # pairs with a signal-only `reference.form: "gate-level-verilog"`
    # compare -- see `_power_connectivity_report`. Parsed unconditionally
    # (like `combine_devices_max_attempts` above) so a malformed value is a
    # clean request error for every reference form, but only consulted for
    # `gate-level-verilog`, the one form whose reference structurally cannot
    # carry power connectivity of its own.
    (
        power_connectivity_enabled,
        power_connectivity_expected_nets,
        power_connectivity_echo,
    ) = _parse_power_connectivity(options)
    power_connectivity_domains = parse_power_domains(options.get("power_connectivity"))
    # Issue #2692: top-level pin anchoring -- parsed unconditionally here (the
    # same discipline `power_connectivity` above follows) so a malformed value
    # is a clean request error for every reference form, with the
    # form-dependent default resolved below once `reference_form` is known.
    # See `_apply_top_level_pin_anchors` for the soundness gap it closes.
    (
        anchor_top_level_pins_requested,
        anchor_top_level_pins_echo,
    ) = _parse_anchor_top_level_pins(options, engine)
    derive_net_anchors = parse_derive_net_anchors(options, engine)
    strict_top_level_pin_count = _parse_strict_top_level_pin_count(options)
    compare_mos_flavour = _parse_compare_mos_flavour(
        options, engine, layout_spec, reference_spec
    )
    ignore_mos_bulk = parse_ignore_mos_bulk(options, engine)
    supply_nets = parse_supply_nets(options)
    # Issue #1085: opt-in, per-side structural flatten -- see
    # `_flatten_netlist_safely`'s docstring for the full rationale (`klt
    # extract` is always flat, so a hierarchical reference/pre-extracted
    # layout netlist otherwise can never structurally match it).
    # Issue #4462: a FinFET layout is extracted flat at the transistor level,
    # so a gate-level reference (expanded to cell bodies) defaults to flat too.
    flatten_reference = _parse_flatten_reference(
        options,
        bool(finfet_layout and reference_spec.get("form") == "gate-level-verilog"),
    )
    # Issue #4165: opt-in deadline for the `klayout` engine's compare.
    compare_timeout_s = parse_compare_timeout(options, engine)
    flatten_layout = bool(options.get("flatten_layout", False))
    # Issue #1205: echoed verbatim (not resolved against `request_dir`), the
    # same convention `layout`/`reference` are echoed under -- so the
    # response's `options` block round-trips back into a request document
    # exactly as it was given. `null` for every `"klayout"`-engine run (and
    # for a netgen run that let netgen use its own trivial default setup).
    netgen_setup_echo = options.get("netgen_setup")
    # Issue #5632: `hints.layout_short_nets` -- the layout-side dual of
    # `hints.short_nets`, applied by `_resolve_layout_stage` before flatten
    # and combine. Parsed unconditionally here (the same discipline
    # `ignore_mos_bulk` above follows) so a malformed value is a clean
    # request error for every engine, with the netgen rejection inside the
    # parser.
    layout_short_nets = parse_layout_short_nets(request.get("hints") or {}, engine)
    # Issue #9183: `reference.source_cards` -- resolved here, before any
    # layout extraction starts, so a malformed policy is a clean request error
    # within seconds; `_read_reference_stage` applies it to the reference text.
    source_cards = parse_source_cards(
        reference_spec.get("source_cards"),
        reference_spec.get("form", "plain-element"),
        engine,
    )
    return _LvsRunOptions(
        deck_options=deck_options,
        label_layers=label_layers,
        join_same_named_nets=_parse_join_same_named_nets(layout_spec),
        layout_abstraction=layout_abstraction,
        ignore_devices_in_cells=ignore_devices_in_cells,
        def_net_names=def_net_names,
        def_pins=def_pins,
        def_pins_echo=def_pins_echo,
        options=options,
        finfet_layout=finfet_layout,
        finfet_bulk=finfet_bulk,
        normalize_stacks=normalize_stacks,
        keep_extracted=keep_extracted,
        resume_extract=resume_extract,
        combine_devices=combine_devices,
        combine_device_classes=combine_device_classes,
        combine_devices_enabled=combine_devices_enabled,
        combine_devices_max_attempts=combine_devices_max_attempts,
        combine_devices_per_circuit=combine_devices_per_circuit,
        apply_resistor_fixed_offset=apply_resistor_fixed_offset,
        parameter_tolerance=parameter_tolerance,
        compare_parameters=compare_parameters,
        device_class_pairs=device_class_pairs,
        power_connectivity_enabled=power_connectivity_enabled,
        power_connectivity_expected_nets=power_connectivity_expected_nets,
        power_connectivity_domains=power_connectivity_domains,
        power_connectivity_echo=power_connectivity_echo,
        anchor_top_level_pins_requested=anchor_top_level_pins_requested,
        anchor_top_level_pins_echo=anchor_top_level_pins_echo,
        derive_net_anchors=derive_net_anchors,
        strict_top_level_pin_count=strict_top_level_pin_count,
        compare_mos_flavour=compare_mos_flavour,
        ignore_mos_bulk=ignore_mos_bulk,
        supply_nets=supply_nets,
        flatten_reference=flatten_reference,
        compare_timeout_s=compare_timeout_s,
        flatten_layout=flatten_layout,
        netgen_setup_echo=netgen_setup_echo,
        layout_short_nets=layout_short_nets,
        layout_conversion_echo=_layout_conversion_echo(layout_spec),
        source_cards=source_cards,
        extract_report=parse_extract_report(layout_spec, request_dir),
        engine=engine,
        strict_reference_parameters=parse_strict_reference_parameters(
            options, reference_spec
        ),
    )


def _validate_portable_paths(value: Any) -> bool:
    """Optional ``request.portable_paths`` (issue #3798, mirroring
    ``klt place-and-route``'s from #3820): rewrite every absolute host path in
    the response to a committable form (see
    :mod:`klayout_tools.place_and_route_portable`). Omitted/``None`` is
    ``False``: the default response is unchanged."""
    if value is None:
        return False
    if not isinstance(value, bool):
        raise LvsError("request.portable_paths must be a boolean")
    return value


def _parse_resume_extract(
    options: Mapping[str, Any], layout_spec: Any, engine: str
) -> bool:
    """``options.resume_extract`` (issue #11647): ``true`` or ``false``, and
    only for the inline ``layout.file`` shape under the ``klayout`` engine."""
    value = options.get("resume_extract", False)
    if not isinstance(value, bool):
        raise LvsError("options.resume_extract must be true or false")
    if value and engine != "klayout":
        raise LvsError("options.resume_extract is only supported for engine 'klayout'")
    if value and "netlist" in layout_spec:
        raise LvsError(
            "options.resume_extract applies to inline extraction "
            "(request.layout.file + request.layout.deck): a pre-extracted "
            "request.layout.netlist is already the saved extraction"
        )
    return value
