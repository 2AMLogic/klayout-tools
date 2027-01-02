"""Compare routed DEF terminal groups with conductor islands in the final GDS."""

from __future__ import annotations

import contextlib
import functools
import os
import time
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from klayout_tools._bounded_call import (
    CAN_LIMIT,
    Note,
    TimeLimitExceeded,
    call_with_time_limit,
)
from klayout_tools._c_stdout import read_layout
from klayout_tools._layout import region
from klayout_tools.decks import (
    ExtractionDeck,
    UnknownExtractionDeckError,
    get_extraction_deck,
)
from klayout_tools.extract_abstract import indexed_pin_candidate_points
from klayout_tools.extract_spef import DefName, DefNetConnections, def_net_instance_pins
from klayout_tools.lef_header import read_lef_header
from klayout_tools.place_and_route_macro_pin_connectivity import (
    macro_pins,
    unresolved_reason,
)
from klayout_tools.place_and_route_post_route import (
    post_route_fork,
    post_route_note,
    post_route_step,
)
from klayout_tools.place_and_route_reports import (
    build_congestion,
    detailed_route_convergence,
    parse_placement_routability,
)

if TYPE_CHECKING:
    import klayout.db as kdb

Terminal = tuple[str | None, str]

#: Wall-clock limit of the audit, in seconds, when ``request.pin_audit_timeout_s``
#: is omitted (issue #11743). A 607k-polygon routed stream with 199k terminals
#: audits in 3 to 10 minutes on a shared 16-vCPU host.
DEFAULT_TIME_LIMIT_S = 3600.0

#: What the audit does before it has a graph to probe, and after.
_EXTRACTING = "reading and extracting the merged GDS"
_PROBING = "probing net terminals"


def _stream_pin_points(
    layout: kdb.Layout, cell: kdb.Cell, deck: ExtractionDeck
) -> dict[str, list[tuple[kdb.Point, int]]]:
    """Only a unique labeled conductor in the master proves physical access."""
    clusters: dict[str, set[int]] = {}
    pins = indexed_pin_candidate_points(layout, cell, deck, clusters)
    # Keep conflicting labels distinct from a missing label. The LEF
    # fallback must never override evidence of multiple master conductors.
    return {
        name: points if len(clusters[name]) == 1 else []
        for name, points in pins.items()
    }


