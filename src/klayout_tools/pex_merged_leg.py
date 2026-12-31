"""Attach lumped parasitics to the KLayout runset netlist by geometric net
correspondence (issue #6606).

:func:`merged_runset_extract` drives the whole route: the runset leg as the
parasitic-free one runs it, a second curated extraction **with** parasitics, the join,
the merge, and the report enrichment. ``klt pex`` runs it only for ``--deck`` or
``--parasitics-file`` (a lone file also supplies the layers, issue #11236) under
``--engine klayout-runset``. The writer's ``omitted_couplings`` and ``substrate_return``
correspondence records feed a declared run's ``digital_in_place.boundary_paths`` (issue
#11089, :func:`klayout_tools.pex_boundary_paths.merged_boundary_paths`), so they
describe the cards written here and nothing else.
Under the runset engine, the merged route honours the critical-net selectors on the
parasitic side (issue #11075); selected lateral coupling pairs reach the matched hubs.

A matched net's series R is written as a star over its runset device terminals wherever
the terminal join (:mod:`klayout_tools.pex_merged_terminals`) can map them -- each
mapped terminal moves to its own leg node with the curated star's leg resistance back to
the net, so extracted R sits in a signal path (issue #11528); interchangeable parallel
units pair as a group and share its legs' R evenly (issue #11908). A net with no
mappable terminal gets one of two forms (issue #12071): by default the older one, a
lumped R from the node holding every terminal to the hub holding the capacitors -- no
signal crosses it at DC, but in AC and transient analysis it screens the net's own
capacitance -- or, under ``--unmapped-net-resistance unwritten``, no R at all, with the
capacitors on the net's own node. ``extraction.net_correspondence.series_resistance[]``
says, per matched net, which form was written and which terminals stayed on the hub and
why; ``shielding_resistance_nets[]`` names every net given the screening form with a
capacitor behind the R, and the report warns about them.
"""

from __future__ import annotations

import os
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from ._provenance import sha256_file
from .extract import run_extract
from .extract_netlist_target import OutputPathError, resolve_netlist_target
from .extract_netselect import split_exact_net_selectors
from .extract_preflight import preflight_layout
from .parasitics_temperature import netlist_temperature_note
from .pex_errors import PexError
from .pex_layer_roles import coincidence_warnings, format_layer
from .pex_merged_cards import (
    MERGED_MODEL_RESISTANCE,
    _format_number,
    attachment_source,
    circuit_bounds,
    plan_resistance,
    rewrite_netlist,
    shielding_resistance,
    write_legs,
)
from .pex_merged_coupling import _coupling_cards, _substrate_references, carries_value
from .pex_merged_flags import carry_shielding_resistance_warning, screening_nets
from .pex_merged_names import fresh_name, instance_names
from .pex_merged_pins import bind_declared_ports
from .pex_merged_terminals import SHIELDING, UNWRITTEN, NetResistance
from .pex_net_correspondence import (
    build_probes,
    correspondence,
    preferred_renames,
    substrate_taps,
)
from .pex_runset import PexExtractOptions, carry_critical_net_selectors


def _substrate_return(
    substrate: str,
    curated_nets: Sequence[Mapping[str, Any]],
    parasitics: Mapping[str, Any],
    matched: Sequence[Mapping[str, Any]],
    merged_name: Mapping[int, str],
    used: set[str],
) -> dict[str, Any] | None:
    tie = parasitics.get("substrate_dc_tie") or {}
    if not any(entry["net"] == substrate for entry in tie.get("nets", [])):
        return None
    clusters = [entry["net_id"] for entry in curated_nets if entry["name"] == substrate]
    matches = {m["cluster_id"]: m["runset"] for m in matched}
    cluster = clusters[0] if len(clusters) == 1 else None
    runset = matches.get(cluster)
    return {
        "curated": substrate,
        "runset": runset,
        "node": merged_name[cluster]
        if cluster is not None and runset is not None
        else fresh_name(substrate, used),
        "tie_resistance_ohm": tie["resistance_ohm"],
    }


