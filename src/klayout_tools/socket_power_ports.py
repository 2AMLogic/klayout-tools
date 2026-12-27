"""Power-port measurement and grading: the ``power_ports`` half of
``klt socket-check`` (issue #2839).

Split out of :mod:`klayout_tools.socket_check` (issue #8584) so that module
keeps only the pin/outline/reserved-layer checks and their orchestration.
``socket_check`` re-exports the public names (:data:`POWER_PORT_REASONS`,
:data:`SUPPLY_PIN_USES`, :data:`DEFAULT_POWER_PORT_EDGE_BAND_UM`,
:func:`assess_power_port`, :func:`grade_power_ports`), so every existing
``from klayout_tools.socket_check import ...`` -- ``klt lef-abstract``,
``klt lvs``, ``klt signoff`` -- keeps working.

A ``conductor_only`` pin (issue #10916) has no label, so its port fact
carries ``conductor_only: true`` and :func:`assess_power_port` waives the
label gate alone for it. The ``pins`` check grades such an entry against
the same conductor layers, searched through :func:`_conductor_layers` and
:func:`_merged_region`.

Two layers, kept apart on purpose:

- **Measurement** (:func:`_power_ports`, :func:`_port_facts`) reads the layout
  and records *facts* per supply pin -- port geometry, distance to each
  outline edge, approach-channel clearance per edge -- with no parameter
  applied.
- **Grading** (:func:`assess_power_port`, :func:`grade_power_ports`) is pure:
  it reads only those JSON fact records, so ``klt signoff`` re-grades a cited
  ``klt socket-check`` envelope with exactly these functions under its own
  parameters.

Label lookup is not repeated here: the caller (``socket_check.run_socket_check``)
builds one text index per invocation and passes it to :func:`_power_ports`, the
same index its ``pins`` check reads, so the layout's text shapes are walked once
(issue #8584).

Import-graph position: depends on the two leaves of the ``socket_check`` verb
group (``socket_descriptor``, ``socket_pin_match``) and never on
``socket_check`` itself.
"""

from __future__ import annotations

from typing import Any

from ._check_result import finish as _finish
from ._check_result import fmt_layer as _fmt_layer
from ._check_result import skipped as _skipped
from .socket_descriptor import POWER_PORT_EDGES
from .socket_pin_match import _pin_violation, classify_pin_by_name

#: Default edge band for the ``power_ports`` check (issue #2839), in
#: micrometres: a power/ground port's drawn shape must **touch** the outline
#: (distance ``<= 0``) on at least one counted edge. **Provisional**: the T1
#: item 11 port-accessibility amendment (2AMLogic/product#134) is not yet
#: ratified and leaves the band open (its draft proposes "one minimum metal
#: pitch of the port's layer"). Zero is the conservative choice -- the
#: strictest band, and PDK-independent -- and every consumer can widen it
#: (descriptor ``power_ports.edge_band_um``, ``--edge-band-um``, or a
#: ``klt signoff`` manifest's ``power_ports.edge_band_um``).
DEFAULT_POWER_PORT_EDGE_BAND_UM = 0.0

#: LEF ``USE`` values that make a declared pin a supply port (issue #2839).
SUPPLY_PIN_USES: frozenset[str] = frozenset({"POWER", "GROUND"})

#: Per-port failure reasons, in the order a port progresses through them --
#: :func:`assess_power_port` reports the first that applies, and
#: :func:`grade_power_ports` reports, per supply name, the reason of the
#: port that got *furthest* (the most actionable one to fix).
POWER_PORT_REASONS: tuple[str, ...] = (
    "missing_label",
    "no_drawn_geometry",
    "interior_only",
    "channel_blocked",
    "layer_disallowed",
)


def _supply_use(pin: dict[str, Any]) -> tuple[str, str]:
    """``(use, use_source)`` for a declared pin: its declared ``use`` when
    given, else ``klt lef-abstract``'s own name heuristic -- the same
    classification the LEF ``PIN USE`` is emitted with, so the GDS-side and
    LEF-side views of "which pins are supplies" can never disagree."""
    if pin.get("use") is not None:
        return pin["use"], "declared"
    return classify_pin_by_name(pin["name"])[1], "heuristic"


