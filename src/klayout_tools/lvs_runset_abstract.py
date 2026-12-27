"""GF180 boundary-only LVS with matched MOS anchors in the two runset inputs."""

from __future__ import annotations

import shlex
from collections import Counter
from dataclasses import replace
from pathlib import Path
from typing import Any

import klayout.db as kdb

from ._c_stdout import output_dbu_problem
from ._layout import load_layout
from ._spice_text import fold_spice_continuations, strip_spice_inline_comment
from .lvs_base import LvsError
from .lvs_mismatch import _mismatch
from .lvs_runset_top import resolve_relative_includes

# The stock gf180mcu.lvs derives nfet_03v3 from N+ COMP crossed by POLY.
# The three contacts land on source, gate and drain under one Metal1 strap.
_RECIPES = {"gf180mcu.lvs": "gf180mcu"}


def _cards(path: Path, parents: tuple[Path, ...] = ()) -> list[str]:
    """Inline ordinary SPICE includes so definitions and every X call can be edited."""
    path = path.resolve()
    if path in parents:
        raise LvsError(f"cyclic reference include in abstract-cell LVS: {path}")
    try:
        lines = fold_spice_continuations(path.read_text().splitlines())
    except (OSError, UnicodeError) as exc:
        raise LvsError(f"could not read abstract-cell reference {path}: {exc}") from exc
    result = []
    for line in lines:
        fields = line.lstrip().split(None, 1)
        if fields and fields[0].lower() in {".include", ".inc"}:
            try:
                args = shlex.split(strip_spice_inline_comment(line))
            except ValueError as exc:
                raise LvsError(f"invalid reference include in {path}: {line}") from exc
            if len(args) != 2:
                raise LvsError(f"invalid reference include in {path}: {line}")
            result.extend(_cards(path.parent / args[1], (*parents, path)))
        else:
            result.append(
                resolve_relative_includes(line, str(path.parent))
                if fields and fields[0].lower() == ".lib"
                else line
            )
    return result


def _tokens(line: str) -> list[str]:
    return strip_spice_inline_comment(line).split()


def _args_end(tokens: list[str]) -> int:
    return next(
        (
            i
            for i, word in enumerate(tokens)
            if "=" in word or word.upper() == "PARAMS:"
        ),
        len(tokens),
    )


def _references(lines: list[str]) -> tuple[dict[str, list[str]], dict[str, set[str]]]:
    definitions: dict[str, list[str]] = {}
    calls: dict[str, set[str]] = {}
    parent = ""
    for line in lines:
        t = _tokens(line)
        if not t:
            continue
        if t[0].lower() == ".subckt" and len(t) > 1:
            parent = t[1].upper()
            if parent in definitions:
                raise LvsError(f"duplicate reference subcircuit {t[1]!r}")
            definitions[parent] = t[2 : _args_end(t)]
        elif t[0].lower() == ".ends":
            parent = ""
        elif parent and t[0][0].upper() == "X":
            calls.setdefault(parent, set()).add(t[_args_end(t) - 1].upper())
    return definitions, calls


def _width(port_index: int) -> float:
    return 1.5 * (port_index + 1)


def _substrate_ports(definitions, calls, selected):
    # Propagate the stock bulk net through intermediate subcircuits, including
    # a die whose original ports did not already expose SUB.
    augmented = {
        name for name in selected if "SUB" not in map(str.upper, definitions[name])
    }
    while more := {
        p
        for p, children in calls.items()
        if p not in augmented
        and children & augmented
        and "SUB" not in map(str.upper, definitions[p])
    }:
        augmented.update(more)
    return augmented


