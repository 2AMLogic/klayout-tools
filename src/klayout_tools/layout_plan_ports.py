"""Layout-plan ports, ring binding, group parameters and routing diagnostics."""

from __future__ import annotations

import math
import re
from functools import partial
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
from .verified_compaction import compact_composition, lvs_reference
from .verified_compaction_problem import CompactionInputs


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
    ``cap_array`` is solved from the digest capacitor's ``A``/``P`` instead --
    see :func:`cap_plate_from_digest`.
    """
    if generator == "cap_array":
        return cap_plate_from_digest(device_params)[0]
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


#: Relative tolerance under which a negative plate discriminant counts as
#: zero: a square plate's ``s*s - 4*A`` is exactly 0 in exact arithmetic but
#: may round a hair negative for a non-integer side.
_PLATE_DISCRIMINANT_REL_TOL = 1e-9


def cap_plate_from_digest(
    device_params: dict[str, Any],
) -> tuple[dict[str, float], str | None]:
    """Solve a ``cap_array`` unit plate from a digest capacitor's ``A``/``P``.

    ``netlist_normalize`` carries a subcircuit-call capacitor's ``W``/``L``
    onto ``A = W*L`` and ``P = 2*(W+L)`` and the digest keeps only that pair,
    so the plate is solved back from it: ``w + h = P/2`` and ``w*h = A`` give
    ``w, h = (s -+ sqrt(s*s - 4*A)) / 2`` with ``s = P/2``. The larger root
    is returned as ``plate_w_um`` -- the digest does not record which of
    ``W``/``L`` was which, so that assignment is the documented convention
    (issue #8615).

    Returns ``(params, None)`` when a plate is derivable, else ``({}, reason)``:
    a non-positive or missing ``A``/``P`` (KLayout's "unset" zero for a bare
    ``C1 n1 n2 <farads>`` card, or a class whose digest exposes neither) or a
    pair no rectangle has (``A`` above the square's ``(P/4)**2``). The caller
    keeps the generator default and surfaces ``reason`` in ``warnings[]``.
    """
    area = device_params.get("A")
    perimeter = device_params.get("P")
    if not (is_number(area) and is_number(perimeter)) or area <= 0 or perimeter <= 0:
        return {}, (
            f"the netlist capacitor reports A={area!r}, P={perimeter!r}, "
            "which carries no plate geometry"
        )
    half = perimeter / 2.0
    discriminant = half * half - 4.0 * area
    if discriminant < -_PLATE_DISCRIMINANT_REL_TOL * half * half:
        return {}, (
            f"the netlist capacitor reports A={area!r}, P={perimeter!r}, "
            "which no rectangle has"
        )
    root = math.sqrt(max(discriminant, 0.0))
    return {"plate_w_um": (half + root) / 2.0, "plate_h_um": (half - root) / 2.0}, None


def cap_array_draws_bank(params: dict[str, Any]) -> bool:
    """True when a ``cap_array`` group's ``params`` draw one shared-plate bank
    -- ``connect="parallel"`` or ``stack`` > 1 -- rather than ``num``
    independent unit capacitors. A bank is *one* two-terminal netlist device
    of ``num x C_unit``, so its netlist ``A``/``P`` describe the whole bank,
    not the unit plate the generator sizes (issue #8615)."""
    stack = params.get("stack", 1)
    return params.get("connect") == "parallel" or (is_number(stack) and stack > 1)


def derive_group_size_params(
    group: dict[str, Any],
    digest_devices_by_key: dict[tuple[str, str], dict[str, Any]],
    overrides: dict[str, Any],
) -> tuple[dict[str, float], list[str]]:
    """Fold the netlist-derived sizing of every device a ``device_groups[]``
    entry declares into one ``klt gen`` param dict, plus the ``warnings[]``
    that fold produces (``layout_plan_execute``'s scope decision 1).

    The first device to report a parameter wins; a later device that disagrees
    adds a warning. A ``cap_array`` group's plate is solved from the digest
    capacitor's ``A``/``P`` (:func:`cap_plate_from_digest`); when nothing is
    derivable, or the group draws a bank (:func:`cap_array_draws_bank` of
    ``overrides`` -- the netlist device is the whole bank), the generator
    default stays and a ``warnings[]`` entry says so (issue #8615). A bank
    that already sets both ``plate_w_um`` and ``plate_h_um`` in ``overrides``
    has nothing left to default, so it gets no such entry (issue #8642).
    """
    warnings: list[str] = []
    derived: dict[str, float] = {}
    # A bank is *one* two-terminal netlist device of `num x C_unit`: its
    # `A`/`P` describe the whole bank, not the unit plate -- derive nothing,
    # and warn once per group (below) when it declares a device that has not
    # already set both plate keys in `overrides`.
    cap_bank = group["generator"] == "cap_array" and cap_array_draws_bank(overrides)
    saw_digest_device = False

    for device_ref in group["devices"]:
        key = (device_ref["name"], device_ref["device_class"])
        digest_device = digest_devices_by_key.get(key)
        if digest_device is None:
            continue
        saw_digest_device = True
        if group["generator"] == "cap_array":
            # `_netlist_derived_size_params` knows this branch too; the
            # solve's reason is needed for the warning, so call its source.
            size_params, plate_problem = (
                ({}, None)
                if cap_bank
                else cap_plate_from_digest(digest_device["params"])
            )
            if plate_problem is not None:
                warnings.append(
                    f"device_groups (id '{group['id']}'): plate size not derived "
                    f"for cap_array device '{device_ref['name']}' -- "
                    f"{plate_problem}; the generator default (or a params "
                    "override) applies"
                )
        else:
            size_params = _netlist_derived_size_params(
                group["generator"], digest_device["params"]
            )
        for gen_param, value in size_params.items():
            if gen_param not in derived:
                derived[gen_param] = value
            elif abs(derived[gen_param] - value) > 1e-9:
                warnings.append(
                    f"device_groups (id '{group['id']}'): devices disagree on "
                    f"netlist-derived '{gen_param}' (device '{device_ref['name']}' "
                    f"reports {value}, an earlier device in this group already "
                    f"resolved {derived[gen_param]}) -- using {derived[gen_param]}"
                )

    if (
        cap_bank
        and saw_digest_device
        and not ("plate_w_um" in overrides and "plate_h_um" in overrides)
    ):
        warnings.append(
            f"device_groups (id '{group['id']}'): plate size not derived from "
            "the netlist -- cap_array with connect='parallel' or stack > 1 "
            "draws its declared device(s) as one shared-plate bank whose A/P "
            "describe the whole bank, not a unit plate; set "
            "params.plate_w_um/plate_h_um explicitly (the generator default "
            "applies otherwise)"
        )
    return derived, warnings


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
    """Promote each interface port net to a labelled top-level pin
    on its first resolved device port (#4966); returns ``(pins, warnings)``.
    A port net with no resolved device port gets a warning and no label."""
    pins: list[dict[str, str]] = []
    warnings: list[str] = []
    for name in port_label_texts(digest) or {}:
        resolved = net_pins.get(name)
        if not resolved:
            warnings.append(
                f"netlist port '{name}' has no mapped device port -- "
                "no pin label is written for it"
            )
            continue
        pins.append(
            {
                "net": name,
                "block": resolved[0]["block"],
                "port": resolved[0]["port"],
            }
        )
    return pins, warnings


def port_label_texts(digest: dict[str, Any]) -> dict[str, str] | None:
    """``{port net: text its GDS label carries}`` for the selected circuit
    (#8617), or ``None`` when no interface information is available.

    The key is the digest's canonical net name -- what connectivity, routing
    overrides and every JSON field use. The value is the spelling the
    ``.subckt`` header wrote (``port_name``), so the written block reads like
    its own netlist; a digest that predates ``port_name`` falls back to the
    canonical name. Only these nets are labelled in the stream: an internal
    net is routed but not named. A resolved zero-port header gives an empty
    mapping. A flat netlist with no pin information keeps its route labels.
    """
    if digest.get("has_declared_interface"):
        return {
            net["name"]: net["port_name"]
            for net in digest["nets"]
            if "port_name" in net
        }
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
    netlist: dict[str, Any],
    *,
    placement_only: bool = False,
    compaction: CompactionInputs | None = None,
) -> dict[str, Any]:
    """``gen_compose.compose`` of ``compose_request`` with the circuit's own
    port list as the block's interface labels (#8617); a composition failure is
    re-raised as ``error`` (the caller's own exception class).

    A placement-only request (issue #11244) leaves every derived net
    unrouted by design, so it skips :func:`retry_partial_route`: there is no
    partial route to repair, and the verification it runs (LVS against an
    unrouted layout) could only reject.

    ``compaction`` (issue #11307, ``options.compact: true``) sends the request
    through :func:`klayout_tools.verified_compaction.compact_composition`
    instead: this path composes the baseline and every candidate alike."""
    compose_trial = partial(compose, interface_labels=port_label_texts(digest))

    def route(request: dict[str, Any], directory: str | None) -> dict[str, Any]:
        baseline = compose_trial(request, directory)
        if baseline["unrouted_nets"] and not placement_only:
            from .layout_plan_route_fallback import retry_partial_route

            return retry_partial_route(
                request, baseline, directory, netlist, compose_trial
            )
        return baseline

    try:
        if compaction is None:
            return route(compose_request, request_dir)
        return compact_composition(
            compose_request,
            request_dir,
            route,
            inputs=compaction,
            reference=lvs_reference(netlist, request_dir),
            error=error,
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
