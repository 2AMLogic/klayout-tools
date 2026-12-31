"""``klt chip ring``: the pad ring of a chip, from a die description and a chip
request (issue #11568, Epic #11333 Phase 2b; contract:
``docs/design/chip-assembly.md`` sections 3, 4 and 6.2).

:func:`run_ring` loads and pins the three documents, gives every pad slot a
cell (:mod:`.chip_assign`), places the ring (:mod:`.chip_place`), breaks and
names its rails (:mod:`.chip_rails`), writes the GDS, DEF, Verilog and SPICE,
and verifies the written metal (:mod:`.chip_ring_gds`). A claim the documents
contradict ends the stage with ``status: "fail"``; nothing is written for a
ring that cannot be placed. What stops the stage before a verdict exists is a
:class:`~.chip_model.ChipError` (or the loader's ``IoLibraryError``).
"""

from __future__ import annotations

import os
from typing import Any

from ._digest import content_hash
from ._paths import load_request_json
from ._provenance import INPUT_ROLE_SOURCE, build_provenance
from .chip_assign import Pad, assign
from .chip_check import CHIP_SCHEMA_VERSION, resolve_document
from .chip_companion import bond_pads, placement_findings, seam_findings
from .chip_def import Component, DefPin, render_def
from .chip_die import Die, load_die
from .chip_model import ChipError, placed_box, to_nm, um
from .chip_netlist import Ring, ring_netlist, spice, verilog
from .chip_place import Item, fill_ring, ring_frame
from .chip_rails import RailNets, break_gaps, rail_nets, supply_groups
from .chip_request import geometry_findings, validate_request
from .chip_ring_gds import rail_stripes, ring_findings, write_ring_gds
from .env_provenance_repo import repo_relative_path
from .io_library import load_io_library, resolve_views
from .io_library_description import finding
from .io_library_stream import conductor_model

STAGE = "ring"

#: The file the stage writes under its output directory.
REPORT_FILE_NAME = "ring.json"


class _Stop(Exception):
    """Findings that end the stage before the next step."""


def _check(findings: list, new: list) -> None:
    findings += new
    if any(f["severity"] == "error" for f in findings):
        raise _Stop


def _input(path: str, role: str) -> dict[str, Any]:
    located = repo_relative_path(path)
    return {
        "role": role,
        "path": located["path"],
        "scope": located["scope"],
        "name": os.path.basename(path),
        "content_hash": content_hash(path),
    }


class _Run:
    """One invocation's state: what was read, what was found, what was built."""

    def __init__(self, request_path: str, out_dir: str, pdk: tuple):
        self.request_path = request_path
        self.base = os.path.dirname(os.path.abspath(request_path))
        self.out_dir = out_dir
        self.pdk_variant, self.pdk_root = pdk
        self.inputs: list[dict[str, Any]] = []
        self.input_paths: list[str] = []
        self.outputs: list[dict[str, Any]] = []
        self.findings: list[dict[str, Any]] = []
        self.result: dict[str, Any] = {}
        self.name = ""
        self.pdk: dict[str, Any] | None = None
        #: Companion cell name -> its stream, for a library with split pads.
        self.companions: dict[str, str] = {}

    def read(self, path: str, role: str) -> None:
        self.inputs.append(_input(path, role))
        self.input_paths.append(path)

    def pinned(self, entry: dict, role: str, path: str) -> Any:
        if not os.path.isfile(path):
            raise ChipError(f"request.{role}: file not found: {entry['path']}")
        self.read(path, role)
        declared, actual = entry.get("content_hash"), content_hash(path)
        if declared is not None and declared != actual:
            _check(
                self.findings,
                [
                    finding(
                        "chip.input_hash_mismatch",
                        f"request.{role}.content_hash does not match {entry['path']}"
                        f" ({declared} declared, {actual} read)",
                    )
                ],
            )
        return load_request_json(path, ChipError)

    def documents(self) -> tuple[dict, Die, dict, str, str]:
        """``(request, die, description, description path, description dir)``."""
        data = load_request_json(self.request_path, ChipError)
        self.read(self.request_path, "request")
        if isinstance(data, dict) and isinstance(data.get("name"), str):
            self.name = data["name"]
        # Geometry is refused before any other file is opened.
        _check(self.findings, geometry_findings(data))
        request = validate_request(data)
        die_path = os.path.join(self.base, request["die"]["path"])
        die, problems = load_die(self.pinned(request["die"], "die", die_path))
        _check(self.findings, problems)
        named = request["io_library"]["path"]
        local = os.path.join(self.base, named)
        path = local if os.path.isfile(local) else resolve_document(named)
        description = self.pinned(request["io_library"], "io_library", path)
        return request, die, description, path, os.path.dirname(os.path.abspath(path))

    def library(self, request: dict, description: Any, path: str, base: str) -> tuple:
        """``(library report, views)`` of the loaded and verified library."""
        block = request.get("pdk") or {}
        variant = self.pdk_variant or block.get("variant")
        root = self.pdk_root or block.get("root")
        loaded = load_io_library(
            description,
            base_dir=base,
            pdk_variant=variant,
            pdk_root=root,
            description_path=path,
        )
        self.pdk = loaded["pdk"]
        self.companions = loaded["companions"]
        # The loader's first input is the description, already recorded.
        self.inputs += loaded["inputs"][1:]
        self.input_paths += loaded["input_paths"]
        _check(self.findings, loaded["findings"])
        views = resolve_views(
            description, base_dir=base, pdk_variant=variant, pdk_root=root
        )
        return loaded["io_library"], views

    def target(self, name: str) -> str:
        """The output path of ``name``, never one of the files read."""
        path = os.path.join(self.out_dir, name)
        for source in self.input_paths:
            if os.path.exists(path) and os.path.exists(source):
                if os.path.samefile(path, source):
                    raise ChipError(
                        f"refusing to write {path}: it is an input of this run; "
                        "choose another --output directory"
                    )
        return path

    def wrote(self, kind: str, path: str) -> None:
        self.outputs.append(
            {
                "kind": kind,
                "path": os.path.basename(path),
                "content_hash": content_hash(path),
            }
        )