def _power_port_parameters(
    descriptor: dict[str, Any], edge_band_um: float | None
) -> dict[str, Any]:
    declared = descriptor["power_ports"] or {}
    if edge_band_um is not None:
        band = float(edge_band_um)
    elif declared.get("edge_band_um") is not None:
        band = declared["edge_band_um"]
    else:
        band = DEFAULT_POWER_PORT_EDGE_BAND_UM
    allowed = declared.get("allowed_layers")
    return {
        "edge_band_um": band,
        "edges": list(declared.get("edges") or POWER_PORT_EDGES),
        "allowed_layers": (
            [_fmt_layer(pair) for pair in allowed] if allowed is not None else None
        ),
        # The amendment these parameters implement is unratified
        # (2AMLogic/product#134) -- the defaults are a provisional choice.
        "provisional": True,
    }


def _sibling_datatypes(layout: Any, layer: tuple[int, int]) -> list[tuple[int, int]]:
    """The other datatypes of GDS layer ``layer[0]`` present in the layout,
    datatype 20 first, then ascending -- the order ``klt lef-abstract``'s own
    sibling lookup prefers (``lef_abstract._sibling_lef_layer``), so both
    verbs resolve a label-purpose datatype to the same conductor (issue
    #9154). PDK-free: ``socket-check`` reads no layer map, so it cannot tell
    a drawing datatype from any other purpose."""
    present = {
        info.datatype
        for info in (layout.get_info(index) for index in layout.layer_indexes())
        if info.layer == layer[0]
    }
    present.discard(layer[1])
    return [
        (layer[0], datatype) for datatype in sorted(present, key=lambda d: (d != 20, d))
    ]


def _conductor_layers(layout: Any, pin: dict[str, Any]) -> list[tuple[int, int]]:
    """The layers a pin's drawn conductor is looked up on, in search order:
    its explicit ``metal_layer``, else its ``layer`` and then that GDS
    layer's other datatypes (:func:`_sibling_datatypes`, issue #9154). One
    definition for the ``power_ports`` facts and the ``pins`` check's
    ``conductor_only`` entries (issue #10916), so neither looks for a pin's
    conductor on a layer the other does not."""
    declared = pin["metal_layer"]
    if declared is not None:
        return [declared]
    return [pin["layer"]] + _sibling_datatypes(layout, pin["layer"])


def _merged_region(
    layout: Any,
    top_cells: list[Any],
    layer: tuple[int, int],
    region_cache: dict[tuple[int, int], Any],
) -> Any:
    """The merged region of ``layer`` across ``top_cells``, memoised in
    ``region_cache`` by layer tuple, so a layer shared by several pins --
    or by the ``power_ports`` facts and the ``pins`` check -- is merged
    once."""
    import klayout.db as kdb

    if layer not in region_cache:
        region = kdb.Region()
        layer_index = layout.find_layer(layer[0], layer[1])
        if layer_index is not None:
            for cell in top_cells:
                region.insert(kdb.Region(cell.begin_shapes_rec(layer_index)))
        region_cache[layer] = region.merged()
    return region_cache[layer]


def _find_port(
    layout: Any,
    top_cells: list[Any],
    layers: list[tuple[int, int]],
    probe: Any,
    region_cache: dict[tuple[int, int], Any],
) -> tuple[Any, Any, tuple[int, int]] | None:
    """``(merged region, port, layer)`` for the first of ``layers`` whose
    merged region interacts with ``probe`` -- the port being that interacting
    part -- else ``None``."""
    for layer in layers:
        merged = _merged_region(layout, top_cells, layer, region_cache)
        port = merged.interacting(probe)
        if not port.is_empty():
            return merged, port, layer
    return None


