"""Promoted ``pins[]`` entries: their labels, their names, and the composed
``ports[]`` built from them.

``plan_pin_label`` decides how one ``pins[]`` entry is labelled (#210, #2881)
and, since #8617, whether a router-labelled pin really has a label written for
it; ``_label_promoted_pins`` runs that decision over every entry, returning
the label placements to write and the response ``pins[]``. ``attach_pin_name``
/ ``promoted_port_name`` / ``check_pin_names`` govern
the name a promoted port is addressed by, and ``promote_composed_ports``
builds the composed cell's own ``ports[]`` (#1189). All of it lives here,
moved out of ``gen_compose.py`` -- which sits at its file-size ratchet
ceiling with no headroom -- the same split ``gen_compose_draw`` and the
earlier modules of this family took.
"""

from __future__ import annotations

from typing import Any

from .gen_compose_base import GenComposeError, _port_has_geometry
from .gen_compose_routing import resolve_label_layer


def plan_pin_label(
    entry: dict[str, Any],
    port: Any,
    variant: Any,
    offsets_um: dict[str, dict[str, float]],
    notes: list[str],
    labelled_nets: set[str],
    *,
    router_labels: bool = True,
) -> tuple[bool, dict[str, Any] | None]:
    """Decide how one promoted ``pins[]`` entry is labelled (#210, #2881).

    Returns ``(labelled, placement)``: ``placement`` is the composed-frame
    ``{net, x_um, y_um, layer}`` label to write as a ``kdb.Text``, or ``None``
    when no label is written. Cases that skip placement include a pin outside
    the declared interface, a ``router_labelled`` pin (a connectivity[] net of the
    same name -- ``labelled`` is ``True`` when the router wrote that net's
    label, i.e. ``net`` is in ``labelled_nets``, and ``False`` when its route
    drew none, #8617), a port with no reported geometry, and a port whose
    drawn layer has no PDK label-layer convention (both ``labelled``
    ``False``). ``placement["net"]`` is the text written: the entry's
    ``label_text`` when the caller named an interface spelling (#8617).

    ``router_labels`` is ``False`` for a declare-only request (#11244), where
    no route will ever carry the net's label: a ``router_labelled`` pin is
    then not a promotion of a router label but an ordinary pin, labelled at
    its own port geometry like any other.
    """
    net_label = entry["net"]
    where = f"pin '{net_label}' (block '{entry['block']}' port '{entry['port']}')"
    if not entry.get("label", True):
        notes.append(
            f"{where} is outside the declared interface -- no label was written"
        )
        return False, None
    if router_labels and entry.get("router_labelled"):
        # #2881: promotion of a connectivity[]-wired net -- the router
        # already labels it; a second kdb.Text would be a duplicate.
        if net_label not in labelled_nets:
            notes.append(
                f"{where} is also wired by a connectivity[] net of the same "
                "name, but that net's route wrote no label (no leg was drawn, "
                "or its plane has no PDK label-layer convention) -- the pin "
                "was not labelled"
            )
            return False, None
        notes.append(
            f"{where} is also wired by a connectivity[] net of the same name -- "
            "reported in ports[] only; its label is supplied by the router, no "
            "duplicate label was written"
        )
        return True, None
    if not _port_has_geometry(port):
        notes.append(
            f"{where} has no reported {{x_um, y_um, layer}} geometry -- it was "
            "not labelled"
        )
        return False, None
    draw_layer = (port["layer"]["layer"], port["layer"]["datatype"])
    pin_label_layer = resolve_label_layer(variant, draw_layer)
    if pin_label_layer is None:
        notes.append(
            f"{where} is on layer {draw_layer[0]}/{draw_layer[1]}, which has no "
            "PDK label-layer convention `klt extract` recognises -- the pin was "
            "not labelled, so it will not survive as a named .SUBCKT pin "
            "after extraction"
        )
        return False, None
    offset = offsets_um[entry["block"]]
    placement = {
        "net": entry.get("label_text", net_label),
        "x_um": port["x_um"] + offset["x"],
        "y_um": port["y_um"] + offset["y"],
        "layer": pin_label_layer,
    }
    return True, placement


