"""Report geometric connected components across a caller-selected
conductor/via stack -- no PDK deck, no device recognition.

Pure library: :func:`run_components_report` returns plain Python data (a
``dict`` of JSON-serialisable primitives) and never prints, mirroring
``ring_check.py``/``layers.py``. Serialisation and human-readable formatting
live in the CLI command module (``cli/components_cmd.py``).

Headless invariant: uses only the pip ``klayout`` package's batch database
API (``klayout.db``) -- no GUI, no Qt, and no dependency on the standalone
``klayout`` application binary.

Why this exists (issue #674): ``klt extract`` answers a device/netlist
question using a curated, PDK-specific ``ExtractionDeck`` -- it is not a
convenient fit for inspecting unnamed, device-free metal, annotation
geometry, an incomplete layout, or a deliberately limited subset of layers.
Today that requires a hand-rolled KLayout ``Region``/``LayoutToNetlist``
script with hand-coded conductor/via interaction semantics. This module
generalises the same connectivity engine ``extract.py``'s ``_extract_netlist``
already uses internally (``l2n.connect(metal, via)`` / ``l2n.connect(via)`` /
``l2n.connect(via, next_metal)`` -- see that module's docstring) behind a
caller-supplied, ad-hoc layer/via mapping instead of a hardcoded
``ExtractionDeck``, so no device recognition and no named PDK deck is ever
required.

The load-bearing distinction this engine makes -- the reason a hand-rolled
``Region`` union isn't enough -- is that it tells apart two shapes that
merely **overlap in XY on different layers** from two shapes that are
**electrically joined through an explicitly declared via**. ``kdb.
LayoutToNetlist``'s ``connect()`` graph is purely declarative: two regions
that are never named in a ``connect()`` call together never merge into the
same net, no matter how much their polygons overlap in the XY plane. Only a
same-layer ``connect(region)`` (touching shapes on the same conductor merge)
or an explicit via-mediated ``connect(conductor_a, via)`` +
``connect(via, conductor_b)`` pair joins two different conductor levels. This
module never calls ``extract_devices()`` and never calls ``Netlist.purge()``,
so every connected cluster -- including an isolated, unnamed, device-free
island -- survives as its own reported component; nothing here recognises or
requires a device, a named net, or a pin.
"""

from __future__ import annotations

from typing import Any

from ._layout import clip_box as _clip_box
from ._layout import load_layout, select_top_cells
from .build_identity import require_supported_klayout
from .components_errors import ComponentsError
from .components_graph import components_for_cell
from .components_probe import probe_entry, validate_probes
from .components_specs import (
    validate_conductors,
    validate_label_layers,
    validate_vias,
)