def _port_facts(
    layout: Any,
    top_cells: list[Any],
    pin: dict[str, Any],
    outline_dbu: tuple[int, int, int, int],
    texts_by_name: dict[str, list[dict[str, Any]]],
    region_cache: dict[tuple[int, int], Any],
) -> dict[str, Any]:
    """Measure one supply pin's port geometry against the outline. Pure
    facts -- no parameter is applied here, so a consumer can re-grade them
    under its own edge band/edges/layers (:func:`grade_power_ports`).

    The conductor is looked up on the pin's explicit ``metal_layer``, else on
    its declared ``layer`` and then on that layer's other datatypes (issue
    #9154): a pin declared on a label-purpose datatype has its strap on the
    drawing datatype of the same GDS layer number. ``metal_layer`` reports
    the layer the conductor was found on and ``metal_layer_source`` how it
    was chosen, so ``allowed_layers`` grades the conductor's actual layer.

    A ``conductor_only`` pin (issue #10916) has no label, so none is looked
    up: its fact records ``label_found: false`` with no ``label_reason`` and
    carries the ``conductor_only`` key that waives the label gate in
    :func:`assess_power_port`."""
    import klayout.db as kdb

    dbu_um = layout.dbu
    use, use_source = _supply_use(pin)
    declared_metal = pin["metal_layer"]
    metal = declared_metal or pin["layer"]
    conductor_only = pin["conductor_only"]
    label_violation = (
        None if conductor_only else _pin_violation(pin, texts_by_name, dbu_um)
    )

    facts: dict[str, Any] = {
        "name": pin["name"],
        "use": use,
        "use_source": use_source,
        "layer": _fmt_layer(pin["layer"]),
        "metal_layer": _fmt_layer(metal),
        "metal_layer_source": "label_layer" if declared_metal is None else "declared",
        "x_um": pin["x"],
        "y_um": pin["y"],
        "label_found": not conductor_only and label_violation is None,
        "label_reason": None if label_violation is None else label_violation["reason"],
        "geometry_source": "none",
        "bbox_um": None,
        "edge_distance_um": None,
        "channel_clear": None,
    }
    # Only such an entry carries the key, so a descriptor without the field
    # reports exactly what it always did.
    if conductor_only:
        facts["conductor_only"] = True

    x_dbu = round(pin["x"] / dbu_um)
    y_dbu = round(pin["y"] / dbu_um)
    probe = kdb.Region(kdb.Box(x_dbu - 1, y_dbu - 1, x_dbu + 1, y_dbu + 1))
    found = _find_port(
        layout, top_cells, _conductor_layers(layout, pin), probe, region_cache
    )
    if found is None:
        return facts
    merged, port, conductor = found
    if conductor != metal:
        facts["metal_layer"] = _fmt_layer(conductor)
        facts["metal_layer_source"] = "sibling_datatype"

    others = merged.not_interacting(probe)
    bbox = port.bbox()
    x0, y0, x1, y1 = outline_dbu
    distances_dbu = {
        "left": bbox.left - x0,
        "bottom": bbox.bottom - y0,
        "right": x1 - bbox.right,
        "top": y1 - bbox.top,
    }
    corridors = {
        "left": kdb.Box(x0, bbox.bottom, bbox.left, bbox.top),
        "bottom": kdb.Box(bbox.left, y0, bbox.right, bbox.bottom),
        "right": kdb.Box(bbox.right, bbox.bottom, x1, bbox.top),
        "top": kdb.Box(bbox.left, bbox.top, bbox.right, y1),
    }
    channel_clear = {}
    for edge in POWER_PORT_EDGES:
        if distances_dbu[edge] <= 0:
            # Touching (or crossing) the outline: no corridor to obstruct.
            channel_clear[edge] = True
            continue
        channel_clear[edge] = (others & kdb.Region(corridors[edge])).is_empty()

    facts.update(
        {
            "geometry_source": "drawn",
            "bbox_um": {
                "x0": round(bbox.left * dbu_um, 6),
                "y0": round(bbox.bottom * dbu_um, 6),
                "x1": round(bbox.right * dbu_um, 6),
                "y1": round(bbox.top * dbu_um, 6),
            },
            "edge_distance_um": {
                edge: round(distances_dbu[edge] * dbu_um, 6)
                for edge in POWER_PORT_EDGES
            },
            "channel_clear": channel_clear,
        }
    )
    return facts