def attach_pin_name(
    pin_entry: dict[str, Any], entry: dict[str, Any], net: str, index: int
) -> None:
    """Copy ``request.pins[index].name`` (#9522) onto the parsed entry.

    Absent or ``null`` leaves the entry unnamed, so its port is addressed by
    its ``net``; anything but a non-empty string is an application error."""
    name = entry.get("name")
    if name is None:
        return
    if not isinstance(name, str) or not name:
        raise GenComposeError(
            f"request.pins[{index}] (net '{net}').name must be a non-empty "
            "string when given"
        )
    pin_entry["name"] = name


def promoted_port_name(pin: dict[str, Any]) -> str:
    """The name a ``pins[]`` entry's port is addressed by in ``ports[]``: its
    own ``name`` (#9522) when it stated one, else the ``label_text`` an
    interface mapping gave it (#8617), else its ``net``."""
    return pin.get("name") or pin.get("label_text") or pin["net"]


def check_pin_names(pins: list[dict[str, Any]]) -> None:
    """Reject a ``pins[].name`` that repeats a name another entry promotes.

    Two promoted ports of one composed cell cannot share a name: one level up
    the parent resolves a port by that name alone, so the second would
    silently replace the first. Entries that name nothing keep the
    pre-#9522 behaviour -- two unnamed entries for one ``net`` still both
    appear, with the note :func:`promote_composed_ports` emits -- so this is
    an error only where a caller *stated* the colliding name.
    """
    first_named_index: dict[str, tuple[int, dict[str, Any]]] = {}
    for index, pin in enumerate(pins):
        name = promoted_port_name(pin)
        earlier = first_named_index.get(name)
        if earlier is not None and ("name" in pin or "name" in earlier[1]):
            raise GenComposeError(
                f"request.pins[{index}] (net '{pin['net']}') promotes the "
                f"name '{name}', which request.pins[{earlier[0]}] (net "
                f"'{earlier[1]['net']}') already promotes -- every promoted "
                "port needs a name of its own to be addressable by name one "
                "level up; give the second entry a distinct 'name'"
            )
        if earlier is None:
            first_named_index[name] = (index, pin)