def merge_parasitics(
    netlist_path: str,
    *,
    top: str,
    all_runset_nets: Sequence[str],
    curated_nets: Sequence[Mapping[str, Any]],
    substrate: str,
    parasitics: Mapping[str, Any],
    deck_name: str | None,
    report_block: dict[str, Any],
    renames: dict[str, str] | None = None,
    coefficient_file: str | None = None,
    runset_devices: Sequence[Mapping[str, Any]] | None = None,
    runset_nets: Sequence[Mapping[str, Any]] | None = None,
    curated_devices: Sequence[Mapping[str, Any]] | None = None,
    unmapped_net_resistance: str = SHIELDING,
) -> int:
    """Attach the per-cluster lumped network to the selected runset circuit.

    ``deck_name`` names the curated deck the cards came from, or is ``None``
    when a ``--parasitics-file`` (``coefficient_file``, its name) supplied
    the coefficients and the layers on its own.

    With the two reports' ``devices[]`` and the runset's ``nets[]`` (names
    as the merged netlist spells them), a matched net's series R is written
    over the device terminals the terminal join maps
    (:mod:`klayout_tools.pex_merged_terminals`, issue #11528): the net is
    the hub, every mapped terminal moves to its own leg node with a series
    resistor to it, and the capacitors stay on the hub exactly once. Without
    them -- or for a net nothing mapped -- ``unmapped_net_resistance`` picks
    the form (issue #12071): ``shielding`` runs the R from the node holding
    every terminal to a fresh hub and ``report_block["shielding_resistance_nets"]``
    names the node if a capacitor was written behind it; ``unwritten`` writes
    no R and leaves the capacitors on the node itself. The report says which,
    per net."""
    if unmapped_net_resistance not in (SHIELDING, UNWRITTEN):
        raise ValueError(
            f"unmapped_net_resistance must be '{SHIELDING}' or '{UNWRITTEN}', "
            f"not {unmapped_net_resistance!r}"
        )
    matched = report_block["matched"]
    if renames is None:
        renames = preferred_renames(matched, all_runset_nets)
    path = Path(netlist_path)
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    nodes = {m["cluster_id"]: renames.get(m["runset"], m["runset"]) for m in matched}
    # A fresh global return must not globalize an existing node in any circuit.
    used = {
        token.casefold()
        for line in lines
        if not line.lstrip().startswith("*")
        for token in line.split()
    }
    used.update(net.casefold() for net in (*all_runset_nets, *nodes.values()))
    # Instance names are apart from nodes and local to this subcircuit.
    start, end = circuit_bounds(lines, top) if matched else (0, 0)
    instances = instance_names(lines[start + 1 : end])
    ground = _substrate_return(
        substrate, curated_nets, parasitics, matched, nodes, used
    )
    cards: list[str] = []
    hubs: dict[int, str] = {}
    moves: dict[str, dict[int, str]] = {}
    wrote_ground_cap = False
    parasitic_nets = parasitics.get("nets") or []
    plan, devices = plan_resistance(
        lines,
        start,
        end,
        nodes,
        renames,
        report_block,
        parasitic_nets,
        runset_devices=runset_devices,
        runset_nets=runset_nets,
        curated_devices=curated_devices,
        curated_nets=curated_nets,
    )
    for entry in parasitic_nets:
        cluster = entry["net_id"]
        if cluster not in nodes:
            continue
        hub, wrote_cap = _attach_net(
            entry,
            nodes[cluster],
            plan.get(cluster),
            ground,
            devices,
            cards,
            moves,
            used,
            instances,
            unmapped=unmapped_net_resistance,
        )
        hubs[cluster] = hub
        wrote_ground_cap = wrote_ground_cap or wrote_cap
    for net in plan.values():
        net.hub = hubs[net.cluster_id]
    report_block["series_resistance"] = [net.report() for net in plan.values()]
    references = _substrate_references(
        curated_nets, parasitic_nets, substrate, nodes, hubs
    )
    coupled, omitted = _coupling_cards(
        parasitic_nets, hubs, nodes, instances, references
    )
    cards.extend(coupled)
    report_block["omitted_couplings"] = omitted
    report_block["shielding_resistance_nets"] = screening_nets(nodes, hubs, cards)
    global_node = None
    if ground and wrote_ground_cap:
        node = ground["node"]
        if ground["runset"] is None:
            global_node = node
        instance = fresh_name(f"R{node}_dctie", instances)
        cards.append(
            f"{instance} {node} 0 {_format_number(ground['tie_resistance_ohm'])}"
        )
        report_block["substrate_return"] = ground
    if cards or renames or "declared_ports" in report_block:
        rewrite_netlist(
            path,
            lines,
            top,
            renames,
            cards,
            global_node,
            attachment_source(deck_name, coefficient_file)
            + netlist_temperature_note(parasitics, ", "),
            report_block,
            moves=moves,
            devices=devices,
        )
    return sum(map(carries_value, cards))