def assess_power_port(
    port: dict[str, Any],
    *,
    edge_band_um: float,
    edges: list[str] | tuple[str, ...] = POWER_PORT_EDGES,
    allowed_layers: list[str] | None = None,
) -> tuple[str | None, list[str]]:
    """Grade one ``power_ports.ports[]`` fact record (issue #2839) --
    ``(None, accessible_edges)`` when it is an edge-accessible port, else
    ``(<reason>, [])`` with the first :data:`POWER_PORT_REASONS` entry that
    applies.

    A port is edge-accessible when its label was found, drawn conductor on
    its metal layer sits under the label, and on at least one counted
    ``edges`` side that conductor is within ``edge_band_um`` of the outline
    with a clear approach channel (no other conductor on the same layer
    between the port and the edge). ``allowed_layers`` (``"layer/datatype"``
    strings, matched against the port's ``metal_layer`` or label ``layer``)
    restricts which layers count; ``None`` allows any. ``metal_layer`` names
    the layer the conductor was found on -- a sibling datatype when the
    label's own carries none -- so the restriction grades that layer.

    A ``conductor_only`` port (issue #10916) stands for drawn conductor, not
    a label: the label gate alone is waived for it, and every gate after it
    applies unchanged.

    Pure: reads only the JSON fact record, so ``klt signoff`` grades a cited
    envelope with exactly this function under its own parameters.
    """
    if not port.get("label_found") and not port.get("conductor_only"):
        return "missing_label", []
    if port.get("geometry_source") != "drawn":
        return "no_drawn_geometry", []
    distances = port.get("edge_distance_um") or {}
    clear = port.get("channel_clear") or {}
    in_band = [
        edge
        for edge in edges
        if isinstance(distances.get(edge), (int, float))
        and distances[edge] <= edge_band_um + 1e-9
    ]
    if not in_band:
        return "interior_only", []
    accessible = [edge for edge in in_band if clear.get(edge) is True]
    if not accessible:
        return "channel_blocked", []
    if allowed_layers is not None and not (
        port.get("metal_layer") in allowed_layers or port.get("layer") in allowed_layers
    ):
        return "layer_disallowed", []
    return None, accessible


def grade_power_ports(
    ports: list[dict[str, Any]],
    *,
    edge_band_um: float,
    edges: list[str] | tuple[str, ...] = POWER_PORT_EDGES,
    allowed_layers: list[str] | None = None,
    required_names: list[str] | None = None,
    require_power_and_ground: bool = True,
) -> list[dict[str, Any]]:
    """Grade a ``power_ports.ports[]`` fact list (issue #2839) and return
    one violation per supply name with no edge-accessible port -- ``[]``
    when every one has at least one.

    Each violation is ``{"pin": <name> | None, "reason": <str>, "use": <str>
    | None}``. ``reason`` is a :data:`POWER_PORT_REASONS` entry (the reason
    of that name's port that got furthest), or ``"missing"`` for a
    ``required_names`` entry no supply port carries at all, or
    ``"no_power_pin"``/``"no_ground_pin"`` (``pin: None``) when
    ``require_power_and_ground`` and no supply port has that ``use``.

    Names are compared case-insensitively. ``required_names`` (``klt
    signoff`` passes its cited ERC spec's declared supply nets) restricts
    grading to those names and requires each to be present; ``None`` grades
    every supply name in ``ports``.
    """
    supply = [p for p in ports if p.get("use") in SUPPLY_PIN_USES]
    violations = _missing_use_violations(supply) if require_power_and_ground else []

    by_name: dict[str, list[dict[str, Any]]] = {}
    for port in supply:
        by_name.setdefault(str(port.get("name", "")).upper(), []).append(port)

    if required_names is None:
        names = [(group[0]["name"], key) for key, group in by_name.items()]
    else:
        names = [(name, name.upper()) for name in required_names]

    for display, key in names:
        group = by_name.get(key)
        if not group:
            violations.append({"pin": display, "reason": "missing", "use": None})
            continue
        reason = _best_port_reason(
            group,
            edge_band_um=edge_band_um,
            edges=edges,
            allowed_layers=allowed_layers,
        )
        if reason is not None:
            violations.append(
                {"pin": display, "reason": reason, "use": group[0].get("use")}
            )
    return violations