def run_components_report(
    layout_path: str,
    conductors: list[dict[str, Any]],
    vias: list[dict[str, Any]] | None = None,
    label_layers: list[dict[str, Any]] | None = None,
    region_um: tuple[float, float, float, float] | None = None,
    top: str | None = None,
    probes: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Report every geometric connected component across ``conductors`` +
    ``vias``, joined only where an explicit via lands, per top cell.

    ``conductors`` is a non-empty list of ``{"name": str, "layer": [layer,
    datatype]}`` entries -- one entry per conductor level (e.g. a routing
    metal, local interconnect, or any other drawn layer the caller wants
    treated as a conductor). ``name`` must be unique across ``conductors``.
    Same-layer touching shapes on a single conductor always merge into one
    component, regardless of ``vias``.

    ``vias`` (optional, default none) is a list of ``{"name": str, "layer":
    [layer, datatype], "between": [conductor_name_a, conductor_name_b]}``
    entries -- one entry per via/contact layer that electrically joins two
    named conductor levels wherever its shapes actually land on both. ``name``
    must be unique across ``vias``; ``between`` must name two *different*,
    already-declared ``conductors`` entries. A via shape that only touches one
    side (or neither) contributes no join -- see this module's docstring for
    why mere XY overlap between un-via'd conductors never joins two
    components.

    ``label_layers`` (optional, default none) is a list of ``{"name": str,
    "layer": [layer, datatype], "conductor": str}`` entries naming GDS text
    layers to scan for names/labels/pins. ``conductor``, when given, must name
    one of the already-declared ``conductors`` entries and scopes that label
    layer's texts to *only* that conductor's shapes in a component -- a text
    on a conductor's own pin/label layer is attributed to the component that
    owns that conductor's geometry, never to a different conductor's
    component whose geometry merely overlaps the text's XY location on
    another layer with no via connecting them (issue #1579). ``conductor`` is
    optional; when omitted, a label layer keeps the original any-layer
    behaviour -- its texts are matched against the union of *every*
    conductor/via layer present in a component, for backward compatibility.
    Either way this is purely a spatial "does this text sit on this
    component" test, independent of the connectivity graph above (texts are
    never registered with the connectivity engine, so they can never
    themselves join two components together).

    ``region_um``, when given, is a ``(left, bottom, right, top)`` crop window
    in **micrometres**: every conductor/via/label-layer shape is clipped to
    this window before components are computed, mirroring ``klt
    ring-check``'s ``--region``. A component whose (clipped) bounding box
    touches the crop window's edge is flagged ``touches_crop_boundary: True``
    so a caller knows it may continue outside the cropped view -- omitted
    (always ``False``) when ``region_um`` is not given.

    ``top``, when given, restricts the report to that single top cell
    (required only to disambiguate a multi-top stream); omitted, every top
    cell in the stream is reported.

    ``probes`` (optional, issue #5552) is a list of ``{"name": str, "layer":
    str, "x": float, "y": float}`` point lookups -- the same spec shape ``klt
    extract --probe`` takes (``cli/_parsing.parse_probes`` parses the flag
    into it). ``layer`` is the ``name`` of one ``conductors`` entry;
    ``x``/``y`` are micrometres in the top cell's frame. Each entry is
    answered against the very ``LayoutToNetlist`` graph this report is built
    from, so a hit's ``component_id`` is always one of the reported
    ``components[].id``. ``name`` must be unique. A point on empty space, on
    a different conductor only, or outside ``region_um`` reports ``found:
    false`` -- never an error. Because ``component_id`` is scoped to one
    cell's component numbering, ``probes`` requires exactly one top cell in
    scope: pass ``top`` for a multi-top stream.

    Returns a dict matching the documented JSON schema (see
    ``docs/cli/components.md``)::

        {
            "schema_version": 1,
            "file": <path as provided>,
            "conductors": [{"name": str, "layer": [layer, datatype]}, ...],
            "vias": [{"name": str, "layer": [layer, datatype],
                       "between": [str, str]}, ...],
            "label_layers": [
                {"name": str, "layer": [layer, datatype], "conductor": str | None}, ...
            ],
            "region_um": [left, bottom, right, top] | None,
            "top": <str> | None,
            "dbu_um": <database unit in micrometres, float>,
            "component_count": <int>,
            "components": [
                {
                    "id": <stable string identifier, "<cell>:<index>">,
                    "cell": <top cell name>,
                    "bbox_um": {"left": float, "bottom": float,
                                "right": float, "top": float},
                    "conductors": [
                        {"name": str, "layer": [layer, datatype],
                         "shape_count": int, "area_um2": float}, ...
                    ],
                    "vias": [
                        {"name": str, "layer": [layer, datatype],
                         "shape_count": int, "area_um2": float}, ...
                    ],
                    "labels": [str, ...],  # see the "labels" scoping note below
                    "touches_crop_boundary": bool,
                },
                ...
            ],
            "probes": [
                {"name": str, "layer": str, "x_um": float, "y_um": float,
                 "found": bool, "component_id": str | None},
                ...
            ],
        }

    ``components`` is sorted deterministically (by cell name, then bounding
    box) so ``id`` and output ordering are stable across runs regardless of
    the underlying engine's internal cluster-enumeration order (which is not
    guaranteed stable across KLayout builds -- the same caveat ``ring_check.py``
    documents). Only conductor/via layers that actually contribute at least
    one shape to a component are listed in that component's ``conductors``/
    ``vias`` entries -- an unconnected conductor with no geometry on it never
    appears. Each ``labels`` entry's text is matched against only the
    conductor its ``label_layers`` entry declares (or, absent a declared
    ``conductor``, against every conductor/via layer present in the
    component) -- a component's ``labels`` therefore never picks up a name
    from an unrelated conductor's pin/label layer that a *scoped* label
    layer's own conductor does not touch, even where that other conductor's
    geometry happens to cross overhead in XY with no via joining them.

    Raises :class:`ComponentsError` if the file is missing/unreadable, the
    conductor/via/label-layer specs are malformed or reference an unknown
    conductor name, a named ``top`` cell is absent from the stream, a probe
    spec is malformed or names a conductor that was not declared,
    ``probes`` is given with more than one top cell in scope, or the imported
    ``klayout`` module is below the supported floor (issue #10842: the
    per-net geometry every component is described through is 0.30 API).
    """
    conductor_specs = validate_conductors(conductors)
    via_specs = validate_vias(vias or [], conductor_specs)
    label_specs = validate_label_layers(label_layers or [], conductor_specs)
    probe_specs = validate_probes(probes or [], conductor_specs, ComponentsError)

    require_supported_klayout(ComponentsError)
    layout = load_layout(layout_path, ComponentsError)

    # Imported lazily (after load_layout, which already paid this cost),
    # matching ring_check.py's/extract.py's own ordering.
    import klayout.db as kdb

    top_cells = select_top_cells(layout, top, ComponentsError)
    dbu = layout.dbu
    clip_box = _clip_box(kdb, region_um, dbu) if region_um is not None else None

    if probe_specs and len(top_cells) > 1:
        names = ", ".join(cell.name for cell in top_cells)
        raise ComponentsError(
            f"probes need a single top cell in scope, but {len(top_cells)} "
            f"are ({names}) -- pass --top to pick one"
        )

    components: list[dict[str, Any]] = []
    # Probe name -> the (cell name, cluster id) the point landed on, or None.
    # Resolved to a `component_id` below, once the deterministic sort has
    # assigned ids.
    probe_clusters: dict[str, tuple[str, int] | None] = {}
    for cell in top_cells:
        cell_components, cell_probes = components_for_cell(
            kdb,
            layout,
            cell,
            conductor_specs,
            via_specs,
            label_specs,
            clip_box,
            dbu,
            probe_specs,
        )
        components.extend(cell_components)
        probe_clusters.update(cell_probes)

    # Deterministic, diff-clean ordering (mirrors ring_check.py/drc.py): the
    # engine's own cluster-enumeration order is not guaranteed stable across
    # builds.
    components.sort(
        key=lambda c: (
            c["cell"],
            c["bbox_um"]["left"],
            c["bbox_um"]["bottom"],
            c["bbox_um"]["right"],
            c["bbox_um"]["top"],
        )
    )
    for index, component in enumerate(components):
        component["id"] = f"{component['cell']}:{index}"

    # `_cluster_id` is carried privately from `_describe_net` only so a probe
    # hit can be named by the id the sort above assigns; it is never part of
    # the reported schema.
    component_ids = {
        component.pop("_cluster_id"): component["id"] for component in components
    }
    probes_report = [
        probe_entry(spec, probe_clusters.get(spec["name"]), component_ids)
        for spec in probe_specs
    ]

    return {
        "schema_version": 1,
        "file": layout_path,
        "conductors": [_echo_spec(spec) for spec in conductor_specs],
        "vias": [_echo_spec(spec, between=list(spec["between"])) for spec in via_specs],
        "label_layers": [
            {
                "name": spec["name"],
                "layer": list(spec["layer"]),
                "conductor": spec["conductor"],
            }
            for spec in label_specs
        ],
        "region_um": list(region_um) if region_um is not None else None,
        "top": top,
        "dbu_um": dbu,
        "component_count": len(components),
        "components": components,
        "probes": probes_report,
    }


def _echo_spec(spec: dict[str, Any], **extra: Any) -> dict[str, Any]:
    """Envelope form of a conductor/via spec; ``and``/``not`` only if set."""
    echoed: dict[str, Any] = {"name": spec["name"], "layer": list(spec["layer"])}
    echoed.update(extra)
    for key in ("and", "not"):
        if spec.get(key) is not None:
            echoed[key] = [list(layer) for layer in spec[key]]
    return echoed
