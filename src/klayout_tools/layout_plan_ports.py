"""Layout-plan ports, ring binding, group parameters and routing diagnostics."""

from __future__ import annotations

import re
from typing import Any

from ._jsonnum import is_number
from .gen_compose import GenComposeError, compose
from .layout_plan_flavors import (
    _MOS_FLAVOR_GENERATORS as _MOS_FLAVOR_GENERATORS,
)
from .layout_plan_flavors import (
    apply_derived_flavors as apply_derived_flavors,
)
from .layout_plan_flavors import (
    apply_mos_flavor as apply_mos_flavor,
)
from .layout_plan_flavors import (
    apply_resistor_flavor as apply_resistor_flavor,
)


def device_owned_port_names(ports: list[dict[str, Any]], suffix: str) -> list[str]:
    """Every ``ports[]`` entry whose name ends with ``_<suffix>``, in the
    order ``generate()`` reported them -- see the module docstring's scope
    decision 3 for why this is generator-agnostic (no hardcoded name
    prefix) and why it degrades gracefully (rather than mis-binding) for a
    port-naming shape it does not expect (e.g. ``mos_array``'s
    ``finger_topology: "series"`` mode).
    """
    marker = f"_{suffix}"
    return [
        port["name"]
        for port in ports
        if isinstance(port, dict)
        and isinstance(port.get("name"), str)
        and port["name"].endswith(marker)
    ]


#: Generators whose ``klt gen`` params accept ``gate_contact`` (each reads
#: ``params["gate_contact"]`` in ``gen_describe.py``) and whose digest gate
#: terminal is ``G``.
GATE_CONTACT_GENERATORS = frozenset({"mos_array", "diff_pair", "esd_device"})


def derive_gate_contact(
    group: dict[str, Any],
    digest: dict[str, Any],
    digest_devices_by_key: dict[tuple[str, str], dict[str, Any]],
) -> bool:
    """True when any device the group declares has its gate (``G``) terminal
    on a net with >= 2 terminal connections or on a subckt port
    (``is_pin``) -- such a gate needs a contact + metal pad, because the
    router cannot reach a bare-poly gate (#5093)."""
    if group["generator"] not in GATE_CONTACT_GENERATORS:
        return False
    nets_by_name = {net["name"]: net for net in digest["nets"]}
    for device_ref in group["devices"]:
        digest_device = digest_devices_by_key.get(
            (device_ref["name"], device_ref["device_class"])
        )
        if digest_device is None:
            continue
        net = nets_by_name.get(digest_device["terminals"].get("G"))
        if net is not None and (net.get("is_pin") or len(net["terminals"]) >= 2):
            return True
    return False


def apply_gate_contact(
    resolved: dict[str, Any],
    group: dict[str, Any],
    digest: dict[str, Any] | None,
    digest_devices_by_key: dict[tuple[str, str], dict[str, Any]],
    overrides: dict[str, Any],
) -> list[str]:
    """Set ``resolved["gate_contact"]`` when derived (#5093); return any
    warning. Explicit ``overrides`` still win when layered on afterwards."""
    if digest is None or not derive_gate_contact(group, digest, digest_devices_by_key):
        return []
    resolved["gate_contact"] = True
    if "gate_contact" in overrides:
        return []
    return [gate_contact_warning(group["id"])]


#: Digest dimensions accepted by each generator, in micrometres.
_SIZE_PARAM_TARGETS: dict[str, dict[str, str]] = {
    "mos_array": {"L": "l_um", "W": "w_um"},
    "diff_pair": {"L": "l_um", "W": "w_um"},
    "esd_device": {"L": "l_um", "W": "finger_width_um"},
    "res_array": {"L": "length_um", "W": "width_um"},
}


