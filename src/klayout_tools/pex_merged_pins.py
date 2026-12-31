"""Resolve the requested top ports of a merged runset PEX leg by net identity."""

from __future__ import annotations

import re
import textwrap
from collections import defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .pex_errors import PexError
from .pex_layer_roles import coincidence_cause
from .pex_net_correspondence import _is_anonymous, preferred_renames
from .pex_netlist_text import _logical_lines

if TYPE_CHECKING:
    from .extract_preflight import LayoutPreflight


def _unresolved(name: str, reason: str) -> PexError:
    return PexError(f"merged PEX pin {name!r}: {reason}", code="merged_pin_unresolved")


def _missing_reason(
    name: str,
    curated_nets: Sequence[Mapping[str, Any]],
    source: LayoutPreflight,
) -> str:
    """Explain why the curated label data could not identify a declared pin."""
    import klayout.db as kdb

    from .extract_finfet import is_finfet_deck

    if is_finfet_deck(source.deck):
        return (
            "cannot bind the declared port: label positions are unavailable "
            "from curated FinFET extraction"
        )
    reason = "missing from the promoted curated nets"
    if any(
        point["text"] == name
        for net in curated_nets
        for point in net["label_positions_um"]
    ):
        return reason  # The label was read, so its layer is not the problem.
    # The deck has any --label-layer overrides applied; a cleared role is None.
    deck, layout = source.deck, source.layout
    slots = {"well": deck.well_label, "poly": deck.poly_label}
    slots.update((f"metal{i}", layer) for i, layer in enumerate(deck.metal_labels))
    read = {role: layer for role, layer in slots.items() if layer is not None}
    listed = ", ".join(f"{role}={a}/{b}" for role, (a, b) in read.items())
    drawn = []
    for index in layout.layer_indexes():
        texts = source.top_cell.begin_shapes_rec(index)
        texts.shape_flags = kdb.Shapes.STexts
        while not texts.at_end():
            if texts.shape().text_string == name:
                drawn.append(index)
                break
            texts.next()
    read_indexes = {layout.find_layer(*layer) for layer in read.values()}
    unread = [index for index in drawn if index not in read_indexes]
    spelled = ", ".join(
        f"{info.layer}/{info.datatype}" if info.layer >= 0 else repr(info.name)
        for info in map(layout.get_info, unread or drawn)
    )
    reason += (
        f": no label {name!r} was found on a net. "
        f"Label layers read: {listed or 'none'}. "
    )
    if drawn and not unread:
        return reason + (
            f"The layout draws the text {name!r} on {spelled}, which is read, "
            "but it names no net there: check that it sits on that layer's "
            "conductor."
        )
    if unread:
        reason += f"The layout draws the text {name!r} on {spelled}, which is not read."
    else:
        reason += f"The layout draws no text {name!r} on any layer."
    return reason + (
        " Label the pin's conductor on a layer that is read, or pass "
        "--label-layer <role>=<layer>/<datatype> to read the layer its label is "
        "on; this replaces that role's label layer, it does not add one."
    )


_NO_PROBE = (
    "no unique runset correspondence: no probe reached this net from the runset "
    "side. The correspondence probes a runset net on its identified metal, its "
    "contact landings, or, when it has neither, its identified poly. This net's "
    "runset counterpart has no metal or contact landing, and either no "
    "identified poly outside the diffusion or none the curated deck reads as a "
    "conductor. Give the net a metal landing or a contact."
)

_FRAME_MISMATCH = (
    "no unique runset correspondence: the runset's saved geometry does not agree "
    "with the source layout's coordinates (coordinate_mismatch), so no pairing "
    "was made"
)


def _reaching_runset_clusters(
    probes: Sequence[Mapping[str, Any]],
) -> dict[int, set[int]]:
    """``{curated cluster: runset clusters whose probes reached it}``."""
    reached: dict[int, set[int]] = defaultdict(set)
    for result in probes:
        parts = str(result.get("name") or "").split("|")
        if result.get("found") and parts[0] in {"kltcorr", "kltmaybe"}:
            reached[result["cluster_id"]].add(int(parts[2]))
    return reached