def _corner_cell(cells: dict) -> dict:
    corners = [c for c in cells.values() if c["role"] == "corner"]
    if len(corners) != 1:
        raise ChipError(
            f"the ring needs exactly one corner cell; the library has {len(corners)}"
        )
    return corners[0]


def _place(run: _Run, request: dict, die: Die, library: dict) -> tuple:
    """``(frame, items, pads, rails, netlist)`` of the ring."""
    cells = {cell["name"]: cell for cell in library["cells"]}
    policy = library.get("filler_policy")
    if not policy:
        raise ChipError("the I/O library description names no filler_policy")
    assignment = assign(die, request, library)
    _check(run.findings, assignment.findings)
    pads = assignment.pads
    frame, problems = ring_frame(die, pads, cells, _corner_cell(cells))
    _check(run.findings, problems)
    slots = [item.name for item in frame.fixed if item.kind == "pad"]
    domains = [d["name"] for d in request["power_domains"]]
    labels, problems = supply_groups(slots, pads, cells, domains)
    _check(run.findings, problems)
    breaks = break_gaps(frame, labels)
    if breaks and not any(c["role"] == "breaker" for c in cells.values()):
        _check(
            run.findings,
            [
                finding(
                    "chip.breaker_missing",
                    f"the power domains need {len(breaks)} rail break(s) and the "
                    "library has no breaker cell",
                )
            ],
        )
    items, problems = fill_ring(frame, cells, policy["order"], breaks)
    _check(run.findings, problems)
    rails, problems = rail_nets(items, cells, pads, request, library["rail_roles"])
    _check(run.findings, problems)
    netlist, problems = ring_netlist(items, cells, pads, rails)
    _check(run.findings, problems)
    return frame, items, pads, rails, netlist


def _access(item: Item, box_um: list) -> tuple:
    """A cell-frame box of ``item``'s cell in die nanometres."""
    x0, y0, x1, y1 = (to_nm(v, item.cell) for v in box_um)
    return placed_box((x0, y0, x1, y1), item.size, item.orientation, item.origin)


def _centre(box: tuple) -> list[float]:
    return [um(box[0] + box[2]) / 2, um(box[1] + box[3]) / 2]


def _pins(items: list[Item], cells: dict, netlist: Ring) -> list[DefPin]:
    """One DEF pin per pad slot (its bond landing) and per core terminal."""
    pins = []
    for item in items:
        if item.kind != "pad":
            continue
        cell, nets = cells[item.cell], netlist.terminals[item.name]
        facts = {p["name"]: p for p in cell["pins"]}

        def pin(name, terminal, layer, box_um, item=item, nets=nets, facts=facts):
            net = nets[terminal]
            _, use = netlist.ports.get(net, ("INOUT", facts[terminal]["use"]))
            return DefPin(
                name or net,
                net,
                facts[terminal]["direction"] or "INOUT",
                use or "SIGNAL",
                layer,
                _access(item, box_um),
            )

        pins.append(
            pin(None, cell["pad_terminal"], cell["bond_layer"], cell["bond_landing_um"])
        )
        for core in cell.get("core_terminals", ()):
            name = f"{item.name}_{core['name']}"
            pins.append(pin(name, core["name"], core["layer"], core["access_um"]))
    return pins


def _companion_row(item: Item, companion: dict) -> dict[str, Any]:
    """Where a split pad's companion cell stands in the die."""
    at = _access(item, companion["position_um"] * 2)
    return {
        "cell": companion["cell"],
        "orientation": item.orientation,
        "position_um": [um(at[0]), um(at[1])],
    }