class _Stream:
    """A flat electrical graph for wires and vias, indexed by physical terminals."""

    def __init__(
        self,
        path: str,
        top_name: str,
        deck: ExtractionDeck,
        macros: Sequence[dict[str, Any]] = (),
        layer_map_path: str | None = None,
        lefs: Sequence[str] = (),
    ):
        import klayout.db as kdb

        self.layout = kdb.Layout()
        read_layout(self.layout, path)
        top = self.layout.cell(top_name)
        if top is None:
            raise ValueError(f"top cell {top_name} is absent from the stream")
        if len(deck.vias) != len(deck.metals) - 1 or len(deck.metal_labels) > len(
            deck.metals
        ):
            raise ValueError(
                "deck needs one via per adjacent metal pair and matching label layers"
            )
        self.deck = deck
        self.top = top
        self.macros = macro_pins(self.layout, deck, macros, layer_map_path, lefs)
        self.graph = kdb.LayoutToNetlist(top.name, self.layout.dbu)
        self.metals = [region(self.layout, top, layer) for layer in deck.metals]
        for index, metal in enumerate(self.metals):
            self.graph.register(metal, f"metal{index}")
            self.graph.connect(metal)
        for index, layer in enumerate(deck.vias):
            via = region(self.layout, top, layer)
            self.graph.connect(via)
            self.graph.connect(self.metals[index], via)
            self.graph.connect(via, self.metals[index + 1])
        self.graph.extract_netlist()
        self.instances: dict[str, kdb.Instance | None] = {}
        for ref in top.each_inst():
            name = ref.property(1)  # instance identifier retained by the DEF/GDS merge
            if name is not None:
                self.instances[name] = ref if name not in self.instances else None
        self.masters: dict[str, dict[str, list[tuple[kdb.Point, int]]]] = {}
        self.ports: dict[str, list[tuple[kdb.Point, int]]] = defaultdict(list)
        for index, label_layer in enumerate(deck.metal_labels):
            label = self.layout.find_layer(*label_layer) if label_layer else None
            if label is not None:
                for text in kdb.Texts(top.shapes(label)).each():
                    self.ports[DefName(text.string)].append(
                        (kdb.Point(text.x, text.y), index)
                    )

    def terminal(self, inst: str | None, pin: str) -> set[int]:
        if inst is None:
            return self._probe(self.ports.get(pin, []), unique=True)
        ref = self.instances.get(inst)
        if ref is None or ref.is_regular_array():
            return set()
        cell = ref.cell
        if cell.name not in self.masters:
            self.masters[cell.name] = _stream_pin_points(self.layout, cell, self.deck)
        labeled = self.masters[cell.name].get(pin)
        if labeled is None:
            macro = self.macros.get(inst)
            if macro is None:
                return set()
            return self._probe(macro.points(self.top, ref, pin), unique=True)
        return self._probe(
            [(ref.cplx_trans * point, layer) for point, layer in labeled],
            unique=False,
        )

    def _probe(self, points: list[tuple[kdb.Point, int]], *, unique: bool) -> set[int]:
        islands = set()
        for point, layer in points:
            net = self.graph.probe_net(self.metals[layer], point)
            if net is not None:
                islands.add(net.cluster_id)
        # Only a proven internal master connection may bridge metal islands.
        # Neither repeated top text nor a shared LEF pin proves one.
        return set() if unique and len(islands) != 1 else islands


def _components(access: dict[Terminal, set[int]]) -> list[list[Terminal]]:
    """Union all metal islands reachable through each proven physical pin."""
    parent: dict[int, int] = {}

    def root(i: int) -> int:
        while i != parent.setdefault(i, i):
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for islands in access.values():
        head, *others = islands
        for other in others:
            parent[root(other)] = root(head)
    groups: dict[int, list[Terminal]] = defaultdict(list)
    for term, islands in access.items():
        groups[root(next(iter(islands)))].append(term)
    return sorted(groups.values(), key=lambda group: -len(group))


def _pin(term: Terminal) -> dict[str, str]:
    inst, pin = term
    return {"instance": inst, "pin": pin} if inst is not None else {"port": pin}


def _open_net(name: str, groups: list[list[Terminal]], drivers: set[Terminal]) -> dict:
    # With no identifiable driver, report all equally plausible islands.
    anchors = [group for group in groups if drivers.intersection(group)]
    anchor = anchors[0] if len(anchors) == 1 else None
    if not anchors and len(groups[0]) > len(groups[1]):
        anchor = groups[0]
    return {
        "net": name,
        "affected_pins": [
            _pin(t)
            for group in groups
            if group is not anchor
            for t in group
            if t[0] is not None
        ],
        "islands": [[_pin(t) for t in group] for group in groups],
    }


def _measure(
    stream: _Stream, refs: DefNetConnections, outputs: set[tuple[str, str]]
) -> dict:
    opens, missing = [], []
    unresolved: list[str | None] = []
    checked = 0
    for name in sorted(refs.routed_signals):
        terminals: list[Terminal] = list(refs.get(name, ()))
        terminals.extend((None, pin) for pin in refs.port_pins.get(name, ()))
        if len(terminals) < 2:
            continue  # intentionally unused terminal, including tie-cell outputs
        access = {term: stream.terminal(*term) for term in terminals}
        absent = [term for term, islands in access.items() if not islands]
        if absent:
            unresolved += [
                macro.error_for(pin)
                for inst, pin in absent
                if (macro := stream.macros.get(inst or ""))
            ]
            missing.append({"net": name, "pins": [_pin(term) for term in absent]})
            continue
        checked += 1
        groups = _components(access)
        if len(groups) > 1:
            drivers = set()
            for inst, pin in terminals:
                ref = stream.instances.get(inst) if inst is not None else None
                if ref is not None and (ref.cell.name, pin) in outputs:
                    drivers.add((inst, pin))
            if not drivers:
                drivers = {term for term in terminals if term[0] is None}
            opens.append(_open_net(name, groups, drivers))
    result = {
        "status": "open" if opens else "checked",
        "checked_net_count": checked,
        "open_nets": opens,
    }
    if missing:
        result.update(
            status="unchecked",
            reason=unresolved_reason(unresolved)
            if unresolved
            else "No unambiguous stream conductor for intended terminals.",
            unresolved_nets=missing,
        )
    return result