def _unmatched_reason(
    runset_clusters: set[int],
    runset_names: Mapping[int, str],
    original_names: Mapping[int, str],
    incomplete: Sequence[Mapping[str, Any]],
) -> str:
    """Why a probed pin has no unique match, and every runset net whose probes
    reached its cluster: evidence to inspect, not a binding. Coincident source
    layers are named only for gaps on one of those nets."""
    cause = coincidence_cause(
        [
            gap
            for gap in incomplete
            if gap.get("coincident_layers")
            and gap["runset_cluster_id"] in runset_clusters
        ]
    )
    reason = "no unique runset correspondence"
    if cause:
        reason += f": {cause}"
    nets = []
    for name, cluster in sorted((runset_names[c], c) for c in runset_clusters):
        # This error replaces the report, and with it runset_node_renames.
        original = original_names.get(cluster, name)
        if original != name:
            name += f" ({original!r} in the runset database)"
        nets.append(name)
    return f"{reason}. Runset nets whose probes reached this pin: {', '.join(nets)}"


def _resolve_ports(
    declared: frozenset[str],
    curated_nets: Sequence[Mapping[str, Any]],
    corr: Mapping[str, Any],
    source: LayoutPreflight,
    probes: Sequence[Mapping[str, Any]],
    runset_names: Mapping[int, str],
) -> list[dict[str, Any]]:
    """Bind each drawn pin to one curated cluster and one matched runset net."""
    drawn: dict[str, list[int]] = defaultdict(list)
    for net in curated_nets:
        if net["pin_index"] is None:
            continue
        labels = {point["text"] for point in net["label_positions_um"]}
        for name in labels & declared:
            drawn[name].append(net["net_id"])

    matched = {m["cluster_id"]: m for m in corr["matched"]}
    original_names = {
        row["runset_cluster_id"]: row["original"]
        for row in corr.get("runset_node_renames", ())
    }
    reached = _reaching_runset_clusters(probes)
    ports: dict[int, dict[str, Any]] = {}
    for name in sorted(declared):
        ids = drawn[name]
        if not ids:
            raise _unresolved(name, _missing_reason(name, curated_nets, source))
        if len(ids) != 1 or ids[0] in ports:
            raise _unresolved(name, "ambiguous declared interface")
        if ids[0] not in matched:
            if ids[0] in reached:
                reason = _unmatched_reason(
                    reached[ids[0]],
                    runset_names,
                    original_names,
                    corr["incomplete_geometry"],
                )
                raise _unresolved(name, reason)
            mismatches = [
                gap
                for gap in corr["incomplete_geometry"]
                if gap["reason"] == "coordinate_mismatch"
            ]
            raise _unresolved(name, _FRAME_MISMATCH if mismatches else _NO_PROBE)
        match = matched[ids[0]]
        if "retained_tap" in match:
            _check_tap_port(name, match, original_names)
        ports[ids[0]] = {"declared": name, **match}
    return sorted(ports.values(), key=lambda p: p["curated"])


def _check_tap_port(
    name: str, match: Mapping[str, Any], original_names: Mapping[int, str]
) -> None:
    """A drawn label on the combined cluster must identify the TIE end."""

    def drawn(cluster: int, node: str) -> str:
        # Merged node renames preserve the pre-sanitization name. Otherwise
        # KLayout spells comma-joined labels with pipes and escapes a leading $.
        return original_names.get(cluster, node.replace("|", ",").removeprefix("\\"))

    rail = drawn(match["runset_cluster_id"], match["runset"])
    tap = match["retained_tap"]
    body = drawn(tap["body_cluster_id"], tap["body"])
    if name != rail or _is_anonymous(rail) or name in body.split(","):
        raise _unresolved(
            name, f"cannot identify this label uniquely on tap rail {rail!r}"
        )