def _rewrite(
    lines: list[str],
    definitions: dict[str, list[str]],
    calls: dict[str, set[str]],
    selected: dict[str, list[str]],
) -> str:
    augmented = _substrate_ports(definitions, calls, selected)
    output = []
    replacing = False
    for line in lines:
        t = _tokens(line)
        key = t[0].lower() if t else ""
        if key == ".ends":
            replacing = False
        elif replacing:
            continue
        elif key == ".subckt":
            name = t[1].upper()
            if name in augmented:
                t.insert(_args_end(t), "SUB")
                line = " ".join(t)
            if name in selected:
                output.append(line)
                for i, pin in enumerate(selected[name]):
                    output.append(
                        f"MA{i} {pin} {pin} {pin} SUB nfet_03v3 W={_width(i)}u L=0.5u"
                    )
                replacing = True
                continue
        elif key.startswith("x"):
            i = _args_end(t) - 1
            if t[i].upper() in augmented:
                # The CDL '/' model separator, when present, follows all pins.
                t.insert(i - int(i > 0 and t[i - 1] == "/"), "SUB")
                line = " ".join(t)
        output.append(line)
    return "\n".join(output) + "\n"


def _region(layout, cell, layer):
    index = layout.find_layer(*layer)
    return (
        kdb.Region()
        if index is None
        else kdb.Region(cell.begin_shapes_rec(index)).merged()
    )


def _access_networks(layout, cell, deck, ports):
    """Keep exactly the metal/via components of the labelled interface."""
    from .extract_abstract import in_cell_pin_labels

    metals = [_region(layout, cell, layer) for layer in deck.metals]
    vias = [_region(layout, cell, layer) for layer in deck.vias]
    labels: dict[str, list] = {}
    for name, points in in_cell_pin_labels(layout, cell, deck).items():
        labels.setdefault(name.upper(), []).extend(points)
    access = {
        pin: [
            (p, int(role[5:]))
            for p, role in labels.get(pin.upper(), [])
            if role.startswith("metal")
        ]
        for pin in ports
    }
    lowest_label = min((i for points in access.values() for _, i in points), default=0)
    # Prefer the upper stack used by the pin labels. Lower interior wiring is
    # needed only when it joins otherwise separate labelled accesses.
    for floor in range(lowest_label, -1, -1):
        graph = kdb.LayoutToNetlist(kdb.RecursiveShapeIterator(layout, cell, []))
        for metal in metals:
            graph.connect(metal)
        for i, via in enumerate(vias):
            graph.connect(via)
            if i >= floor:
                graph.connect(metals[i], via)
                graph.connect(via, metals[i + 1])
        graph.extract_netlist()
        try:
            return _networks_for_labels(graph, metals, vias, access, cell.name)
        except LvsError:
            if floor == 0:
                raise


def _networks_for_labels(graph, metals, vias, access, name):
    networks, seen, missing = {}, set(), []
    for pin, points in access.items():
        if not points:
            missing.append(pin)
            continue
        nets = [graph.probe_net(metals[i], p) for p, i in points]
        clusters = {net.cluster_id for net in nets if net}
        if len(clusters) != 1 or None in nets or seen & clusters:
            raise LvsError(f"ambiguous or disconnected metal access for {name}.{pin}")
        seen.update(clusters)
        regions = [
            graph.shapes_of_net(nets[0], layer, True).merged()
            for layer in metals + vias
        ]
        networks[pin] = (points, regions)
    return networks, missing


def _anchor(layout, cell, deck, point, level, width):
    """Place one 0.5 µm-gate NFET with source, gate and drain on the access net."""

    def draw(layer, x1, y1, x2, y2):
        box = kdb.DBox(x1, y1, x2, y2).to_itype(layout.dbu).moved(point.x, point.y)
        cell.shapes(layout.layer(*layer)).insert(box)

    draw((22, 0), -1.5, -width / 2, 1.5, width / 2)
    draw((32, 0), -1.7, -width / 2 - 0.2, 1.7, width / 2 + 0.2)
    draw((30, 0), -0.25, -width / 2 - 0.5, 0.25, width / 2 + 0.5)
    for x in (-1.1, 0, 1.1):
        draw((33, 0), x - 0.11, -0.11, x + 0.11, 0.11)
    draw(deck.metals[0], -1.4, -0.3, 1.4, 0.3)
    for i in range(level):
        draw(deck.vias[i], -0.11, -0.11, 0.11, 0.11)
        draw(deck.metals[i + 1], -0.25, -0.25, 0.25, 0.25)


