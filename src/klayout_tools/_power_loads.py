"""Pad and per-instance current model validation for power analysis."""

from __future__ import annotations

from typing import Any

from ._paths import reject_unknown_keys
from ._power_spec import PowerError, _parse_nonneg_float, _require_number

_PAD_KEYS = ("name", "net", "x_um", "y_um", "voltage_v")
_CURRENT_MODEL_KEYS = ("supply_net", "ground_net", "vdd_v", "instances")
_INSTANCE_KEYS = (
    "name",
    "supply_net",
    "ground_net",
    "x_um",
    "y_um",
    "current_a",
    "activity",
)
_ACTIVITY_KEYS = ("toggle_rate_hz", "capacitance_f", "vdd_v")


def _validate_pads(
    spec: dict[str, Any], spec_path: str, power_nets: list[str]
) -> list[dict[str, Any]]:
    """Validate the (optional) ``pads`` array: where each power net's supply
    is actually delivered. Without at least one pad on a net, that net has no
    DC path to a source and no operating point to solve for -- see
    ``docs/cli/power.md``."""
    raw = spec.get("pads", [])
    if raw is None:
        raw = []
    if not isinstance(raw, list):
        raise PowerError(f"spec '{spec_path}': 'pads' must be an array")

    pads: list[dict[str, Any]] = []
    names: list[str] = []
    for i, entry in enumerate(raw):
        field = f"pads[{i}]"
        if not isinstance(entry, dict):
            raise PowerError(f"spec '{spec_path}': {field} must be a JSON object")
        reject_unknown_keys(entry, _PAD_KEYS, spec_path, field, PowerError)
        if "net" not in entry:
            raise PowerError(f"spec '{spec_path}': {field} missing 'net'")
        net = str(entry["net"])
        if net not in power_nets:
            raise PowerError(
                f"spec '{spec_path}': {field}.net {net!r} is not one of "
                f"'power_nets' ({', '.join(power_nets)})"
            )
        name = str(entry.get("name", f"pad{i}"))
        if name in names:
            raise PowerError(f"spec '{spec_path}': duplicate pad name {name!r}")
        names.append(name)
        pads.append(
            {
                "name": name,
                "net": net,
                "x_um": _require_number(entry, "x_um", spec_path, field),
                "y_um": _require_number(entry, "y_um", spec_path, field),
                "voltage_v": _require_number(entry, "voltage_v", spec_path, field),
            }
        )
    return pads


def _validate_activity(
    entry: dict[str, Any],
    spec_path: str,
    field: str,
    default_vdd_v: float | None,
) -> float:
    """Compute one instance's ``activity``-mode current: a synthesis/P&R
    switching-activity estimate -- toggle rate * capacitance * Vdd -- rather
    than a caller-supplied static ``current_a`` (issue #1320, Phase 2 of epic
    #712's power/IR-drop + EM signoff, additive to Phase 1b's static-only
    model; see ``docs/cli/power.md``'s "Activity-weighted current mode").

    This is the standard average-current estimate a synthesis/P&R tool's own
    switching-activity report already implies: a node that transitions at
    ``toggle_rate_hz`` moves ``capacitance_f`` of charge to/from ``vdd_v``
    that many times a second, so its average current is
    ``toggle_rate_hz * capacitance_f * vdd_v`` (equivalently, dynamic power
    ``C * V^2 * f`` divided by ``V``). Every quantity is a magnitude (`>= 0`),
    matching the existing static ``current_a``'s own sign convention -- the
    instance's ``supply_net``/``ground_net`` decide which way the current
    actually flows, not this computation.
    """
    activity = entry["activity"]
    if not isinstance(activity, dict):
        raise PowerError(f"spec '{spec_path}': {field}.activity must be a JSON object")
    reject_unknown_keys(
        activity, _ACTIVITY_KEYS, spec_path, f"{field}.activity", PowerError
    )
    activity_field = f"{field}.activity"

    toggle_rate_hz = _require_number(
        activity, "toggle_rate_hz", spec_path, activity_field
    )
    if toggle_rate_hz < 0:
        raise PowerError(
            f"spec '{spec_path}': {activity_field}.toggle_rate_hz must be >= 0 "
            f"(got {toggle_rate_hz!r})"
        )

    capacitance_f = _require_number(
        activity, "capacitance_f", spec_path, activity_field
    )
    if capacitance_f < 0:
        raise PowerError(
            f"spec '{spec_path}': {activity_field}.capacitance_f must be >= 0 "
            f"(got {capacitance_f!r})"
        )

    if "vdd_v" in activity:
        vdd_v = _require_number(activity, "vdd_v", spec_path, activity_field)
    elif default_vdd_v is not None:
        vdd_v = default_vdd_v
    else:
        raise PowerError(
            f"spec '{spec_path}': {activity_field} has no 'vdd_v' and "
            "'current_model.vdd_v' sets no default"
        )
    if vdd_v < 0:
        raise PowerError(
            f"spec '{spec_path}': {activity_field}.vdd_v must be >= 0 (got {vdd_v!r})"
        )

    return toggle_rate_hz * capacitance_f * vdd_v