def _port_renames(
    ports: Sequence[Mapping[str, Any]],
    renames: dict[str, str],
    runset_nets: Sequence[str],
    global_nodes: set[str],
) -> None:
    """Reserve the curated SPICE tokens without merging nodes or renaming a global."""
    owners: dict[str, set[str]] = defaultdict(set)
    for node in runset_nets:
        owners[renames.get(node, node).casefold()].add(node)
    for p in ports:
        before, target = p["runset"], p["curated"]
        key = target.casefold()
        if not re.fullmatch(
            r"(?:[A-Za-z0-9_]|\\\$)(?:[A-Za-z0-9_$|:/!@~+\[\]-]|\\x[0-9a-fA-F]{2})*",
            target,
        ):
            raise _unresolved(
                p["declared"], f"unsupported SPICE port spelling {target!r}"
            )
        if owners[key] - {before}:
            raise _unresolved(p["declared"], f"ambiguous SPICE node name {target!r}")
        if key != before.casefold() and ({before.casefold(), key} & global_nodes):
            raise _unresolved(p["declared"], "renaming would change a global node")
        owners[key].add(before)
        if before != target:
            renames[before] = target


def _record_ports(
    report: dict[str, Any], ports: list[dict[str, Any]], renames: dict[str, str]
) -> None:
    """Publish the interface and its effective SPICE names with the merged netlist."""
    from .extract_report_canonicalize import normalized_netlist_sha256

    positions = {p["runset_cluster_id"]: i for i, p in enumerate(ports)}
    for net in report["nets"]:
        net["name"] = renames.get(net["name"], net["name"])
        net["pin_index"] = positions.get(net["net_id"])
        net["pin"] = net["pin_index"] is not None
    report["nets"].sort(key=lambda n: n["name"])
    for device in report["devices"]:
        device["nets"] = {k: renames.get(v, v) for k, v in device["nets"].items()}
    report["pin_count"] = len(ports)
    report["netlist_normalized_sha256"] = normalized_netlist_sha256(
        report["devices"], report["nets"]
    )


def bind_declared_ports(
    path: Path,
    declared: frozenset[str],
    curated_nets: Sequence[Mapping[str, Any]],
    corr: dict[str, Any],
    report: dict[str, Any],
    runset_nets: Sequence[str],
    source: LayoutPreflight,
    probes: Sequence[Mapping[str, Any]] = (),
) -> dict[str, str]:
    """Validate top-port mappings before publishing any netlist bytes."""
    runset_names = {net["net_id"]: net["name"] for net in report["nets"]}
    ports = _resolve_ports(declared, curated_nets, corr, source, probes, runset_names)
    renames = preferred_renames(corr["matched"], runset_nets)
    global_nodes = {"0"}
    for line in _logical_lines(path.read_text(encoding="utf-8")):
        words = line.split()
        if words and words[0].upper() == ".GLOBAL":
            global_nodes.update(word.casefold() for word in words[1:])
    _port_renames(ports, renames, runset_nets, global_nodes)
    corr["declared_ports"] = ports
    _record_ports(report, ports, renames)
    return renames


def replace_port_header(
    lines: list[str], start: int, top: str, ports: Sequence[Mapping[str, Any]]
) -> None:
    """Replace only the top circuit's formal pins, preserving parameter defaults."""
    last = start + 1
    while last < len(lines) and lines[last].lstrip().startswith("+"):
        last += 1
    (header,) = _logical_lines("".join(lines[start:last]))
    match = re.search(r"(?:^|\s)(params:|[^\s=]+=)", header, re.IGNORECASE)
    params = header[match.start() :].strip() if match else ""
    tokens = " ".join(p["curated"] for p in ports)
    prefix = f".SUBCKT {top}"
    wrapped = textwrap.wrap(
        tokens,
        width=80,
        initial_indent=prefix + " ",
        subsequent_indent="+ ",
        break_long_words=False,
        break_on_hyphens=False,
    ) or [prefix]
    if params:
        wrapped.append("+ " + params)
    lines[start:last] = [line + "\n" for line in wrapped]
