"""Label planning for ``gen-compose``'s promoted ``pins[]`` entries.

``plan_pin_label`` decides how one ``pins[]`` entry is labelled (#210, #2881)
and, since #8617, whether a router-labelled pin really has a label written for
it. It lives here, moved out of ``gen_compose.py`` (which sits at its file-size
ratchet ceiling with no headroom) together with that change -- the same split
``gen_compose_draw`` and the earlier modules of this family took.
"""

from __future__ import annotations

from typing import Any

from .gen_compose_base import _port_has_geometry
from .gen_compose_routing import resolve_label_layer


def plan_pin_label(
    entry: dict[str, Any],
    port: Any,
    variant: Any,
    offsets_um: dict[str, dict[str, float]],
    notes: list[str],
    labelled_nets: set[str],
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
    """
    net_label = entry["net"]
    where = f"pin '{net_label}' (block '{entry['block']}' port '{entry['port']}')"
    if not entry.get("label", True):
        notes.append(
            f"{where} is outside the declared interface -- no label was written"
        )
        return False, None
    if entry.get("router_labelled"):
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