def _place(layout, deck, cell, networks, pin, width, used, boundary):
    points, regions = networks[pin]
    # Prefer a labelled landing. A landing on the same proven metal component
    # also works when the stack under a label would touch a different port.
    dbu = layout.dbu
    obstacle = used.sized(round(1.7 / dbu) + 1, round((width / 2 + 0.5) / dbu) + 1, 2)
    for level, conductor in enumerate(regions[: len(deck.metals)]):
        other = kdb.Region()
        for name, (_, shapes) in networks.items():
            if name != pin:
                other += shapes[level]
        dx, dy = (1.4, 0.3) if level == 0 else (0.25, 0.25)
        obstacle += other.sized(round(dx / dbu) + 1, round(dy / dbu) + 1, 2)
        inset = boundary.enlarged(-round(1.7 / dbu), -round((width / 2 + 0.5) / dbu))
        legal = (conductor & kdb.Region(inset)) - obstacle
        if legal.is_empty():
            continue
        for polygon in legal.decompose_trapezoids_to_region().each():
            box = polygon.bbox()
            point = next(
                (p for p, i in points if i == level and polygon.inside(p)), box.center()
            )
            if not polygon.inside(point):
                continue
            footprint = (
                kdb.DBox(-1.7, -width / 2 - 0.5, 1.7, width / 2 + 0.5)
                .to_itype(dbu)
                .moved(point.x, point.y)
            )
            used.insert(footprint)
            _anchor(layout, cell, deck, point, level, width)
            cell.shapes(layout.layer(*deck.metal_labels[0])).insert(
                kdb.Text(pin, kdb.Trans(point))
            )
            return
    raise LvsError(f"no isolated anchor landing for {cell.name}.{pin}")


def _stub(layout, cell, deck, ports, count):
    networks, missing = _access_networks(layout, cell, deck, ports)
    boundary = cell.bbox()
    cell.clear()
    used = kdb.Region()
    for i, pin in enumerate(ports):
        if pin not in networks:
            continue
        points, regions = networks[pin]
        for layer, region in zip((*deck.metals, *deck.vias), regions, strict=True):
            cell.shapes(layout.layer(*layer)).insert(region)
        for pt, level in points:
            cell.shapes(layout.layer(*deck.metal_labels[level])).insert(
                kdb.Text(pin, kdb.Trans(pt))
            )
        _place(layout, deck, cell, networks, pin, _width(i), used, boundary)
    return {
        "cell": cell.name,
        "instance_count": count,
        "pin_count": len(ports) + 1,
        "resolution_source": "in_cell_labels",
        "ports": [*ports, "SUB"],
        "missing_layout_labels": missing,
    }


def _lift_top_metal(layout, deck, root, counts, placements):
    # The GF180 runset also registers a disconnected top-metal/via mask.
    # Put that access geometry on the die side of the boundary; its duplicate
    # mask then cannot introduce anonymous extra pins on the pad circuit.

    for index in counts:
        cell = layout.cell(index)
        cell.shapes(layout.layer(*deck.metal_labels[-1])).clear()
        for layer in (deck.metals[-1], deck.vias[-1]):
            shapes = cell.shapes(layout.layer(*layer))
            for cell_index, transform in placements:
                if cell_index == index:
                    root.shapes(layout.layer(*layer)).insert(shapes, transform)
            shapes.clear()


def _metal_stack(recipe: str, metal_level: str):
    """Match the stock runset's 3LM through 6LM metal/via layer maps."""
    from .decks import get_extraction_deck

    deck = get_extraction_deck(recipe)
    levels = {"3LM": 3, "4LM": 4, "5LM": 5, "6LM": 6}
    if metal_level not in levels:
        raise LvsError(
            f"unsupported GF180 metal_level {metal_level!r} for abstract_cells"
        )
    count = levels[metal_level]
    return replace(
        deck,
        metals=(*deck.metals, (53, 0))[:count],
        metal_labels=(*deck.metal_labels, (53, 10))[:count],
        vias=(*deck.vias, (82, 0))[: count - 1],
    )