def promote_composed_ports(
    promoted_pins: list[dict[str, Any]],
    blocks: dict[str, dict[str, Any]],
    offsets_um: dict[str, dict[str, float]],
    port_request_plans: dict[int, dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Build the composed cell's own ``ports[]`` from the request's ``pins[]``
    (#1189), in the composed (post-placement) coordinate frame.

    ``pins[]`` (#210) is already exactly the statement "promote this
    sub-block port to a top-level pin of the composed cell" -- it is what
    writes the port's ``kdb.Text`` net label into the composed GDS. So it is
    also the right, *declared* source for the composed cell's own ports: a
    port a caller named in ``pins[]`` is addressable by name from the level
    above (``connectivity[].pins[].port``), and nothing else is silently
    exposed. Auto-promoting every sub-block port instead would both flood the
    parent with internal terminals and collide names across blocks (two
    ``mos_array`` blocks both report ``U0_D``).

    Each promoted port carries the port's own ``layer``/``width_um``/
    ``direction_deg`` (already orientation-corrected by :func:`_parse_blocks`)
    with its ``x_um``/``y_um`` translated by its block's ``offset_um``, so the
    shape matches ``klt gen``'s own ``ports[]`` entries exactly and needs no
    translation to be consumed as a block one level up. ``net`` is the
    ``pins[]`` entry's own ``net`` -- the same string labelled into the GDS,
    so the composed cell's net, its drawn label, and the name ``klt extract``
    recovers all agree. ``name`` is the address the level above dials
    (:func:`promoted_port_name`): the entry's ``name`` when it stated one
    (#9522), else its interface ``label_text`` (#8617), else ``net``.
    ``block``/``port`` additionally record which sub-block port each one came
    from.

    One net may be promoted at several points of the composed cell (a rail
    reachable from either side) -- each ``pins[]`` entry becomes its own
    ``ports[]`` entry, addressable one level up under its own ``name``. Only
    entries that *share* a name get the repeat note below, since the parent
    resolves a port by name alone and keeps just one of them. A ``request``
    that states ``direction_deg`` (#9522) replaces the inherited direction so
    the parent-level router knows which side of the cell the port faces.

    A port with no reported ``{x_um, y_um, layer}`` geometry
    (:func:`_port_has_geometry`) cannot be promoted -- there is no position to
    report -- and is skipped with a note; the same note the label path already
    emits covers why. Returns ``(ports, notes)``.
    """
    ports: list[dict[str, Any]] = []
    notes: list[str] = []
    seen: set[str] = set()
    for pin_index, entry in enumerate(promoted_pins):
        net_label = entry["net"]
        block_id = entry["block"]
        port_name = entry["port"]
        port = blocks[block_id]["ports"].get(port_name)
        if not _port_has_geometry(port):
            continue  # the pins[] label path already noted the missing geometry
        name = promoted_port_name(entry)
        if name in seen:
            notes.append(
                f"pin '{net_label}' (block '{block_id}' port '{port_name}') "
                "repeats a net name already promoted into the composed cell's "
                "own ports[] -- only the first is addressable by name if this "
                "response is reused as a blocks[].generator_report"
            )
        seen.add(name)
        offset = offsets_um[block_id]
        ports.append(
            {
                "name": name,
                "net": net_label,
                "layer": port["layer"],
                "x_um": port["x_um"] + offset["x"],
                "y_um": port["y_um"] + offset["y"],
                "width_um": port.get("width_um"),
                "direction_deg": port.get("direction_deg"),
                "block": block_id,
                "port": port_name,
            }
        )
        plan = (port_request_plans or {}).get(pin_index)
        if plan is not None:  # pins[].request (#3971): report the achieved spot
            ports[-1]["x_um"] = plan["achieved"]["x_um"]
            ports[-1]["y_um"] = plan["achieved"]["y_um"]
            if "direction_deg" in plan["achieved"]:
                ports[-1]["direction_deg"] = plan["achieved"]["direction_deg"]
            ports[-1]["requested"] = plan["requested"]
            ports[-1]["achieved"] = plan["achieved"]
    return ports, notes


def _label_promoted_pins(
    promoted_pins: list[dict[str, Any]],
    blocks: dict[str, dict[str, Any]],
    offsets_um: dict[str, dict[str, float]],
    variant: Any,
    port_request_plans: dict[int, dict[str, Any]],
    routed_geometry: list[dict[str, Any]],
    notes: list[str],
    labelled_nets: set[str],
    *,
    router_labels: bool = True,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Label every ``pins[]`` entry (#210); returns ``(label placements,
    response pins)``. ``labelled_nets`` are the nets whose route wrote a label.

    ``router_labels`` is ``False`` for a declare-only request (#11244): no
    route exists to label a ``connectivity[]``-wired pin, so such a pin is
    labelled at its own port like any other.

    An entry with a planned ``request`` (#3971) is labelled at its achieved
    coordinate, its stub is appended to ``routed_geometry`` (drawn by
    :func:`_write_composed_gds` like any other path), and its response entry
    reports ``requested`` / ``achieved``. A plan with no stub (a request that
    states only ``direction_deg``, #9522) reports the same two fields and
    draws nothing.
    """
    pin_placements: list[dict[str, Any]] = []
    response_pins: list[dict[str, Any]] = []
    for pin_index, entry in enumerate(promoted_pins):
        block_id = entry["block"]
        port = blocks[block_id]["ports"].get(entry["port"])
        plan = port_request_plans.get(pin_index)
        if plan is not None:
            port = {
                **port,
                "x_um": plan["achieved"]["x_um"] - offsets_um[block_id]["x"],
                "y_um": plan["achieved"]["y_um"] - offsets_um[block_id]["y"],
            }
        labelled, placement = plan_pin_label(
            entry,
            port,
            variant,
            offsets_um,
            notes,
            labelled_nets,
            router_labels=router_labels,
        )
        if placement is not None:
            pin_placements.append(placement)
        response_pin: dict[str, Any] = {
            "net": entry["net"],
            "block": block_id,
            "port": entry["port"],
            "labelled": labelled,
        }
        if plan is not None:
            response_pin["requested"] = plan["requested"]
            response_pin["achieved"] = plan["achieved"]
            stub = plan["stub"]
            if stub is not None:
                routed_geometry.append(
                    {
                        "net": entry["net"],
                        "points_um": stub["points_um"],
                        "width_um": stub["width_um"],
                        "via_drops": [],
                        "stub_widen": [],
                        "route_layer": stub["layer"],
                        "label_layer": None,
                        "label": False,
                    }
                )
        response_pins.append(response_pin)
    return pin_placements, response_pins