def _resolve_instance_current(
    entry: dict[str, Any], spec_path: str, field: str, default_vdd_v: float | None
) -> tuple[float, str]:
    has_current_a = "current_a" in entry
    has_activity = "activity" in entry
    if has_current_a and has_activity:
        raise PowerError(
            f"spec '{spec_path}': {field} sets both 'current_a' and "
            "'activity' -- an instance's current comes from exactly one "
            "current source, not both"
        )
    if has_activity:
        current_a = _validate_activity(entry, spec_path, field, default_vdd_v)
        current_source = "activity"
    elif has_current_a:
        current_a = _require_number(entry, "current_a", spec_path, field)
        current_source = "static"
    else:
        raise PowerError(
            f"spec '{spec_path}': {field} missing 'current_a' (a static "
            "instance current) or 'activity' (an activity-weighted "
            "current model -- see docs/cli/power.md)"
        )
    if current_a < 0:
        raise PowerError(
            f"spec '{spec_path}': {field}.current_a must be >= 0 (got "
            f"{current_a!r}) -- an instance's draw is a magnitude; the "
            "supply/ground sign convention is set by 'supply_net'/"
            "'ground_net'"
        )

    return current_a, current_source


def _validate_instance_entry(
    entry: Any,
    i: int,
    names: set[str],
    spec_path: str,
    power_nets: list[str],
    default_supply: str | None,
    default_ground: str | None,
    default_vdd_v: float | None,
) -> dict[str, Any]:
    field = f"current_model.instances[{i}]"
    if not isinstance(entry, dict):
        raise PowerError(f"spec '{spec_path}': {field} must be a JSON object")
    reject_unknown_keys(entry, _INSTANCE_KEYS, spec_path, field, PowerError)

    name = str(entry.get("name", f"inst{i}"))
    if name in names:
        raise PowerError(f"spec '{spec_path}': duplicate instance name {name!r}")
    names.add(name)

    supply_net = str(entry["supply_net"]) if "supply_net" in entry else default_supply
    if supply_net is None:
        raise PowerError(
            f"spec '{spec_path}': {field} has no 'supply_net' and "
            "'current_model.supply_net' sets no default"
        )
    ground_net = str(entry["ground_net"]) if "ground_net" in entry else default_ground
    for key, net in (("supply_net", supply_net), ("ground_net", ground_net)):
        if net is not None and net not in power_nets:
            raise PowerError(
                f"spec '{spec_path}': {field}.{key} {net!r} is not one of "
                f"'power_nets' ({', '.join(power_nets)})"
            )
    if ground_net == supply_net:
        raise PowerError(
            f"spec '{spec_path}': {field} draws from and returns to the "
            f"same net {supply_net!r}"
        )

    current_a, current_source = _resolve_instance_current(
        entry, spec_path, field, default_vdd_v
    )
    return {
        "name": name,
        "supply_net": supply_net,
        "ground_net": ground_net,
        "x_um": _require_number(entry, "x_um", spec_path, field),
        "y_um": _require_number(entry, "y_um", spec_path, field),
        "current_a": current_a,
        "current_source": current_source,
    }


def _validate_current_model(
    spec: dict[str, Any], spec_path: str, power_nets: list[str]
) -> list[dict[str, Any]] | None:
    """Validate the (optional) ``current_model``: what each instance draws,
    and from/to which nets. Returns ``None`` when the spec declares no
    current model at all (extraction-only, the Phase 1a behaviour), or a list
    of normalised instance records.

    Each instance sets exactly one of two additive current sources (issue
    #1320, Phase 2 of epic #712 -- see ``docs/cli/power.md``): a static
    ``current_a`` magnitude (Phase 1b, unchanged), or an ``activity`` object
    -- a switching-activity estimate (toggle rate * capacitance * Vdd, see
    ``_validate_activity``) an agent can derive straight from a synthesis/P&R
    tool's own activity report instead of hand-picking a static number. Both
    resolve to the same normalised ``current_a`` field every downstream solve
    step already consumes, so the static mode's own behaviour is unchanged.
    """
    raw = spec.get("current_model")
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise PowerError(f"spec '{spec_path}': 'current_model' must be a JSON object")
    reject_unknown_keys(
        raw, _CURRENT_MODEL_KEYS, spec_path, "current_model", PowerError
    )

    def _default_net(key: str) -> str | None:
        value = raw.get(key)
        if value is None:
            return None
        net = str(value)
        if net not in power_nets:
            raise PowerError(
                f"spec '{spec_path}': current_model.{key} {net!r} is not one of "
                f"'power_nets' ({', '.join(power_nets)})"
            )
        return net

    default_supply = _default_net("supply_net")
    default_ground = _default_net("ground_net")

    # `vdd_v` (issue #1320): a model-level default supply voltage for every
    # instance's ``activity`` block that omits its own -- the same
    # per-model-default-with-per-instance-override convention
    # `supply_net`/`ground_net` already use above.
    default_vdd_v = raw.get("vdd_v")
    if default_vdd_v is not None:
        default_vdd_v = _parse_nonneg_float(
            default_vdd_v, spec_path, "current_model.vdd_v"
        )

    instances_raw = raw.get("instances")
    if not isinstance(instances_raw, list) or not instances_raw:
        raise PowerError(
            f"spec '{spec_path}': 'current_model' must have a non-empty "
            "'instances' array"
        )

    names: set[str] = set()
    return [
        _validate_instance_entry(
            entry,
            i,
            names,
            spec_path,
            power_nets,
            default_supply,
            default_ground,
            default_vdd_v,
        )
        for i, entry in enumerate(instances_raw)
    ]
