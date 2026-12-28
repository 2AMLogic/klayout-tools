"""Attach lumped parasitics to the KLayout runset netlist by geometric
net correspondence (issue #6606).

:func:`merged_runset_extract` drives the whole route: the runset leg as the
parasitic-free one runs it, a second curated extraction **with** parasitics,
the join, the merge, and the report enrichment. ``klt pex`` runs it only for
``--deck`` or ``--parasitics-file`` (a lone file also supplies the layers,
issue #11236) under ``--engine klayout-runset``. The writer's
``omitted_couplings`` and ``substrate_return`` correspondence records feed a
declared run's ``digital_in_place.boundary_paths`` (issue #11089,
:func:`klayout_tools.pex_boundary_paths.merged_boundary_paths`), so they
describe the cards written here and nothing else.

Under the runset engine, the merged route honours the critical-net selectors
on the parasitic side (issue #11075). Selected lateral coupling pairs reach
the matched hubs through the same correspondence as vertical pairs.
"""

from __future__ import annotations

import os
import re
import tempfile
from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from ._provenance import sha256_file
from .extract import run_extract
from .extract_netlist_target import OutputPathError, resolve_netlist_target
from .extract_netselect import split_exact_net_selectors
from .extract_preflight import preflight_layout
from .pex_errors import PexError
from .pex_merged_names import fresh_name, instance_names
from .pex_merged_pins import bind_declared_ports, replace_port_header
from .pex_net_correspondence import (
    build_probes,
    correspondence,
    preferred_renames,
)
from .pex_runset import PexExtractOptions, carry_critical_net_selectors

#: The leg header line the merged writer replaces when it attaches cards.
_HEADER_NO_PARASITICS = (
    "* no parasitics: this engine extracts devices and connectivity only\n"
)


def _format_number(value: float) -> str:
    """SPICE number formatting in the curated writer's own style
    (``0.055``, ``8.738e-17``)."""
    return f"{value:.6g}"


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


def _coupling_cards(
    parasitic_nets: Sequence[Mapping[str, Any]],
    hubs: Mapping[int, str],
    nodes: Mapping[int, str],
    instances: set[str],
) -> tuple[list[str], list[dict[str, Any]]]:
    """Coupling rows name labels only. Both ends must resolve uniquely across
    the full curated report, including islands outside the matched set."""
    ids: dict[str, list[int]] = defaultdict(list)
    pairs: dict[tuple[str, str], float] = {}
    for entry in parasitic_nets:
        name = entry["net"]
        ids[name].append(entry["net_id"])
        for other in entry.get("coupled", []):
            a, b = sorted((name, other["net"]))
            pairs[a, b] = float(other["capacitance_ff"])

    cards = []
    omitted = []
    for (a, b), capacitance in sorted(pairs.items()):
        if len(ids[a]) != 1 or len(ids[b]) != 1:
            reason = "ambiguous_label"
        elif ids[a][0] not in hubs or ids[b][0] not in hubs:
            reason = "unmatched_endpoint"
        else:
            i, j = ids[a][0], ids[b][0]
            # Joined node names can repeat: (A, B_C) and (A_B, C).
            instance = fresh_name(f"C{nodes[i]}_{nodes[j]}_plcc", instances)
            cards.append(
                f"{instance} {hubs[i]} {hubs[j]} {_format_number(capacitance * 1e-15)}"
            )
            continue
        omitted.append({"curated_nets": [a, b], "reason": reason})
    return cards, omitted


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
) -> int:
    """Attach the per-cluster lumped network to the selected runset circuit.

    ``deck_name`` names the curated deck the cards came from, or is ``None``
    when a ``--parasitics-file`` (``coefficient_file``, its name) supplied
    the coefficients and the layers on its own."""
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
    start, end = _circuit_bounds(lines, top) if matched else (0, 0)
    instances = instance_names(lines[start + 1 : end])
    ground = _substrate_return(
        substrate, curated_nets, parasitics, matched, nodes, used
    )
    cards: list[str] = []
    hubs: dict[int, str] = {}
    wrote_ground_cap = False
    parasitic_nets = parasitics.get("nets") or []
    for entry in parasitic_nets:
        cluster = entry["net_id"]
        if cluster not in nodes:
            continue
        node = nodes[cluster]
        hub = node
        resistance = float(entry["resistance_ohm"])
        capacitance = float(entry["capacitance_ff"])
        if resistance > 0.0:
            hub = fresh_name(f"{node}__kltph", used)
            instance = fresh_name(f"R{node}_plr", instances)
            cards.append(f"{instance} {node} {hub} {_format_number(resistance)}")
        hubs[cluster] = hub
        if capacitance > 0.0 and ground:
            wrote_ground_cap = True
            instance = fresh_name(f"C{node}_plc", instances)
            cards.append(
                f"{instance} {hub} {ground['node']} "
                f"{_format_number(capacitance * 1e-15)}"
            )
    coupled, omitted = _coupling_cards(parasitic_nets, hubs, nodes, instances)
    cards.extend(coupled)
    report_block["omitted_couplings"] = omitted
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
        _rewrite_netlist(
            path,
            lines,
            top,
            renames,
            cards,
            global_node,
            _attachment_source(deck_name, coefficient_file),
            report_block,
        )
    return len(cards)


