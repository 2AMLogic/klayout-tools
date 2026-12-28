"""Metal-and-vias-only connectivity of an I/O cell's GDS (issue #11567).

The loader verifies a description's ``feeds`` and ``joins`` claims against
the stream with one :class:`klayout.db.LayoutToNetlist` extraction per
claiming cell: every conductor registered and connected to its label-layer
texts, every via connected to the two conductors it joins, and a rail *is*
a label on a net. No device is extracted and no deck is read. The PDK's
curated stackup (:mod:`klayout_tools.pdk_stackup`) names the conductors and
each via's pair; the install's KLayout layer map names each conductor's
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

#: Sentinels the loader places on the stream to name the net under the bond
#: landing and under the fed rail's core-edge access rectangle.
LANDING_SENTINEL = "klt:pad_landing"
ACCESS_SENTINEL = "klt:core_access"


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


def _label_texts(
    layout: Any,
    cell: Any,
    label: tuple[int, int],
    probes: Iterable[tuple[str, tuple[int, int], float, float]],
) -> Any:
    import klayout.db as kdb

    index = layout.find_layer(*label)
    texts = kdb.Texts() if index is None else kdb.Texts(cell.begin_shapes_rec(index))
    for sentinel, label_layer, x, y in probes:
        if label_layer == label:
            point = kdb.Vector(int(round(x / layout.dbu)), int(round(y / layout.dbu)))
            texts.insert(kdb.Text(sentinel, kdb.Trans(point)))
    return texts


def _register_conductors(
    l2n: Any, layout: Any, cell: Any, model: ConductorModel, probes: list
) -> dict:
    regions = {}
    for conductor in model.conductors:
        region = _region(layout, cell, conductor.drawing)
        regions[conductor.lef_layer] = region
        l2n.register(region, conductor.lef_layer)
        l2n.connect(region)
        if conductor.label is None:
            continue
        texts = _label_texts(layout, cell, conductor.label, probes)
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


def cell_nets(
    layout: Any,
    cell_name: str,
    model: ConductorModel,
    *,
    probes: Iterable[tuple[str, tuple[int, int], float, float]] = (),
) -> dict[int, set[str]]:
    """Metal-and-vias-only net labels of ``cell_name``'s GDS cell.

    Each ``probes`` entry -- ``(sentinel, (layer, datatype), x, y)`` -- is a
    text placed on that label layer to name the net under a point. Returns
    ``{cluster_id: {label, ...}}``.
    """
    import klayout.db as kdb

    cell = layout.cell(cell_name)
    l2n = kdb.LayoutToNetlist(cell_name, layout.dbu)
    probe_list = list(probes)
    regions = _register_conductors(l2n, layout, cell, model, probe_list)
    _register_vias(l2n, layout, cell, model, regions)
    try:
        l2n.extract_netlist()
    except Exception as exc:  # KLayout raises a bare RuntimeError on internal failure
        raise IoLibraryError(
            f"connectivity extraction failed for cell '{cell_name}': {exc}"
        ) from exc
    circuit = l2n.netlist().top_circuit()
    nets: dict[int, set[str]] = {}
    for net in circuit.each_net():
        names = {
            part.strip() for part in net.expanded_name().split(",") if part.strip()
        }
        if names:
            nets[net.cluster_id] = names
    return nets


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
    "ACCESS_SENTINEL",
    "LANDING_SENTINEL",
    "Conductor",
    "ConductorModel",
    "Via",
    "cell_nets",
    "conductor_model",
    "descendant_names",
]
