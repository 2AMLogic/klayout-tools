"""Metal-and-vias-only connectivity of an I/O cell's GDS (issue #11567).

The loader verifies a description's ``feeds``, ``joins`` and ``keeps`` claims
against the stream with :class:`klayout.db.LayoutToNetlist` extractions of the
claiming cell: every conductor registered and connected to its label-layer
texts, every via connected to the two conductors it joins. ``feeds`` and
``keeps`` ask whether one net covers the metal under two LEF accesses
(:func:`ties_accesses`); ``joins`` asks whether one net carries the rails'
labels (:func:`cell_nets`). No device is extracted and no deck is read. The
PDK's curated stackup (:mod:`klayout_tools.pdk_stackup`) names the conductors
and each via's pair; the install's KLayout layer map names each conductor's
label layer.

A leaf of the ``klt chip`` verb group: it imports the PDK modules (the
documented exception to verb self-containment) and ``klayout.db`` lazily.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from . import pdk as _pdk
from .io_library_description import IoLibraryError
from .pdk_stackup import PdkStackupError
from .pdk_stackup import stackup as _pdk_stackup

#: One piece of LEF pin geometry: ``(LEF layer name, [x0, y0, x1, y1] um)``.
Access = tuple[str, list[float]]


@dataclass(frozen=True)
class Conductor:
    lef_layer: str
    drawing: tuple[int, int]
    label: tuple[int, int] | None


@dataclass(frozen=True)
class Via:
    lef_layer: str
    drawing: tuple[int, int]
    between: tuple[str, str]


@dataclass(frozen=True)
class ConductorModel:
    conductors: tuple[Conductor, ...]
    vias: tuple[Via, ...]

    def by_name(self) -> dict[str, Conductor]:
        return {c.lef_layer: c for c in self.conductors}


def _parse_gds_layer(text: str) -> tuple[int, int]:
    layer, _, datatype = str(text).partition("/")
    return int(layer), int(datatype or 0)


def _label_layers(
    pdk: dict[str, Any], drawing: dict[str, tuple[int, int]]
) -> dict[str, tuple[int, int]]:
    """Each conductor's label layer: the ``.map`` entry of its LEF name that
    is not its drawing layer (``Metal3 PIN 42 10`` beside ``Metal3 NET 42 0``)."""
    labels: dict[str, tuple[int, int]] = {}
    map_path, _ = _pdk.resolve_klayout_layer_map(pdk)
    if map_path is None:
        return labels
    for (layer, datatype), lef_name in _pdk.load_gds_to_lef_layer_map(map_path).items():
        if lef_name in drawing and (layer, datatype) != drawing[lef_name]:
            labels.setdefault(lef_name, (layer, datatype))
    return labels


def _vias(conductors: list[dict[str, Any]]) -> list[Via]:
    vias = []
    for index, entry in enumerate(conductors):
        if entry["kind"] != "via":
            continue
        below = [c for c in conductors[:index] if c["kind"] == "conductor"][-1]
        above = [c for c in conductors[index + 1 :] if c["kind"] == "conductor"][0]
        vias.append(
            Via(
                lef_layer=entry["lef_layer"],
                drawing=_parse_gds_layer(entry["gds_layer"]),
                between=(below["lef_layer"], above["lef_layer"]),
            )
        )
    return vias


def conductor_model(pdk: dict[str, Any]) -> ConductorModel:
    """The metal-and-vias model of a resolved PDK variant: its conductors
    bottom-to-top with the label layer of each, and each via with the two
    conductors it joins.

    Conductors and via adjacency come from the curated stackup
    (:func:`klayout_tools.pdk_stackup.stackup`, z-ordered). Raises
    :class:`IoLibraryError` when the family has no curated stackup.
    """
    try:
        conductors = _pdk_stackup(variant=pdk["variant"], root=pdk["root"])[
            "conductors"
        ]
    except (PdkStackupError, _pdk.PdkNotFoundError) as exc:
        raise IoLibraryError(
            f"cannot verify rail claims against the stream: {exc}"
        ) from exc
    drawing = {
        c["lef_layer"]: _parse_gds_layer(c["gds_layer"])
        for c in conductors
        if c["kind"] == "conductor"
    }
    labels = _label_layers(pdk, drawing)
    return ConductorModel(
        conductors=tuple(
            Conductor(lef_layer=name, drawing=gds, label=labels.get(name))
            for name, gds in drawing.items()
        ),
        vias=tuple(_vias(conductors)),
    )


def _region(layout: Any, cell: Any, layer: tuple[int, int]) -> Any:
    import klayout.db as kdb

    index = layout.find_layer(*layer)
    region = kdb.Region() if index is None else kdb.Region(cell.begin_shapes_rec(index))
    region.merge()
    return region


def _label_texts(layout: Any, cell: Any, label: tuple[int, int]) -> Any:
    import klayout.db as kdb

    index = layout.find_layer(*label)
    return kdb.Texts() if index is None else kdb.Texts(cell.begin_shapes_rec(index))


def _register_conductors(
    l2n: Any, layout: Any, cell: Any, model: ConductorModel
) -> dict:
    regions = {}
    for conductor in model.conductors:
        region = _region(layout, cell, conductor.drawing)
        regions[conductor.lef_layer] = region
        l2n.register(region, conductor.lef_layer)
        l2n.connect(region)
        if conductor.label is None:
            continue
        texts = _label_texts(layout, cell, conductor.label)
        l2n.register(texts, f"{conductor.lef_layer}_label")
        l2n.connect(region, texts)
    return regions


def _register_vias(
    l2n: Any, layout: Any, cell: Any, model: ConductorModel, regions: dict
) -> None:
    for via in model.vias:
        region = _region(layout, cell, via.drawing)
        l2n.register(region, via.lef_layer)
        l2n.connect(region)
        l2n.connect(regions[via.between[0]], region)
        l2n.connect(region, regions[via.between[1]])


def _extract(layout: Any, cell_name: str, model: ConductorModel) -> tuple[Any, dict]:
    """The extracted ``LayoutToNetlist`` of ``cell_name`` and its conductor
    regions by LEF layer name."""
    import klayout.db as kdb

    cell = layout.cell(cell_name)
    l2n = kdb.LayoutToNetlist(cell_name, layout.dbu)
    regions = _register_conductors(l2n, layout, cell, model)
    _register_vias(l2n, layout, cell, model, regions)
    try:
        l2n.extract_netlist()
    except Exception as exc:  # KLayout raises a bare RuntimeError on internal failure
        raise IoLibraryError(
            f"connectivity extraction failed for cell '{cell_name}': {exc}"
        ) from exc
    return l2n, regions


def cell_nets(
    layout: Any, cell_name: str, model: ConductorModel
) -> dict[int, set[str]]:
    """Metal-and-vias-only net labels of ``cell_name``'s GDS cell, as
    ``{cluster_id: {label, ...}}``."""
    l2n, _ = _extract(layout, cell_name, model)
    nets: dict[int, set[str]] = {}
    for net in l2n.netlist().top_circuit().each_net():
        names = {
            part.strip() for part in net.expanded_name().split(",") if part.strip()
        }
        if names:
            nets[net.cluster_id] = names
    return nets


def _touches(
    l2n: Any, net: Any, regions: dict, accesses: Iterable[Access], dbu: float
) -> bool:
    import klayout.db as kdb

    for layer, box in accesses:
        if layer not in regions:
            continue
        window = kdb.Region(kdb.DBox(*box).to_itype(dbu))
        if not (l2n.shapes_of_net(net, regions[layer], True) & window).is_empty():
            return True
    return False


def ties_accesses(
    layout: Any,
    cell_name: str,
    model: ConductorModel,
    first: list[Access],
    second: list[Access],
) -> bool:
    """Whether one metal-and-via net of the cell's GDS covers drawn metal
    under a ``first`` access and under a ``second`` one. Geometry only: no
    label or label layer is involved."""
    l2n, regions = _extract(layout, cell_name, model)
    return any(
        _touches(l2n, net, regions, first, layout.dbu)
        and _touches(l2n, net, regions, second, layout.dbu)
        for net in l2n.netlist().top_circuit().each_net()
    )


def label_names(layout: Any, cell_name: str, label: tuple[int, int]) -> set[str]:
    """The text strings on ``label`` under ``cell_name``'s GDS cell."""
    texts = _label_texts(layout, layout.cell(cell_name), label)
    return {text.string for text in texts.each()}


def descendant_names(layout: Any, cell_name: str) -> set[str]:
    """Names of every cell instantiated under ``cell_name``, at any depth."""
    seen: set[int] = set()
    names: set[str] = set()
    stack = [layout.cell(cell_name)]
    while stack:
        cell = stack.pop()
        for inst in cell.each_inst():
            sub = inst.cell
            if sub.cell_index() not in seen:
                seen.add(sub.cell_index())
                names.add(sub.name)
                stack.append(sub)
    return names


__all__ = [
    "Access",
    "Conductor",
    "ConductorModel",
    "Via",
    "cell_nets",
    "conductor_model",
    "descendant_names",
    "label_names",
    "ties_accesses",
]