def _attachment_source(deck_name: str | None, coefficient_file: str | None) -> str:
    """How the netlist header names what the parasitic cards came from."""
    if coefficient_file is None:
        return f"curated deck '{deck_name}'"
    if deck_name is None:
        return f"parasitics coefficient file '{coefficient_file}'"
    return f"curated deck '{deck_name}' with coefficients from '{coefficient_file}'"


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


def _circuit_bounds(lines: Sequence[str], top: str) -> tuple[int, int]:
    start = None
    for i, line in enumerate(lines):
        words = line.split()
        if not words:
            continue
        if words[0].upper() == ".SUBCKT":
            if start is not None:
                break
            if len(words) > 1 and words[1].casefold() == top.casefold():
                start = i
        elif words[0].upper() == ".ENDS" and start is not None:
            return start, i
    raise PexError(f"merged leg: missing complete .SUBCKT block for '{top}'")


def _rename_nodes(card: str, renames: Mapping[str, str]) -> str:
    """Rewrite node tokens on a KLayout header or device card, across continuations."""
    tokens = [m for m in re.finditer(r"\S+", card) if m[0] != "+"]
    if not tokens or tokens[0][0].startswith("*"):
        return card
    start = 1
    end = next((i for i, token in enumerate(tokens) if "=" in token[0]), len(tokens))
    if tokens[0][0].upper() == ".SUBCKT":
        start = 2  # skip the circuit name
    elif tokens[0][0][0].upper() == "X":
        end -= 1  # the final positional argument is the called circuit
    elif tokens[0][0].startswith("."):
        return card
    chunks: list[str] = []
    offset = 0
    for token in tokens[start:end]:
        chunks.extend((card[offset : token.start()], renames.get(token[0], token[0])))
        offset = token.end()
    return "".join(chunks) + card[offset:]


def _rewrite_netlist(
    path: Path,
    lines: list[str],
    top: str,
    renames: Mapping[str, str],
    cards: Sequence[str],
    global_node: str | None,
    source: str,
    report: Mapping[str, Any],
) -> None:
    """Preserve other circuits byte-for-byte and insert cards at this circuit's end."""
    start, end = _circuit_bounds(lines, top)
    i = start
    while i < end:
        following = i + 1
        while following < end and lines[following].lstrip().startswith("+"):
            following += 1
        lines[i:following] = _rename_nodes(
            "".join(lines[i:following]), renames
        ).splitlines(keepends=True)
        i = following
    lines[end:end] = [f"{card}\n" for card in cards]
    if "declared_ports" in report:
        replace_port_header(lines, start, top, report["declared_ports"])
    if global_node:
        lines.insert(start, f".GLOBAL {global_node}\n")
    if cards:
        header = (
            f"* parasitics attached from {source} via "
            f"geometric net correspondence (issue #6606): {len(report['matched'])} "
            f"net(s) matched, {len(report['unmatched_runset_nets'])} unmatched "
            "runset net(s), "
            f"{len(report['disagreements'])} disagreement(s) -- see the report's "
            "extraction.net_correspondence\n"
        )
        if _HEADER_NO_PARASITICS in lines:
            lines[lines.index(_HEADER_NO_PARASITICS)] = header
        else:
            lines.insert(0, header)
    path.write_text("".join(lines), encoding="utf-8")


# --------------------------------------------------------------------------- #
# The merged-route driver
# --------------------------------------------------------------------------- #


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
    report carries their echo and warnings. The curated leg selects port
    names and the geometric correspondence binds their physical clusters to
    runset nodes.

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
        probes, incomplete = build_probes(
            lvsdb_out,
            source.top_cell,
            metals=source.deck.metals,
            contact=source.deck.contact,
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
        )
        report["provenance"]["curated_deck"] = curated["provenance"]["deck"]

        parasitics = curated.get("parasitics") or {}
        corr = correspondence(
            report["nets"],
            curated.get("probes") or [],
            parasitics.get("nets") or [],
            incomplete,
        )
        corr["deck"] = deck_name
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
        )
        report["label_layers"] = curated["label_layers"]
        report["net_correspondence"] = corr
        # The curated integrity rows describe its own star, while this writer
        # emits a lumped network over just the matched clusters.
        report["parasitics"] = {"model": parasitics.get("model")}
        if "coefficient_file" in parasitics:
            report["parasitics"]["coefficient_file"] = parasitics["coefficient_file"]
        carry_critical_net_selectors(report, parasitics, curated["warnings"])
        report["netlist_sha256"] = sha256_file(str(staged))
        report["netlist_path"] = target
    return report
