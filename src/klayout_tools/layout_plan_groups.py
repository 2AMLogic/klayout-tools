"""``device_groups[]`` parsing and reference validation, split out of
``layout_plan.py`` to keep it under its file-size ceiling.

Two passes, matching the exit-code split documented in
:mod:`klayout_tools.layout_plan` ("Exit-code trichotomy"):

* :func:`parse_device_groups_shape` -- the structural (usage-error, exit 2)
  pass: shape and type checks, ``id`` uniqueness, enum membership.
* :func:`validate_device_group_references` -- the reference
  (application-error, exit 1) pass: does each ``devices``/``generator``/
  ``topology``/``encloses`` value actually resolve.

This is a leaf: it imports no generator table. The caller passes the set of
generator names it recognises as ``known_generators``, so the table stays
owned by ``layout_plan.py``. ``LayoutPlanError``/``LayoutPlanUsageError`` are
imported inside the functions that raise them, because ``layout_plan``
imports this module at load time.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Any, TypedDict

from .gen_compose_base import ORIENTATIONS as _ORIENTATIONS
from .layout_plan_fields import parse_group_net

#: Every ``device_groups[].topology`` value the spike's contract names
#: (spike section 2 field table). Membership here is a *shape* check
#: (usage error, exit 2) -- whether a given generator actually supports the
#: value is a separate *reference* check (application error, exit 1), see
#: :data:`_GENERATOR_TOPOLOGY_SUPPORT`.
_TOPOLOGY_VALUES = frozenset({"array", "common_centroid", "interdigitated", "single"})

#: Which ``device_groups[].topology`` values each generator actually
#: supports today, read directly from ``docs/cli/gen.md``'s own generator
#: sections (see the "Topology support" note in the
#: :mod:`klayout_tools.layout_plan` module docstring) --
#: ``mos_array``/``bjt_array``'s documented ``params.topology`` enum, and
#: ``diff_pair``'s always-common-centroid layout. Every other generator
#: this module recognises documents no ``topology`` concept at all, so it
#: maps to an empty set (any declared value is unsupported) rather than
#: being omitted -- an omitted key and an empty set behave identically via
#: ``.get(generator, frozenset())``, but listing every generator here
#: explicitly makes "no support yet" a reviewable statement about that
#: generator instead of an absence someone has to infer.
_GENERATOR_TOPOLOGY_SUPPORT: dict[str, frozenset[str]] = {
    "resistor_strip": frozenset(),
    "mos_array": frozenset({"array", "common_centroid"}),
    "res_array": frozenset(),
    "cap_array": frozenset(),
    "guard_ring": frozenset(),
    "diff_pair": frozenset({"common_centroid"}),
    "bjt_array": frozenset({"array", "common_centroid"}),
    "bond_pad": frozenset(),
    "diode": frozenset(),
    "esd_device": frozenset(),
    "well_island": frozenset(),
}


class DeviceReference(TypedDict):
    """One normalised ``device_groups[].devices`` entry: ``device_class`` is
    ``None`` for the bare-string form (resolved later, and only when the name
    is unambiguous across classes)."""

    name: str
    device_class: str | None


def parse_device_reference(raw: Any, where: str) -> DeviceReference:
    """Normalise one ``device_groups[].devices`` entry to
    ``{"name", "device_class"}``.

    Accepts the spike's §2 bare string (``device_class`` is then ``None``
    -- "resolve it, and require the name to be unambiguous across classes")
    or the class-qualified object form. See the "A digest device ``name`` is
    per-class" note in the :mod:`klayout_tools.layout_plan` module docstring
    for why both exist.
    """
    from .layout_plan import LayoutPlanUsageError

    if isinstance(raw, str):
        if not raw:
            raise LayoutPlanUsageError(f"{where} must be a non-empty string")
        return {"name": raw, "device_class": None}

    if not isinstance(raw, dict):
        raise LayoutPlanUsageError(
            f"{where} must be a device-instance name string, or an object "
            'with a "name" and an optional "device_class"'
        )

    unknown = set(raw) - {"name", "device_class"}
    if unknown:
        raise LayoutPlanUsageError(
            f"{where} has unknown field(s): {', '.join(sorted(unknown))} -- "
            "allowed: device_class, name"
        )

    name = raw.get("name")
    if not isinstance(name, str) or not name:
        raise LayoutPlanUsageError(
            f"{where}.name is required and must be a non-empty string"
        )

    device_class = raw.get("device_class")
    if device_class is not None and (
        not isinstance(device_class, str) or not device_class
    ):
        raise LayoutPlanUsageError(
            f"{where}.device_class must be a non-empty string when given"
        )

    return {"name": name, "device_class": device_class}


def _parse_optional_object(
    raw_group: dict[str, Any], key: str, entry_where: str
) -> dict[str, Any] | None:
    """``raw_group[key]`` when it is a JSON object, ``None`` when absent."""
    from .layout_plan import LayoutPlanUsageError

    value = raw_group.get(key)
    if value is not None and not isinstance(value, dict):
        raise LayoutPlanUsageError(f"{entry_where}.{key} must be a JSON object")
    return value


def _parse_device_group(
    raw_group: Any, where: str, seen_ids: set[str]
) -> dict[str, Any]:
    """Shape-check one ``device_groups[]`` entry; records its ``id`` in
    ``seen_ids`` (a duplicate is a usage error)."""
    from .layout_plan import LayoutPlanUsageError

    if not isinstance(raw_group, dict):
        raise LayoutPlanUsageError(f"{where} must be a JSON object")

    group_id = raw_group.get("id")
    if not isinstance(group_id, str) or not group_id:
        raise LayoutPlanUsageError(
            f"{where}.id is required and must be a non-empty string"
        )
    if group_id in seen_ids:
        raise LayoutPlanUsageError(
            f"request.device_groups contains duplicate id '{group_id}'"
        )
    seen_ids.add(group_id)

    entry_where = f"{where} (id '{group_id}')"

    generator = raw_group.get("generator")
    if not isinstance(generator, str) or not generator:
        raise LayoutPlanUsageError(f"{entry_where}.generator is required")

    raw_devices = raw_group.get("devices", [])
    if not isinstance(raw_devices, list):
        raise LayoutPlanUsageError(f"{entry_where}.devices must be an array")
    devices = [
        parse_device_reference(entry, f"{entry_where}.devices[{i}]")
        for i, entry in enumerate(raw_devices)
    ]

    topology = raw_group.get("topology")
    if topology is not None and (
        not isinstance(topology, str) or topology not in _TOPOLOGY_VALUES
    ):
        allowed = ", ".join(sorted(_TOPOLOGY_VALUES))
        raise LayoutPlanUsageError(
            f"{entry_where}.topology must be one of {allowed} when given"
        )

    # device_groups[].orientation (#1166) -- the same mirror/rotate enum
    # klayout_tools.gen_compose.blocks[].orientation accepts (imported
    # directly, _ORIENTATIONS, so the two never drift): a plan-level group
    # compiles down to one gen-compose blocks[] entry (the ``layout_plan``
    # module docstring), so its own orientation carries through unchanged. An
    # enum-shape check only, exactly like topology/align/edge above --
    # this module does not validate that a group's placement actually
    # needs the mirror it declares, and neither does
    # layout_plan_execute.py (issue #1155) today: it passes the
    # declared orientation straight through to the compiled
    # gen_compose block (groups_by_id[...]["orientation"]) unchanged,
    # so this remains an open gap rather than a deferred-but-planned one.
    orientation = raw_group.get("orientation", "none")
    if orientation not in _ORIENTATIONS:
        allowed = ", ".join(sorted(_ORIENTATIONS))
        raise LayoutPlanUsageError(
            f"{entry_where}.orientation must be one of {allowed} when given"
        )

    encloses = raw_group.get("encloses", [])
    if not isinstance(encloses, list) or not all(
        isinstance(e, str) and e for e in encloses
    ):
        raise LayoutPlanUsageError(
            f"{entry_where}.encloses must be an array of non-empty strings"
        )

    return {
        "id": group_id,
        "generator": generator,
        "devices": devices,
        "topology": topology,
        "encloses": encloses,
        "dummy": _parse_optional_object(raw_group, "dummy", entry_where),
        "params": _parse_optional_object(raw_group, "params", entry_where),
        "orientation": orientation,
        **parse_group_net(raw_group, entry_where),
    }


def parse_device_groups_shape(raw: Any) -> list[dict[str, Any]]:
    """Structural (usage-only) pass over ``request.device_groups`` -- shape
    and type checks, and ``id`` uniqueness. Reference checks (does a
    ``devices``/``generator``/``topology``/``encloses`` value actually
    resolve) run separately, in :func:`validate_device_group_references`,
    once every group's ``id`` is known (an ``encloses`` entry can name a
    group declared later in the same array).
    """
    from .layout_plan import LayoutPlanUsageError

    if not isinstance(raw, list):
        raise LayoutPlanUsageError("request.device_groups must be an array")

    seen_ids: set[str] = set()
    return [
        _parse_device_group(raw_group, f"request.device_groups[{index}]", seen_ids)
        for index, raw_group in enumerate(raw)
    ]


def resolve_device_reference(
    reference: DeviceReference,
    classes_by_name: dict[str, set[str]],
    where: str,
) -> dict[str, str]:
    """Resolve one normalised ``devices[]`` entry against the digest's
    ``(name -> {device_class, ...})`` map, returning the fully qualified
    ``{"name", "device_class"}`` pair it binds to.

    Raises :class:`LayoutPlanError` (exit 1) when the name is absent, when
    a declared ``device_class`` does not exist for that name, or when a
    bare name is ambiguous across two or more classes -- see the "A digest
    device ``name`` is per-class" note in the :mod:`klayout_tools.layout_plan`
    module docstring.
    """
    from .layout_plan import LayoutPlanError

    name = reference["name"]
    declared_class = reference["device_class"]

    available = classes_by_name.get(name)
    if not available:
        raise LayoutPlanError(
            f"{where} references netlist device '{name}', which does not "
            "resolve against the ingested netlist digest"
        )

    if declared_class is not None:
        if declared_class not in available:
            raise LayoutPlanError(
                f"{where} references netlist device '{name}' with "
                f"device_class '{declared_class}', which does not resolve "
                "against the ingested netlist digest -- that name's "
                f"device_class(es): {', '.join(sorted(available))}"
            )
        return {"name": name, "device_class": declared_class}

    if len(available) > 1:
        raise LayoutPlanError(
            f"{where} references netlist device '{name}', which is "
            "ambiguous: a digest device name is per-class, and this "
            f"netlist has {len(available)} devices named '{name}' "
            f"({', '.join(sorted(available))}) -- qualify the reference as "
            '{"name": "' + name + '", "device_class": "'
            f"{sorted(available)[0]}" + '"}'
        )

    return {"name": name, "device_class": next(iter(available))}


def validate_device_group_references(
    groups: list[dict[str, Any]],
    group_ids: set[str],
    classes_by_name: dict[str, set[str]],
    known_generators: Collection[str],
) -> None:
    """Reference (application-error) pass over an already shape-checked
    ``device_groups[]`` list -- see the "Exit-code trichotomy" note in the
    :mod:`klayout_tools.layout_plan` module docstring. Each group's ``devices``
    entries are rewritten in place to their fully qualified
    ``{"name", "device_class"}`` form, so the response can echo the class a
    bare name actually bound to.

    ``known_generators`` is the set of generator names ``klt gen`` supports;
    the caller owns that table, so this module never imports it.
    """
    from .layout_plan import LayoutPlanError

    for group in groups:
        entry_where = f"request.device_groups (id '{group['id']}')"

        if group["generator"] not in known_generators:
            supported = ", ".join(sorted(known_generators))
            raise LayoutPlanError(
                f"{entry_where}.generator '{group['generator']}' is not a "
                f"generator klt gen supports -- supported: {supported}"
            )

        group["devices"] = [
            resolve_device_reference(
                reference, classes_by_name, f"{entry_where}.devices"
            )
            for reference in group["devices"]
        ]

        if group["topology"] is not None:
            supported_topologies = _GENERATOR_TOPOLOGY_SUPPORT.get(
                group["generator"], frozenset()
            )
            if group["topology"] not in supported_topologies:
                if supported_topologies:
                    detail = (
                        f"'{group['generator']}' supports: "
                        f"{', '.join(sorted(supported_topologies))}"
                    )
                else:
                    detail = (
                        f"generator '{group['generator']}' does not support "
                        "any device_groups[].topology value yet"
                    )
                raise LayoutPlanError(
                    f"{entry_where}.topology '{group['topology']}' is not "
                    f"supported -- {detail}"
                )

        for enclosed_id in group["encloses"]:
            if enclosed_id == group["id"]:
                raise LayoutPlanError(
                    f"{entry_where}.encloses cannot reference its own id"
                )
            if enclosed_id not in group_ids:
                raise LayoutPlanError(
                    f"{entry_where}.encloses references unknown "
                    f"device_groups id '{enclosed_id}'"
                )