@post_route_step("pin_connectivity_audit")  # issue #9493: names an unexpected failure
def audit_pin_connectivity(
    def_path: str,
    gds_path: str,
    top: str,
    deck_name: str | None,
    cell_lef: str,
    time_limit_s: float | None = None,
    io_lefs: tuple[str, ...] = (),
    macros: Sequence[dict[str, Any]] = (),
    layer_map_path: str | None = None,
    tech_lef: str | None = None,
) -> dict:
    """Return confirmed opens and evidence gaps separately, within
    ``time_limit_s`` seconds of wall time (issue #11743).

    The reading, the extraction and the probing all run in a child process,
    which is killed at the limit (:mod:`klayout_tools._bounded_call`); the
    audit is then ``"unchecked"`` with a ``reason`` and
    ``time_limit_exceeded: true``. Every result also carries ``elapsed_s``,
    ``time_limit_s`` (``null`` where no child can be forked, and so no limit
    applies) and the ``workload`` counts known when it ended.
    """
    limit = float(DEFAULT_TIME_LIMIT_S if time_limit_s is None else time_limit_s)
    # The file sizes are known at once, however early the limit is reached.
    workload: dict[str, int] = {}
    for key, path in (("def_bytes", def_path), ("gds_bytes", gds_path)):
        with contextlib.suppress(OSError):
            workload[key] = os.path.getsize(path)
    doing = _EXTRACTING

    def observe(progress: tuple[str, dict[str, int]]) -> None:
        nonlocal doing
        doing, counts = progress
        workload.update(counts)
        sizes = ", ".join(f"{name}={value}" for name, value in counts.items())
        post_route_note(f"{doing}: {sizes}")

    started = time.monotonic()
    audit = functools.partial(
        _audit,
        def_path,
        gds_path,
        top,
        deck_name,
        (cell_lef, *io_lefs),
        macros,
        layer_map_path,
        tech_lef,
    )
    try:
        check = call_with_time_limit(
            audit, limit, on_note=observe, fork_guard=post_route_fork
        )
    except TimeLimitExceeded:
        check = _unchecked(
            f"pin connectivity audit stopped at its {limit:g} s time limit while "
            f"{doing}; no net verdict was reached (raise "
            "request.pin_audit_timeout_s to let it finish)"
        )
        check["time_limit_exceeded"] = True
    check["elapsed_s"] = round(time.monotonic() - started, 3)
    check["time_limit_s"] = limit if CAN_LIMIT else None
    check["workload"] = workload
    return check


def _unchecked(reason: str) -> dict:
    return {
        "status": "unchecked",
        "reason": reason,
        "checked_net_count": 0,
        "open_nets": [],
    }


def _merge_lefs(
    def_path: str,
    tech_lef: str | None,
    cell_lefs: Sequence[str],
    macros: Sequence[dict[str, Any]],
) -> list[str]:
    """Reproduce the routed DEF reader's LEF search for the isolated pin reads.

    KLayout appends visible LEFs beside the DEF in directory order. Sorting
    them can change the last definition of a via. Keep distinct symlink names
    and count each path only on its first occurrence, as the reader does.
    """
    if not macros or tech_lef is None:
        return []
    patterns = os.environ.get(
        "KLAYOUT_LEF_FORMAT", "*.lef *.LEF *.lef.gz *.LEF.gz"
    ).split()
    files = [tech_lef, *cell_lefs, *(m["lef"] for m in macros)]
    files.extend(
        str(p)
        for p in Path(def_path).parent.iterdir()
        if not p.name.startswith(".")
        and any(p.match(pat) for pat in patterns)
        and p.is_file()
    )
    return list(dict.fromkeys(os.path.abspath(p) for p in files))