def _pad_row(item: Item, pad: Pad, cell: dict, netlist: Ring) -> dict[str, Any]:
    centre = cell["bond_center_um"]
    bond = _access(item, [*centre, *centre])
    terminals = []
    for core in cell.get("core_terminals", ()):
        x, y = _centre(_access(item, core["access_um"]))
        terminals.append({"name": core["name"], "layer": core["layer"], "x": x, "y": y})
    split = cell.get("bond_companion")
    extra = {"bond_companion": _companion_row(item, split)} if split else {}
    return {
        **extra,
        "slot": item.name,
        "cell": item.cell,
        "orientation": item.orientation,
        "origin_um": [um(v) for v in item.origin],
        "pad_center_um": [um(bond[0]), um(bond[1])],
        "core_terminals": terminals,
        "net": netlist.terminals[item.name][cell["pad_terminal"]],
        "io_type": pad.io_type,
        "domain": pad.domain,
    }


def _stage_result(
    items: list[Item], cells: dict, pads: dict, rails: RailNets, netlist: Ring
) -> dict[str, Any]:
    fillers: dict[str, int] = {}
    breaks = []
    previous = None
    # The ring starts at a corner, so a breaker always has a neighbour before it.
    for item in items:
        if item.kind == "filler":
            fillers[item.cell] = fillers.get(item.cell, 0) + 1
        elif item.kind == "breaker":
            breaks.append({"after_slot": previous, "cell": item.cell})
        else:
            previous = item.name
    return {
        "pads": [
            _pad_row(item, pads[item.name], cells[item.cell], netlist)
            for item in items
            if item.kind == "pad"
        ],
        "corners": [
            {
                "slot": item.name,
                "cell": item.cell,
                "orientation": item.orientation,
                "origin_um": [um(v) for v in item.origin],
            }
            for item in items
            if item.kind == "corner"
        ],
        "fillers": [{"cell": c, "count": n} for c, n in sorted(fillers.items())],
        "breaks": breaks,
        "rail_segments": rails.segments,
    }


def _write_text(path: str, content: str) -> None:
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(content)


def _build(run: _Run, request: dict, die: Die, library: dict, views: Any) -> None:
    frame, items, pads, rails, netlist = _place(run, request, die, library)
    cells = {cell["name"]: cell for cell in library["cells"]}
    top = f"{run.name}_padring"
    stripe_cell = library["filler_policy"]["order"][0]
    stripes = rail_stripes(views.lef_paths, stripe_cell, list(library["rail_roles"]))
    if views.pdk is None:
        raise ChipError(
            "checking the ring's rails needs the PDK's conductor model; set "
            "pdk.variant or pass --pdk"
        )
    layers = conductor_model(views.pdk).by_name()
    bonds = bond_pads(items, cells)
    _check(run.findings, placement_findings(die.outline, items, bonds))
    os.makedirs(run.out_dir, exist_ok=True)
    paths = {
        "gds": run.target(f"{top}.gds"),
        "def": run.target(f"{run.name}.def"),
        "verilog": run.target(f"{top}.v"),
        "spice": run.target(f"{top}.spice"),
    }
    write_ring_gds(views.gds_path, top, items, paths["gds"], bonds, run.companions)
    components = [Component(i.name, i.cell, i.origin, i.orientation) for i in items]
    pins = _pins(items, cells, netlist)
    _write_text(paths["def"], render_def(run.name, die.outline, components, pins))
    _write_text(paths["verilog"], verilog(top, netlist))
    _write_text(paths["spice"], spice(top, netlist, cells))
    for kind, path in paths.items():
        run.wrote(kind, path)
    run.result = _stage_result(items, cells, pads, rails, netlist)
    run.result.update(
        def_path=os.path.basename(paths["def"]),
        gds_path=os.path.basename(paths["gds"]),
        netlist_path=os.path.basename(paths["spice"]),
    )
    _check(
        run.findings,
        ring_findings(
            paths["gds"],
            top,
            frame,
            items,
            cells,
            stripes,
            stripe_cell,
            library["rail_roles"],
            layers,
        )
        + seam_findings(paths["gds"], top, bonds, cells, layers),
    )


def run_ring(
    request_path: str,
    out_dir: str,
    *,
    pdk_variant: str | None = None,
    pdk_root: str | None = None,
) -> dict[str, Any]:
    """Build the pad ring of the ``klt.chip.request/1`` document at
    ``request_path``, writing its artifacts into ``out_dir``, and return the
    stage envelope (the caller writes ``<out_dir>/ring.json``)."""
    run = _Run(request_path, out_dir, (pdk_variant, pdk_root))
    try:
        request, die, description, path, base = run.documents()
        library, views = run.library(request, description, path, base)
        _build(run, request, die, library, views)
    except _Stop:
        pass
    except OSError as exc:
        raise ChipError(str(exc)) from exc
    failed = any(f["severity"] == "error" for f in run.findings)
    report = {
        "schema_version": CHIP_SCHEMA_VERSION,
        "stage": STAGE,
        "status": "fail" if failed else "pass",
        "chip": run.name,
        "inputs": run.inputs,
        "outputs": run.outputs,
        "findings": run.findings,
        "stage_result": run.result,
        "provenance": build_provenance(
            pdk=run.pdk, input_path=request_path, input_role=INPUT_ROLE_SOURCE
        ),
    }
    return report


__all__ = ["REPORT_FILE_NAME", "STAGE", "run_ring"]