def prepare_abstract_inputs(
    layout_path: str,
    reference_path: str,
    top: str | None,
    patterns: list[str],
    deck_file: str,
    work_dir: str,
    metal_level: str = "6LM",
) -> tuple[str, str, dict[str, Any]]:
    if not patterns:
        return layout_path, reference_path, {}
    recipe = _RECIPES.get(Path(deck_file).name.lower())
    if not recipe:
        raise LvsError(
            "layout.abstract_cells on klayout-runset supports only gf180mcu.lvs"
        )
    from .extract_abstract import collect_abstract_instances

    layout = load_layout(layout_path, LvsError)
    if top is None and len(layout.top_cells()) != 1:
        raise LvsError(
            "layout.top is required for abstract_cells with multiple top cells"
        )
    root = layout.cell(top) if top else layout.top_cell()
    if root is None:
        raise LvsError(f"unknown layout top cell {top!r}")
    placements = collect_abstract_instances(layout, root, tuple(patterns))
    counts = Counter(index for index, _ in placements)
    echo: dict[str, Any] = {"abstract_cells": list(patterns), "abstracted_cells": []}
    if not counts:
        return layout_path, reference_path, echo
    gds = Path(work_dir) / "abstract.gds"
    problem = output_dbu_problem(str(gds), layout.dbu)
    if problem:
        raise LvsError(
            f"cannot write the abstract layout of '{layout_path}': "
            f"the database unit ({layout.dbu!r} um) {problem}"
        )
    deck = _metal_stack(recipe, metal_level)
    lines = _cards(Path(reference_path))
    definitions, calls = _references(lines)
    selected = {}
    for index, count in counts.items():
        cell = layout.cell(index)
        name = cell.name.upper()
        if name not in definitions:
            raise LvsError(
                f"no reference .SUBCKT for abstracted layout cell {cell.name!r}"
            )
        ports = [p for p in definitions[name] if p.upper() != "SUB"]
        if not ports or len(set(map(str.upper, ports))) != len(ports):
            raise LvsError(
                f"empty or duplicate reference ports on abstracted cell {cell.name!r}"
            )
        selected[name] = ports
        echo["abstracted_cells"].append(_stub(layout, cell, deck, ports, count))
    echo["abstract_cell_verification"] = {
        "interiors_verified": False,
        "equivalent_parent_net_swaps_detected": False,
    }
    _lift_top_metal(layout, deck, root, counts, placements)
    spice = Path(work_dir) / "abstract.sp"
    root.write(str(gds))
    spice.write_text(_rewrite(lines, definitions, calls, selected))
    return str(gds), str(spice), echo


def _port_findings(cell, side, netlist):
    circuit = (
        next(
            (
                c
                for c in netlist.each_circuit()
                if c.name.upper() == cell["cell"].upper()
            ),
            None,
        )
        if netlist
        else None
    )
    observed = [pin.name() for pin in circuit.each_pin()] if circuit else []
    cell.setdefault("runset_ports", {})[side] = sorted(observed)
    expected = {p.upper(): p for p in cell["ports"]}
    actual = Counter(p.upper() for p in observed)
    issues = {
        pin: "absent in runset ports"
        for key, pin in expected.items()
        if not actual[key]
    }
    if side == "layout":
        issues.update(dict.fromkeys(cell["missing_layout_labels"], "no layout label"))
    result = [
        _mismatch(
            "abstract_cell.missing_port",
            "error",
            f"{cell['cell']}.{pin}: {why}",
            side,
            details={"cell": cell["cell"], "port": pin},
        )
        for pin, why in issues.items()
    ]
    for pin, count in actual.items():
        if pin not in expected or count > 1:
            result.append(
                _mismatch(
                    "abstract_cell.unexpected_port",
                    "error",
                    f"{cell['cell']}: unexpected or repeated {side} port {pin!r}",
                    side,
                    details={"cell": cell["cell"], "port": pin, "count": count},
                )
            )
    return result


def abstract_findings(echo, database):
    if not echo.get("abstracted_cells"):
        return []
    db = kdb.LayoutVsSchematic()
    db.read(database)
    return [
        finding
        for cell in echo["abstracted_cells"]
        for side, netlist in (("layout", db.netlist()), ("reference", db.reference))
        for finding in _port_findings(cell, side, netlist)
    ]