def _audit(
    def_path: str,
    gds_path: str,
    top: str,
    deck_name: str | None,
    cell_lefs: tuple[str, ...],
    macros: Sequence[dict[str, Any]],
    layer_map_path: str | None,
    tech_lef: str | None,
    note: Note,
) -> dict:
    """The audit itself, telling ``note`` what it does and how large it is.

    The ``except`` below is the only deliberate swallow in the post-route
    block: the failures it names become ``status: "unchecked"`` plus a
    ``reason`` in the report. Anything else raised here is a defect and
    escapes as a ``post-route step 'pin_connectivity_audit'`` error.
    """
    try:
        if deck_name is None:
            raise ValueError("no conductor extraction deck for this cell library")
        refs = def_net_instance_pins(def_path)
        if not refs.complete:
            raise ValueError("missing or incomplete routed DEF NETS section")
        size = {
            "routed_signal_net_count": len(refs.routed_signals),
            "terminal_count": sum(
                len(refs.get(net, ())) + len(refs.port_pins.get(net, ()))
                for net in refs.routed_signals
            ),
        }
        note((_EXTRACTING, size))
        stream = _Stream(
            gds_path,
            top,
            get_extraction_deck(deck_name),
            macros,
            layer_map_path,
            _merge_lefs(def_path, tech_lef, cell_lefs, macros),
        )
        outputs = {
            (macro["name"], pin["name"])
            for lef in cell_lefs
            for macro in read_lef_header(lef)["macros"]
            for pin in macro["pins"]
            if pin["direction"] == "OUTPUT"
        }
        outputs.update(
            (m.master, pin) for m in stream.macros.values() for pin in m.outputs
        )
        note((_PROBING, {"instance_count": len(stream.instances)}))
        check = _measure(stream, refs, outputs)
        check["def_wired_signal_net_count"] = refs.wired_signal_count
        return check
    except (OSError, RuntimeError, ValueError, UnknownExtractionDeckError) as exc:
        return _unchecked(str(exc))


def apply_pin_connectivity(stage: dict, check: dict) -> bool:
    """Attach the physical result and return whether a confirmed open exists."""
    congestion = stage.get("congestion")
    if congestion is None:
        # Stage receipts written before the congestion block was introduced.
        stage["congestion"] = congestion = build_congestion(
            global_route=None,
            completeness=None,
            placement=parse_placement_routability(""),
            detailed=detailed_route_convergence({}),
        )
    comp = congestion["completeness"]
    total, unrouted = comp["signal_net_count"], comp["unrouted_net_count"]
    # An abutted net has no routed wire in the DEF either (issue #10154).
    abutted = comp.get("abutted_net_count") or 0
    wired = check.get("def_wired_signal_net_count")
    if (
        wired is not None
        and total is not None
        and unrouted is not None
        and wired != total - unrouted - abutted
    ):
        check.update(
            status="unchecked",
            reason=(
                f"Routed DEF contains {wired} wired multi-terminal signal nets. "
                f"OpenDB counted {total - unrouted - abutted}."
            ),
        )
    comp["pin_connectivity"] = check
    reason_key = "completeness.partially_routed_net_count"
    if check["status"] == "unchecked":
        comp["partially_routed_net_count"] = None
        congestion["null_reasons"][reason_key] = check["reason"]
    else:
        comp["partially_routed_net_count"] = len(check["open_nets"])
        congestion["null_reasons"].pop(reason_key, None)
    return bool(check["open_nets"] or comp["unrouted_net_count"])