def _netlist_derived_size_params(
    generator: str, device_params: dict[str, Any]
) -> dict[str, float]:
    """Map positive digest dimensions to generator parameters.

    KLayout reports zero for the unspecified L and W of a bare SPICE resistor.
    Omitting those dimensions lets the generator apply its geometry defaults.
    """
    targets = _SIZE_PARAM_TARGETS.get(generator)
    if not targets:
        return {}
    resolved: dict[str, float] = {}
    for digest_key, gen_param in targets.items():
        value = device_params.get(digest_key)
        value_is_number = is_number(value)
        if value_is_number and value > 0:
            resolved[gen_param] = float(value)
    return resolved


def diff_pair_leg_error(
    group: dict[str, Any],
    digest_devices_by_key: dict[tuple[str, str], dict[str, Any]],
    *,
    mirror: bool,
) -> str | None:
    """Reject a repeated MOS, folded fingers or shorted differential inputs.

    The mirror form may share a gate when the two drains are distinct and one
    is tied to that gate. Other generators use their own terminal conventions.
    """
    if group["generator"] != "diff_pair" or len(group["devices"]) < 2:
        return None
    resolved = [
        (
            device_ref["name"],
            digest_devices_by_key.get((device_ref["name"], device_ref["device_class"])),
        )
        for device_ref in group["devices"]
    ]
    for index, (name_i, device_i) in enumerate(resolved):
        for name_j, device_j in resolved[index + 1 :]:
            if device_i is None or device_j is None:
                # An unresolvable device reference is Phase B's own
                # validation error (exit 1, "does not resolve"); skip it
                # here exactly like derive_gate_contact does.
                continue
            left, right = device_i["terminals"], device_j["terminals"]
            shared = {
                t: left[t]
                for t in ("G", "D")
                if left.get(t) is not None and left.get(t) == right.get(t)
            }
            if (
                mirror
                and shared.keys() == {"G"}
                and shared["G"] in (left.get("D"), right.get("D"))
            ):
                continue
            if shared:
                terminals = " and ".join(
                    f"terminal {t} on net '{net}'" for t, net in shared.items()
                )
                return (
                    f"device_groups (id '{group['id']}'): declared diff_pair "
                    f"devices '{name_i}' and '{name_j}' are not electrically "
                    f"distinct legs -- they share {terminals}. Differential "
                    "inputs need separate gates and drains. A current mirror "
                    "may share its diode-connected gate with params.mirror=true. "
                    "Declare one digest device per leg, write the matched pair "
                    "with no nf (or nf=1) and let params.splits "
                    "do the folding -- or drive klt gen-compose directly with "
                    "explicit connectivity[] (see "
                    "docs/cli/layout-plan-execute.md)."
                )
    return None


