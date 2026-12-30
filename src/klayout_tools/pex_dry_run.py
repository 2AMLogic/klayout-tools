"""``klt pex --dry-run`` (issues #5464, #5511): validate a committed
post-layout invocation and print its expansion, without extracting or
simulating.

Runs, in :func:`klayout_tools.pex.run_pex`'s own order, every engine-free
check: pre-extraction flag refusals (including multi-top's shared list, minus
the output-directory lock), extraction preflight (once per ``--top`` in
multi-top mode), per-testbench DUT resolution plus the multi-top per-top
``.SUBCKT`` check, and one nested ``klt sim --dry-run`` per testbench. Reuses
the real run's helpers so error messages match, names unverified stages in
``not_checked[]``, and writes nothing (no ``-o``, ``--outdir`` or
``--envelope-out``, and no output-directory lock).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any

from . import env_provenance, env_provenance_repo, pex_async
from . import pex_digital_in_place as _dip
from .decks.parasitics import device_deck_options
from .extract import ExtractError
from .extract_pdk_resolve import resolve_pdk_and_model_bindings
from .extract_preflight import (
    preflight_layout,
    require_declared_set_for_rename,
    resolve_parasitics_deck,
)
from .extract_resistance_graph_caps import ResistanceGraphCaps
from .extract_validate import validate_run_extract_args
from .parasitics_file import one_snapshot, resolve_parasitics_file
from .parasitics_temperature import ResistanceTemperature, preflight_temperature
from .pex import (
    SCHEMA_VERSION,
    PexError,
    _bound_testbenches,
    _load_testbench_requests,
    _require_single_dut,
    _resolve_reference_netlist_path,
    _resolve_testbench_body,
    _validate_measure_mode,
)
from .pex_device_delta import require_device_equivalence
from .pex_dry_run_gaps import ALWAYS_NOT_CHECKED as ALWAYS_NOT_CHECKED
from .pex_dry_run_gaps import _not_checked
from .pex_dry_run_report import coefficient_fields, legs, resolved_deck_options
from .pex_multi_top import _require_subckt_per_top
from .pex_multi_top_flags import resolve_tops
from .pex_port_binding import schematic_ports
from .pex_resistance_graph import (
    _reject_resistance_graph_with_distributed_rc,
    _reject_resistance_network_without_graph,
)
from .pex_runset import PexExtractOptions, pin_control_fields
from .pex_schematic_leg import schematic_adaptation
from .sim import SimError, run_sim


def _extraction_preflight(
    layout_path: str,
    deck_name: str,
    *,
    options: PexExtractOptions,
    for_top: str | None = None,
    file_out: dict[str, Any] | None = None,
) -> str:
    """Every engine-free check ``run_extract`` makes, in its own order, for
    the ``parasitics=True`` call ``klt pex`` always issues. Returns the
    resolved top-cell name. ``file_out`` (the out-parameter idiom
    ``extract_netlist_from_layout`` uses) receives ``"coefficient_file"``, the
    validated ``--parasitics-file``, when one was given (issue #11236).

    :class:`~klayout_tools.extract.ExtractError` is re-raised as the same
    ``extraction failed: ...`` :class:`~klayout_tools.pex.PexError`
    :func:`~klayout_tools.pex.run_pex` wraps its own ``run_extract`` call in,
    so a dry run's message is the real run's message -- the RC table's
    ``parasitic_corner`` refusal included (issue #10859). The deck error names
    the deck and ``--deck-option`` entries it cites, for the ``--format text``
    error line to show their control characters as escapes (issues #10778,
    #10859).
    """
    device_options = device_deck_options(options.deck_options)
    file_deck = None
    try:
        pdk_info, _model_bindings = resolve_pdk_and_model_bindings(
            deck_name=deck_name,
            deck_options=device_options,
            pdk_variant=options.pdk_variant,
            pdk_root=options.pdk_root,
            device_models=options.device_models,
        )
        if options.parasitics_file is not None:
            # Issue #11236: the same file validation `run_extract` runs, and
            # without --deck the deck the real preflight would extract with.
            coefficient_file, file_deck = resolve_parasitics_file(
                options.parasitics_file,
                deck_name=deck_name,
                deck_options=options.deck_options,
                label_layers=options.label_layers,
            )
            assert coefficient_file is not None  # a path was given
            table = coefficient_file.parasitics
            if file_out is not None:
                file_out["coefficient_file"] = coefficient_file
        else:
            table = resolve_parasitics_deck(deck_name, options.deck_options)
        preflight_temperature(table, options, file_out)

        _tie, critical_nets_set, parasitics_nets_set, _variants, net_selectors = (
            validate_run_extract_args(
                mom_net=None,
                spef_output=None,
                report_parasitics="full",
                substrate_spreading_net=None,
                substrate_tie_ohms=options.substrate_tie_ohms,
                critical_nets=options.critical_nets,
                parasitics_nets=None,
                parasitic_variants=options.parasitic_variants,
                parasitics_top_cell_only=False,
                parasitics_exclude_mom_cap_metal=False,
                resistance_graph=options.resistance_graph,
                resistance_graph_r_cut_ohm=options.resistance_graph_r_cut_ohm,
                resistance_graph_caps=options.resistance_graph_caps,
                emit_selected_resistance=options.resistance_graph,
                emit_resistance_network=options.resistance_network,
                critical_net_patterns=options.critical_net_patterns,
                critical_net_all=options.critical_net_all,
                critical_net_excludes=options.critical_net_excludes,
                parasitics_net_patterns=None,
                strict_net_patterns=False,
                distributed_rc=options.distributed_rc,
                resistance_paths=False,
                resistance_path_max_nodes=None,
                resistance_path_max_resistors=None,
                mom_rlc_net=options.mom_rlc_net,
                mom_rlc_resistance_ohm=options.mom_rlc_resistance_ohm,
                mom_rlc_capacitance_ff=options.mom_rlc_capacitance_ff,
                mom_rlc_inductance_nh=options.mom_rlc_inductance_nh,
                matched_device_groups=None,
                parasitics=True,
            )
        )

        preflight = preflight_layout(
            layout_path,
            deck_name,
            top=options.top,
            deck_options=device_options,
            label_layers=options.label_layers,
            deck=file_deck,
            refuse_options={
                "--top-cell-pins": options.top_cell_pins_only,
                "--abstract-cells": False,
                "--abstract-cell-lef": False,
                "--mom-net": False,
                "--probe": False,
                "--critical-net": bool(critical_nets_set)
                or (net_selectors is not None and net_selectors.has_critical),
                "--parasitics-net": bool(parasitics_nets_set)
                or (
                    net_selectors is not None
                    and bool(net_selectors.parasitics_patterns)
                ),
                "--def-pins": options.def_pins is not None,
                "--pin-source-cells": options.pin_source_cells is not None,
                "--rename-declared-pins": options.rename_declared_pins,
                "--tie-declared-pins": options.tie_declared_pins,
                "--subcircuit": False,
                "--hierarchical-cells": False,
                "--substrate-spreading": False,
                "--pdk": pdk_info is not None,
            },
        )
        require_declared_set_for_rename(
            options.rename_declared_pins, options.declared_pins, options.def_pins
        )
        require_declared_set_for_rename(
            options.tie_declared_pins,
            options.declared_pins,
            options.def_pins,
            flag="--tie-declared-pins",
        )
    except ExtractError as exc:
        prefix = (
            f"extraction failed for --top {for_top}"
            if for_top is not None
            else "extraction failed"
        )
        raise PexError(f"{prefix}: {exc}") from exc
    return preflight.top_cell.name


def _preflight_tops(
    layout_path: str,
    deck_name: str,
    tops: Sequence[str],
    options: PexExtractOptions,
    file_out: dict[str, Any] | None = None,
) -> tuple[str, list[dict[str, str]] | None]:
    """Resolve ``options.top`` once, or every ``--top`` in order (#5511). The
    coefficient file is the same for every top, so ``file_out`` holds one
    record however many preflights write it."""
    if len(tops) < 2:
        return (
            _extraction_preflight(
                layout_path, deck_name, options=options, file_out=file_out
            ),
            None,
        )
    resolved = [
        _extraction_preflight(
            layout_path,
            deck_name,
            options=replace(options, top=t),
            for_top=t,
            file_out=file_out,
        )
        for t in tops
    ]
    return resolved[0], [{"top": name} for name in resolved]


@one_snapshot()
def run_pex_dry_run(
    layout_path: str,
    testbench_paths: Sequence[str],
    deck_name: str,
    *,
    top: str | Sequence[str] | None = None,
    pdk_variant: str | None = None,
    pdk_root: str | None = None,
    backend: str | None = None,
    max_units_per_job: int | None = None,
    max_concurrent_jobs: int | None = None,
    hosts: int | None = None,
    resume: bool | None = None,
    capacity_wait_s: float | None = None,
    timeout_s: float | None = None,
    deck_options: Mapping[str, str] | None = None,
    declared_pins: frozenset[str] | None = None,
    rename_declared_pins: bool = False,
    tie_declared_pins: bool = False,
    top_cell_pins_only: bool = False,
    def_pins: frozenset[str] | None = None,
    pin_source_cells: frozenset[str] | None = None,
    label_layers: Mapping[str, tuple[int, int] | None] | None = None,
    tie_nets: Sequence[tuple[str, str]] | None = None,
    device_models: Mapping[str, str] | None = None,
    critical_nets: Sequence[str] | None = None,
    critical_net_patterns: Sequence[str] | None = None,
    critical_net_all: bool = False,
    critical_net_excludes: Sequence[str] | None = None,
    distributed_rc: bool = False,
    resistance_graph: bool = False,
    resistance_graph_r_cut_ohm: float | None = None,
    resistance_network: bool = False,
    resistance_graph_caps: ResistanceGraphCaps | None = None,
    parasitic_variants: Sequence[str] | None = None,
    substrate_tie_ohms: float | None = None,
    mom_rlc_net: str | None = None,
    mom_rlc_resistance_ohm: float | None = None,
    mom_rlc_capacitance_ff: float | None = None,
    mom_rlc_inductance_nh: float | None = None,
    parasitics_file: str | None = None,
    resistance_temperature: ResistanceTemperature | None = None,
    measure_command: Sequence[str] | None = None,
    reference_netlist: str | None = None,
    measure_timeout_s: float | None = None,
    flatten_schematic: bool = False,
    schematic_top: str | None = None,
    bind_pins_by_name: bool = False,
    device_equivalence: Mapping[str, str] | None = None,
    device_only_leg: bool = False,
    extract_only: bool = False,
    submit_only: bool = False,
    attach: str | None = None,
    digital_in_place_cell: str | None = None,
    digital_switch_sources: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Validate ``layout_path`` / ``testbench_paths`` / ``deck_name`` and
    report the expansion, extracting and simulating nothing.

    Returns the ``dry_run`` report described in ``docs/cli/pex.md``. Raises
    :class:`~klayout_tools.pex.PexError` (exit 1 through
    ``cli/pex_cmd.py``'s normal error envelope) on any validation failure --
    with the message the non-dry invocation gives for the same input,
    because the same helpers raise it.
    """
    # Issue #9409: `--device-equivalence` compiles with no netlist in hand,
    # so a malformed expression is refused here exactly as `run_pex` refuses
    # it -- first, before any other check, as there.
    require_device_equivalence(device_equivalence)
    # `klt sim --dry-run` refuses the same pair (`sim.py`'s `dry_run and
    # (submit_only or attach_job_id is not None)`): both are about dispatching
    # or collecting real jobs, which is exactly what a dry run does not do.
    if submit_only or attach is not None:
        flag = "--submit-only" if submit_only else "--attach"
        raise PexError(
            f"--dry-run cannot be combined with {flag}: a dry run neither "
            "submits nor collects jobs (the same pair `klt sim --dry-run` "
            "refuses)"
        )

    # The same pre-extraction refusals `run_pex` makes, in its own order --
    # minus `_own_pex_root`, which would take the output-directory lock.
    pex_async.validate_async_flags(
        submit_only=submit_only,
        attach=attach,
        backend=backend,
        resume=resume,
        measure_command=measure_command,
        extract_only=extract_only,
    )
    pex_async.validate_capacity_wait(capacity_wait_s, backend)
    command = _validate_measure_mode(
        measure_command,
        testbench_paths,
        reference_netlist,
        measure_timeout_s,
        timeout_s=timeout_s,
        extract_only=extract_only,
        flatten_schematic=flatten_schematic,
        schematic_top=schematic_top,
        bind_pins_by_name=bind_pins_by_name,
        device_only_leg=device_only_leg,
    )
    _reject_resistance_graph_with_distributed_rc(resistance_graph, distributed_rc)
    # Issue #5494 / #5511: normalise `--top` and apply the shared multi-top
    # flag refusals before reading the layout or testbenches.
    tops = resolve_tops(
        top,
        flatten_schematic=flatten_schematic,
        device_only_leg=device_only_leg,
        tie_nets=tie_nets,
        tie_declared_pins=tie_declared_pins,
        mom_rlc_net=mom_rlc_net,
        measure_command=measure_command,
        extract_only=extract_only,
        schematic_top=schematic_top,
        bind_pins_by_name=bind_pins_by_name,
    )
    _reject_resistance_network_without_graph(resistance_network, resistance_graph)
    # Issue #10244: the declaration's own refusals, then (below) its
    # placement and switching cards -- all engine-free, so a dry run checks
    # exactly what the real run checks before it extracts.
    dip = _dip.validate_declaration(
        digital_in_place_cell,
        digital_switch_sources,
        multi_top=len(tops) >= 2,
        measure_command=measure_command,
        extract_only=extract_only,
    )

    # The full run's own root choice for every `{path, scope}` field echoed
    # below (`layout`/`reference_netlist`, each testbench's `request` and
    # `schematic_netlist`): anchored on the layout's directory, with git's
    # per-path verdict -- a path the repository excludes is `external`
    # (#9457).
    repo_root = env_provenance_repo.checkout_root_for(layout_path)

    requests, _, _ = _load_testbench_requests(testbench_paths, timeout_s)
    # Issue #7818: the 28 extraction options `_extraction_preflight` reads,
    # bundled once -- the flat keyword signature above is the public
    # contract and stays unchanged.
    options = PexExtractOptions(
        top=tops[0] if tops else None,
        pdk_variant=pdk_variant,
        pdk_root=pdk_root,
        deck_options=deck_options,
        declared_pins=declared_pins,
        rename_declared_pins=rename_declared_pins,
        tie_declared_pins=tie_declared_pins,
        top_cell_pins_only=top_cell_pins_only,
        def_pins=def_pins,
        pin_source_cells=pin_source_cells,
        label_layers=label_layers,
        device_models=device_models,
        critical_nets=critical_nets,
        critical_net_patterns=critical_net_patterns,
        critical_net_all=critical_net_all,
        critical_net_excludes=critical_net_excludes,
        distributed_rc=distributed_rc,
        resistance_graph=resistance_graph,
        resistance_graph_r_cut_ohm=resistance_graph_r_cut_ohm,
        resistance_network=resistance_network,
        resistance_graph_caps=resistance_graph_caps,
        parasitic_variants=parasitic_variants,
        substrate_tie_ohms=substrate_tie_ohms,
        mom_rlc_net=mom_rlc_net,
        mom_rlc_resistance_ohm=mom_rlc_resistance_ohm,
        mom_rlc_capacitance_ff=mom_rlc_capacitance_ff,
        mom_rlc_inductance_nh=mom_rlc_inductance_nh,
        parasitics_file=parasitics_file,
        resistance_temperature=resistance_temperature,
    )
    file_out: dict[str, Any] = {}
    resolved_top, tops_block = _preflight_tops(
        layout_path, deck_name, tops, options, file_out
    )
    _dip.placement_count(layout_path, resolved_top, dip)

    body_paths = []
    dut_paths = []
    for path, request in zip(testbench_paths, requests, strict=True):
        body, dut = _resolve_testbench_body(path, request)
        body_paths.append(body)
        dut_paths.append(dut)
    _require_single_dut(dut_paths)
    _dip.switching_sources(
        dip, list(zip(testbench_paths, body_paths, strict=True)), requests
    )
    reference_netlist_path = _resolve_reference_netlist_path(
        extract_only, reference_netlist, dut_paths
    )

    if bind_pins_by_name:
        schematic_ports(reference_netlist_path, schematic_top or resolved_top)
    _bound_testbenches(schematic_top, resolved_top, reference_netlist_path, body_paths)
    # Issue #11157: the run's own asap7 card refusals, writing nothing. A
    # flattened DUT does not exist yet (`not_checked`).
    if not (flatten_schematic or extract_only or command is not None):
        schematic_adaptation(deck_name, reference_netlist_path)
    if len(tops) >= 2:
        _require_subckt_per_top(reference_netlist_path, tops)

    # Issue #4616/#4624/#5280: the shard flags the schematic leg would pass,
    # so the nested dry run expands exactly the unit list a real leg would.
    batch_shard = pex_async.batch_shard_flags(
        max_units_per_job=max_units_per_job,
        max_concurrent_jobs=max_concurrent_jobs,
        hosts=hosts,
        resume=resume,
        capacity_wait_s=capacity_wait_s,
        timeout_s=timeout_s,
    )

    testbenches: list[dict[str, Any]] = []
    for index, testbench_path in enumerate(testbench_paths):
        try:
            sim_report = run_sim(
                testbench_path, dry_run=True, backend=backend, **batch_shard
            )
        except SimError as exc:
            raise PexError(
                f"testbench '{testbench_path}': schematic-side simulation "
                f"failed: {exc}",
                code=exc.code,
            ) from exc
        testbenches.append(
            {
                "request": env_provenance.repo_relative_path(
                    testbench_path or None, repo_root=repo_root
                ),
                "schematic_netlist": env_provenance.repo_relative_path(
                    dut_paths[index] or None, repo_root=repo_root
                ),
                # The nested `klt sim --dry-run` report, unmodified.
                "sim": sim_report,
            }
        )

    return {
        # The same envelope every `klt pex` report rides, at the same
        # version: every field below is additive (docs/json-contract.md).
        "schema_version": SCHEMA_VERSION,
        "dry_run": True,
        **({"simulation_timeout_s": timeout_s} if timeout_s is not None else {}),
        "status": "valid",
        "layout": env_provenance.repo_relative_path(
            layout_path or None, repo_root=repo_root
        ),
        "deck": deck_name,
        "top": resolved_top,
        "tops": tops_block,
        "deck_options": resolved_deck_options(deck_name, deck_options, parasitics_file),
        **coefficient_fields(file_out, repo_root),
        "declared_pins": sorted(declared_pins) if declared_pins else None,
        # Issue #9556: one key per pin-promotion control given, none otherwise.
        **pin_control_fields(options),
        # `--extract-only` measures nothing at all, so it plans no leg.
        "legs": [] if extract_only else legs(device_only_leg),
        "reference_netlist": env_provenance.repo_relative_path(
            reference_netlist_path or None, repo_root=repo_root
        ),
        "testbenches": testbenches,
        "not_checked": _not_checked(
            tie_nets=tie_nets,
            command=command,
            flatten_schematic=flatten_schematic,
            bind_pins_by_name=bind_pins_by_name,
        ),
    }