def _attach_net(
    entry: Mapping[str, Any],
    node: str,
    net: NetResistance | None,
    ground: Mapping[str, Any] | None,
    devices: Mapping[str, Mapping[str, Any]],
    cards: list[str],
    moves: dict[str, dict[int, str]],
    used: set[str],
    instances: set[str],
    *,
    unmapped: str = SHIELDING,
) -> tuple[str, bool]:
    """Write one matched net's series R (over its mapped terminals, or as the
    form ``unmapped`` picks for a net nothing mapped) and its one ground
    capacitor; ``(hub, wrote C)``. A net the plan has no row for (no runset
    ``devices[]``) is a net nothing mapped."""
    resistance = float(entry["resistance_ohm"])
    if net is not None:
        hub = write_legs(
            net, node, devices, cards, moves, used, instances, unmapped=unmapped
        )
    elif resistance > 0.0 and unmapped != UNWRITTEN:
        hub = shielding_resistance(node, resistance, cards, used, instances)
    else:
        hub = node
    capacitance = float(entry["capacitance_ff"])
    if capacitance <= 0.0 or not ground:
        return hub, False
    instance = fresh_name(f"C{node}_plc", instances)
    cards.append(
        f"{instance} {hub} {ground['node']} {_format_number(capacitance * 1e-15)}"
    )
    return hub, True


def _adopt_written_names(report: dict[str, Any], renames: Mapping[str, str]) -> None:
    """Use the written node names in the report and body-bias verdict (#11088)."""
    from .extract_report_canonicalize import normalized_netlist_sha256

    for net in report["nets"]:
        net["name"] = renames.get(net["name"], net["name"])
    report["nets"].sort(key=lambda net: net["name"])
    for device in report["devices"]:
        device["nets"] = {
            terminal: None if net is None else renames.get(net, net)
            for terminal, net in device["nets"].items()
        }
    report["netlist_normalized_sha256"] = normalized_netlist_sha256(
        report["devices"], report["nets"]
    )


@contextmanager
def _staged_netlist(target: str) -> Iterator[Path]:
    """Publish the finished leg by atomic rename after the merge."""
    try:
        with tempfile.TemporaryDirectory(
            prefix=".klt-pex-", dir=Path(target).parent
        ) as work:
            staged = Path(work) / "extracted.spice"
            yield staged
            os.replace(staged, target)
    except OSError as exc:
        raise OutputPathError(
            f"cannot write merged netlist '{target}': {exc}", target
        ) from exc


