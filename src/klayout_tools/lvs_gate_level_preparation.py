"""Prepare a gate-level reference and retain its binding evidence for LVS."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any, NamedTuple

from . import lvs as _lvs
from .extract_progress import stage
from .lvs_gzip_input import decode_netlist
from .lvs_progress import REFERENCE_CONVERSION
from .lvs_substrate import layout_substrate_bulk
from .verilog_module_names import reference_module_names_from_text


class _GateLevelPreparation(NamedTuple):
    """A gate-level Verilog reference converted *before* extraction
    (issue #7822).

    Everything here is derived from the request and the reference file
    alone -- no extracted netlist is needed -- so `run_lvs` resolves it
    before the (potentially multi-minute) layout extraction stage and
    hands it to :func:`_read_reference_stage`, which then reads the
    already-converted text instead of re-converting. An invalid reference
    therefore fails in seconds with the very same "could not convert
    gate-level-verilog reference netlist ..." diagnostic, instead of
    after the extraction has finished. The conversion metadata (pin-order
    resolution and its provenance, port aliases, case folds) travels with
    the converted text so the later stage records exactly what a
    non-prepared run would have; operations that need the extracted
    netlist (supply pairing, the power-only prune, the port-alias join)
    stay in the later stage.
    """

    pin_order_files: list[str]
    pin_orders: dict[str, list[str]]
    pdk_info: dict[str, Any] | None
    sources: list[dict[str, Any]]
    port_aliases: dict[str, dict[str, str]]
    case_folds: list[dict[str, str]]
    #: ``None`` for a composite reference, whose netlist is SPICE (and so is
    #: ``source_sha256``).
    converted_text: str | None
    source_sha256: str | None
    module_names: dict[str, dict[str, str]]
    #: Full interfaces of the library stubs emitted by the planar conversion.
    master_pin_orders: dict[str, list[str]]
    #: The Verilog half of a composite reference (issue #11156).
    composite: Any = None


def _prepare_reference_stage(
    reference_spec: dict[str, Any], request_dir: str, opts: Any
) -> _GateLevelPreparation | None:
    """Issue #7822: validate and convert a ``gate-level-verilog`` reference
    (or the Verilog half of a composite one, issue #11156) up front, before
    layout extraction.

    Returns ``None`` for every other reference (their reads stay in
    :func:`_read_reference_stage`, unchanged). For the gate-level form this
    resolves the pin-order sources, converts the Verilog to plain-element
    SPICE and collects the conversion's metadata (port aliases, case folds)
    exactly as :func:`klayout_tools.lvs.read_reference_netlist` would --
    same steps, same diagnostics -- so a reference the converter rejects
    names the failing input immediately rather than after extraction.

    The work is the ``reference_conversion`` stage of the run's narration
    (issue #10074): on a large block the conversion alone runs for minutes.
    """
    from .lvs_composite_reference import is_composite, prepare_composite_reference

    prepare = _prepare_gate_level_reference
    if is_composite(reference_spec):
        prepare = prepare_composite_reference
    elif reference_spec.get("form", "plain-element") != "gate-level-verilog":
        return None
    with stage(REFERENCE_CONVERSION):
        return prepare(reference_spec, request_dir, opts)


def _prepare_gate_level_reference(
    reference_spec: dict[str, Any], request_dir: str, opts: Any
) -> _GateLevelPreparation:
    """The pin-order resolution and conversion of a gate-level reference."""
    reference_netlist_path = _lvs._require_path(
        reference_spec, "netlist", "reference", request_dir
    )
    pin_order_files = _lvs._resolve_reference_pin_order_files(
        reference_spec, request_dir
    )
    resolved_pin_orders = _lvs._resolve_gate_level_pin_orders(
        reference_spec.get("library"),
        reference_spec.get("pdk"),
        reference_spec.get("pdk_root"),
        pin_order_files=pin_order_files,
    )
    source = _read_reference_bytes(reference_netlist_path)
    text = decode_netlist(source, reference_netlist_path)
    port_aliases: dict[str, dict[str, str]] = {}
    case_folds: list[dict[str, str]] = []
    master_pin_orders: dict[str, list[str]] = {}
    converted = _convert_reference_text(
        reference_netlist_path,
        text,
        resolved_pin_orders.pin_orders,
        opts.finfet_layout,
        case_folds,
        port_aliases,
        master_pin_orders=master_pin_orders,
    )
    return _GateLevelPreparation(
        pin_order_files=pin_order_files,
        pin_orders=resolved_pin_orders.pin_orders,
        pdk_info=resolved_pin_orders.pdk_info,
        sources=resolved_pin_orders.sources,
        port_aliases=port_aliases,
        case_folds=case_folds,
        converted_text=converted,
        source_sha256=hashlib.sha256(source).hexdigest(),
        module_names=reference_module_names_from_text(text),
        master_pin_orders=master_pin_orders,
    )


def _convert_reference_text(
    path, text, pin_orders, finfet, case_folds, port_aliases, *, master_pin_orders=None
):
    try:
        converted = _lvs._convert_gate_level_reference(
            text, pin_orders, finfet, case_folds, master_pin_orders=master_pin_orders
        )
    except _lvs.VerilogNetlistError as exc:
        raise _lvs.LvsError(
            f"could not convert gate-level-verilog reference netlist "
            f"'{path}' to plain-element form: {exc}"
        ) from exc
    if port_aliases is not None:
        port_aliases.update(_lvs.collect_gate_level_port_aliases(text))
    return converted


def _read_reference_bytes(path: str) -> bytes:
    try:
        return Path(path).read_bytes()
    except OSError as exc:
        raise _lvs.LvsError(
            f"could not read reference netlist '{path}': {exc}"
        ) from exc


def _read_reference_text(path: str, form: str, *, prepared: str | None = None) -> str:
    """Reuse the prepared input when the source may have changed."""
    if prepared is not None:
        return prepared
    # KLayout opens gzipped SPICE in place. Exposing its includes to the
    # SPICE text pre-pass would re-anchor them relative to a symlink's name.
    return decode_netlist(
        _read_reference_bytes(path), path, allow_gzip=form == "gate-level-verilog"
    )


def _apply_gate_level_steps(
    port_aliases: dict[str, dict[str, str]],
    pin_orders: dict[str, list[str]] | None,
    composite: Any,
    layout_netlist: Any,
    reference_netlist: Any,
    layout_spec: dict[str, Any],
    reference_spec: dict[str, Any],
    request_dir: str,
    opts: Any,
    layout_abstracted_cells: list[dict[str, Any]] | None,
    port_alias_warnings: list[dict[str, Any]],
    pruning_warnings: list[dict[str, Any]],
    flatten_warnings: list[dict[str, Any]],
) -> tuple[Any, dict[str, Any]]:
    """The pre-compare steps a signal-only Verilog reference needs, returning
    ``(supply_universe, power_connectivity)``.

    Run for a ``gate-level-verilog`` reference and for a composite one (issue
    #11156), where ``composite`` limits them to the Verilog side: the power-pin
    universe comes from the converted Verilog alone (the SPICE top's supply
    pins would otherwise read as signals), and only library cells the SPICE
    side does not use are graded or pruned.
    """
    from .lvs_composite_reference import digital_view, eligible_cells, inline_modules

    evidence, graded, scope = reference_netlist, layout_netlist, {}
    if composite is not None:
        eligible = eligible_cells(composite, reference_netlist)
        evidence, graded = composite.netlist, digital_view(layout_netlist, eligible)
        scope = {"evidence_netlist": evidence, "only": eligible}
    # Issue #2021: joins every `assign`-aliased reference port's net onto
    # its canonical target's net -- run first, before anything else below
    # reads `reference_netlist`'s topology (the power connectivity report,
    # the power-only prune, and the comparer itself all need the
    # corrected shape).
    port_alias_warnings.extend(
        _lvs._apply_gate_level_port_aliases(port_aliases, reference_netlist)
    )
    # Issue #2136: derived here, before the power-only prune below, for
    # the same reason `_power_pin_connections` must run before it -- the
    # prune removes exactly the filler/tap instances whose power pins are
    # part of the evidence that the layout's rails are supply nets. Not
    # gated on `options.power_connectivity`: this is a disclosure about
    # what the *compare* did or did not verify, which a caller who turned
    # the separate power-connectivity check off needs at least as much.
    supply_universe = _lvs._supply_pin_universe(layout_netlist, evidence, pin_orders)
    # Issue #1952: the power/ground half of the compare, run *before*
    # the power-only prune below -- see `_power_pin_connections`'s
    # docstring for why that order is load-bearing (the prune removes
    # exactly the filler/tap instances whose power connectivity is the
    # only thing about them any check could verify).
    power_connectivity = _lvs._stub_gate_level_power_connectivity(
        opts.power_connectivity_enabled,
        graded,
        evidence,
        pin_orders,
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
        substrate_bulk=lambda: layout_substrate_bulk(layout_spec, request_dir, opts),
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
    # that follow, none of which have anything to do with a power-only
    # circuit's own (device-less) content.
    pruned = _lvs._prune_power_only_circuits(
        layout_netlist,
        reference_netlist,
        pin_orders,
        layout_keep_name=layout_spec.get("top"),
        reference_keep_name=reference_spec.get("top"),
        **scope,
    )
    if pruned is not None:
        pruning_warnings.append(pruned)
    if composite is not None:
        inlined = inline_modules(composite, reference_netlist, layout_netlist)
        if inlined is not None:
            flatten_warnings.append(inlined)
    return supply_universe, power_connectivity