def extract_raw_params_by_id(request: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """``{device_groups[].id: device_groups[].params}`` read from the
    **original** request, not the validated response.

    :func:`klayout_tools.layout_plan.validate_layout_plan`'s own response
    deliberately echoes only the fields it validates in detail (``id``,
    ``generator``, ``topology``, ``devices``, ``encloses``) -- ``params`` is
    checked for JSON-object shape only and not echoed back, so this module
    reads it from ``request`` directly (already known well-typed, since it
    passed Phase B's own validation) rather than trying to smuggle it
    through the validated response.
    """
    raw_groups = request.get("device_groups")
    if not isinstance(raw_groups, list):
        return {}
    result: dict[str, dict[str, Any]] = {}
    for raw_group in raw_groups:
        if not isinstance(raw_group, dict):
            continue
        group_id = raw_group.get("id")
        params = raw_group.get("params")
        if isinstance(group_id, str) and isinstance(params, dict):
            result[group_id] = params
    return result


def gate_contact_warning(group_id: str) -> str:
    return (
        f"device_groups (id '{group_id}'): derived params.gate_contact=true "
        "because a declared device's gate net has >= 2 terminal connections "
        "or is a subckt port"
    )


def port_pins(
    digest: dict[str, Any],
    net_pins: dict[str, list[dict[str, str]]],
) -> tuple[list[dict[str, str]], list[str]]:
    """Promote each subckt port net (``is_pin``) to a labelled top-level pin
    on its first resolved device port (#4966); returns ``(pins, warnings)``.
    A port net with no resolved device port gets a warning and no label."""
    pins: list[dict[str, str]] = []
    warnings: list[str] = []
    for net in digest["nets"]:
        if not net.get("is_pin"):
            continue
        resolved = net_pins.get(net["name"])
        if not resolved:
            warnings.append(
                f"netlist port '{net['name']}' has no mapped device port -- "
                "no pin label is written for it"
            )
            continue
        pins.append(
            {
                "net": net["name"],
                "block": resolved[0]["block"],
                "port": resolved[0]["port"],
            }
        )
    return pins, warnings


def port_label_texts(digest: dict[str, Any]) -> dict[str, str] | None:
    """``{port net: text its GDS label carries}`` for the selected circuit
    (#8617), or ``None`` when it declares no ports.

    The key is the digest's canonical net name -- what connectivity, routing
    overrides and every JSON field use. The value is the spelling the
    ``.subckt`` header wrote (``port_name``), so the written block reads like
    its own netlist; a digest that predates ``port_name`` falls back to the
    canonical name. Only these nets are labelled in the stream: an internal
    net is routed but not named. A circuit with no ports (a flat netlist) has
    no interface to restrict to, so ``None`` leaves every routed net labelled.
    """
    texts = {
        net["name"]: net.get("port_name") or net["name"]
        for net in digest["nets"]
        if net.get("is_pin")
    }
    return texts or None


def compose_with_ports(
    compose_request: dict[str, Any],
    digest: dict[str, Any],
    request_dir: str | None,
    error: type[Exception],
) -> dict[str, Any]:
    """``gen_compose.compose`` of ``compose_request`` with the circuit's own
    port list as the block's interface labels (#8617); a composition failure is
    re-raised as ``error`` (the caller's own exception class)."""
    try:
        return compose(
            compose_request, request_dir, interface_labels=port_label_texts(digest)
        )
    except GenComposeError as exc:
        raise error(f"composition failed: {exc}") from exc


_UNROUTED_NOTE_RE = re.compile(
    r"^net '(?P<net>.*)' could not be routed: (?P<reason>.*)$"
)


def unrouted_reasons(composed: dict[str, Any]) -> list[dict[str, str]]:
    """``[{"net", "reason"}]`` parsed from ``compose()``'s
    ``drc_hints.notes`` ``net '<n>' could not be routed: <reason>`` entries
    (#4966), so a caller sees why a net is in ``unrouted_nets[]``."""
    reasons: list[dict[str, str]] = []
    for note in (composed.get("drc_hints") or {}).get("notes") or []:
        match = _UNROUTED_NOTE_RE.match(note) if isinstance(note, str) else None
        if match:
            reasons.append({"net": match["net"], "reason": match["reason"]})
    return reasons


def bind_ring_nets(
    device_groups: list[dict[str, Any]],
    generated: dict[str, dict[str, Any]],
    net_pins: dict[str, list[dict[str, str]]],
    warnings: list[str],
) -> None:
    """Group-level tap/ring nets (#5095): a group declaring ``net`` binds its
    ring to that digest net via its first generated port (the ring is one
    closed conductor; routing all four TAP_* ports would only wire it to
    itself)."""
    for group in device_groups:
        ring_net = group.get("net")
        if ring_net is None:
            continue
        names = [
            p["name"]
            for p in generated[group["id"]].get("ports") or []
            if isinstance(p, dict) and isinstance(p.get("name"), str)
        ]
        if not names:
            warnings.append(
                f"device_groups (id '{group['id']}'): generator "
                f"'{group['generator']}' reported no ports, so net "
                f"'{ring_net}' cannot be bound to the ring"
            )
            continue
        pin = {"block": group["id"], "port": names[0]}
        if pin not in net_pins.setdefault(ring_net, []):
            net_pins[ring_net].append(pin)