def _missing_use_violations(supply: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """``no_power_pin``/``no_ground_pin`` for a supply set lacking either."""
    uses = {port["use"] for port in supply}
    return [
        {"pin": None, "reason": reason, "use": use}
        for use, reason in (("POWER", "no_power_pin"), ("GROUND", "no_ground_pin"))
        if use not in uses
    ]


def _best_port_reason(
    group: list[dict[str, Any]],
    *,
    edge_band_um: float,
    edges: list[str] | tuple[str, ...],
    allowed_layers: list[str] | None,
) -> str | None:
    """``None`` when any port in ``group`` is edge-accessible, else the
    reason of the port that got furthest (:data:`POWER_PORT_REASONS`)."""
    reasons = []
    for port in group:
        reason, _edges = assess_power_port(
            port,
            edge_band_um=edge_band_um,
            edges=edges,
            allowed_layers=allowed_layers,
        )
        if reason is None:
            return None
        reasons.append(reason)
    return max(reasons, key=POWER_PORT_REASONS.index)


def _power_ports(
    layout: Any,
    top_cells: list[Any],
    descriptor: dict[str, Any],
    texts_by_name: dict[str, list[dict[str, Any]]],
    *,
    requested: bool,
    edge_band_um: float | None,
    region_cache: dict[tuple[int, int], Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build the top-level ``power_ports`` fact block and the
    ``power_ports`` check (issue #2839).

    ``texts_by_name`` is the layout's text index (``{text: [entries]}``),
    built once per invocation by the caller and shared with the ``pins``
    check (issue #8584). It must cover every supply pin's lookup text -- the
    caller builds it whenever the descriptor declares any pin, and a supply
    pin is a declared pin. ``region_cache`` memoises the merged conductor
    layers the same way (issue #10916): the caller shares it with the
    ``pins`` check's ``conductor_only`` entries."""
    dbu_um = layout.dbu
    outline = descriptor["outline"]
    outline_dbu = (
        round(outline["x0"] / dbu_um),
        round(outline["y0"] / dbu_um),
        round(outline["x1"] / dbu_um),
        round(outline["y1"] / dbu_um),
    )
    parameters = _power_port_parameters(descriptor, edge_band_um)

    supply_pins = [
        pin for pin in descriptor["pins"] if _supply_use(pin)[0] in SUPPLY_PIN_USES
    ]
    ports = [
        _port_facts(layout, top_cells, pin, outline_dbu, texts_by_name, region_cache)
        for pin in supply_pins
    ]
    ports.sort(key=lambda p: (p["name"], p["x_um"], p["y_um"]))

    block = {
        "requested": requested,
        "parameters": parameters,
        "outline_um": dict(outline),
        "ports": ports,
    }
    if not requested:
        check = _skipped(
            "power_ports",
            "power-port edge accessibility not requested (no descriptor "
            "'power_ports' object, no --require-power-ports)",
        )
    else:
        violations = grade_power_ports(
            ports,
            edge_band_um=parameters["edge_band_um"],
            edges=parameters["edges"],
            allowed_layers=parameters["allowed_layers"],
        )
        violations.sort(key=lambda v: (v["pin"] or "", v["reason"]))
        check = _finish("power_ports", violations)
    return block, check