def merged_runset_extract(
    *,
    layout_path: str,
    output: str | None,
    runset: Any,
    deck_name: str | None,
    options: PexExtractOptions,
) -> dict[str, Any]:
    """Attach the parasitic extraction to runset devices by geometric net
    correspondence. With no curated deck the coefficient file supplies the
    layer bindings as well as the coefficients (issue #11236).

    Return the runset report with the correspondence, model and final
    netlist hash. ``provenance.curated_deck`` pins the parasitic source;
    ``provenance.deck`` continues to identify the runset.
    Options requiring a richer parasitic model are refused by name here,
    from the same table as ``klt extract``, apart from the ``--critical-net*``
    selectors (issue #11075): those the curated leg honours, and the merged
    report carries their echo and warnings. ``options.unmapped_net_resistance``
    (issue #12071) picks the form a matched net with no mappable terminal
    takes -- the screening ``shielding`` branch by default, or no R with the
    capacitors on the net's own node -- and the report warns about every net
    left in the former. Correspondence binds curated ports to runset nodes.

    The three pin-promotion controls ``--top-cell-pins`` / ``--def-pins`` /
    ``--pin-source-cells`` (issue #9556) are refused too: a merged leg's top
    ports are the runset's own, or the ``--pins`` set
    :func:`~klayout_tools.pex_merged_pins.bind_declared_ports` binds by
    correspondence. A control applied to the curated side would change which
    curated nets are pins without changing the ports the leg declares, so
    accepting it would be the silent drop refusal exists to prevent."""
    from . import extract_runset
    from .extract_preflight import require_declared_set_for_rename
    from .parasitics_file import resolve_parasitics_file

    require_declared_set_for_rename(
        options.rename_declared_pins, options.declared_pins, None
    )
    extract_runset.refuse_unsupported(
        {
            "pdk_variant": options.pdk_variant,
            "pdk_root": options.pdk_root,
            "deck_options": options.deck_options,
            "tie_declared_pins": options.tie_declared_pins,
            "top_cell_pins_only": options.top_cell_pins_only,
            "def_pins": options.def_pins,
            "pin_source_cells": options.pin_source_cells,
            "distributed_rc": options.distributed_rc,
            "resistance_graph": options.resistance_graph,
            "resistance_graph_r_cut_ohm": options.resistance_graph_r_cut_ohm,
            "resistance_graph_caps": options.resistance_graph_caps,
            "parasitic_variants": options.parasitic_variants,
            "substrate_tie_ohms": options.substrate_tie_ohms,
            "mom_net": options.mom_rlc_net,
            "mom_rlc_resistance_ohm": options.mom_rlc_resistance_ohm,
            "mom_rlc_capacitance_ff": options.mom_rlc_capacitance_ff,
            "mom_rlc_inductance_nh": options.mom_rlc_inductance_nh,
        }
    )

    # The curated call below carries internal geometry probes a caller's
    # `probe:` selector must never resolve against.
    if refused := split_exact_net_selectors(options.critical_nets).probes:
        raise PexError(
            f"--critical-net 'probe:{refused[0]}' is not supported: `klt pex` takes "
            "no --probe. Name the net by its label; a net spelled "
            f"'probe:{refused[0]}' is --critical-net 'literal:probe:{refused[0]}'"
        )

    coefficient_file, file_deck = resolve_parasitics_file(
        options.parasitics_file,
        deck_name=deck_name,
        deck_options=None,
        label_layers=options.label_layers,
    )
    source = preflight_layout(
        layout_path,
        deck_name,
        top=options.top,
        label_layers=options.label_layers,
        deck=file_deck,
    )
    target, _ = resolve_netlist_target(layout_path, output, False)
    with _staged_netlist(target) as staged:
        lvsdb_out = str(staged.with_name("runset.lvsdb"))
        report = extract_runset.run_extract_klayout_runset(
            layout_path,
            deck_file=runset.deck_file,
            output=str(staged),
            top=options.top,
            deck_vars=runset.deck_vars,
            device_models=options.device_models,
            device_params=runset.device_params,
            runset_timeout_s=runset.runset_timeout,
            lvsdb_out=lvsdb_out,
        )
        ignored = (
            coefficient_file.correspondence_ignore_layers if coefficient_file else ()
        )
        probes, incomplete = build_probes(
            lvsdb_out,
            source.top_cell,
            metals=source.deck.metals,
            contact=source.deck.contact,
            poly=source.deck.poly,
            diffusion=source.deck.active,
            ignored=ignored,
            inductors=source.deck.inductors,
        )
        curated = run_extract(
            layout_path,
            deck_name,
            top=str(report["top"]),
            parasitics=True,
            probes=probes,
            label_layers=options.label_layers,
            declared_pins=options.declared_pins,
            rename_declared_pins=options.rename_declared_pins,
            critical_nets=options.critical_nets,
            critical_net_patterns=options.critical_net_patterns,
            critical_net_all=options.critical_net_all,
            critical_net_excludes=options.critical_net_excludes,
            no_netlist=True,
            parasitics_file=options.parasitics_file,
            resistance_temperature=options.resistance_temperature,
        )
        report["provenance"]["curated_deck"] = curated["provenance"]["deck"]

        parasitics = curated.get("parasitics") or {}
        corr = correspondence(
            report["nets"],
            curated.get("probes") or [],
            parasitics.get("nets") or [],
            incomplete,
            substrate_taps=substrate_taps(deck_name, report),
        )
        corr["deck"] = deck_name
        if ignored:
            corr["correspondence_ignore_layers"] = [
                format_layer(pair) for pair in ignored
            ]
        report["warnings"].extend(coincidence_warnings(corr["incomplete_geometry"]))
        if "runset_node_renames" in report:
            corr["runset_node_renames"] = report.pop("runset_node_renames")
        runset_nets = [entry["name"] for entry in report["nets"]]
        renames = preferred_renames(corr["matched"], runset_nets)
        if options.declared_pins is not None:
            report["rename_declared_pins"] = curated["rename_declared_pins"]
            renames = bind_declared_ports(
                staged,
                options.declared_pins,
                curated["nets"],
                corr,
                report,
                runset_nets,
                source,
                curated.get("probes") or [],
            )
        else:
            _adopt_written_names(report, renames)
        corr["attached_card_count"] = merge_parasitics(
            str(staged),
            top=str(report["top"]),
            curated_nets=curated["nets"],
            substrate=source.deck.substrate_net,
            all_runset_nets=runset_nets,
            parasitics=parasitics,
            deck_name=deck_name,
            report_block=corr,
            renames=renames,
            coefficient_file=(
                coefficient_file.comment_name if coefficient_file is not None else None
            ),
            runset_devices=report["devices"],
            runset_nets=report["nets"],
            curated_devices=curated["devices"],
            unmapped_net_resistance=SHIELDING
            if options.unmapped_net_resistance is None
            else options.unmapped_net_resistance,
        )
        report["label_layers"] = curated["label_layers"]
        report["net_correspondence"] = corr
        carry_shielding_resistance_warning(report)
        # The curated integrity rows describe its own star over curated
        # devices; this writer emits the matched clusters' network over the
        # runset devices, and its model text says what it wrote (issue #11528).
        model = parasitics.get("model")
        report["parasitics"] = {
            "model": (
                {**model, "resistance": MERGED_MODEL_RESISTANCE}
                if isinstance(model, Mapping)
                else model
            )
        }
        for key in ("coefficient_file", "resistance_temperature"):
            if key in parasitics:
                report["parasitics"][key] = parasitics[key]
        carry_critical_net_selectors(report, parasitics, curated["warnings"])
        report["netlist_sha256"] = sha256_file(str(staged))
        report["netlist_path"] = target
    return report
