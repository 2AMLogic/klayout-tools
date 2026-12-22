"""Infer layout-plan device flavors from netlist device classes."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .gen import GenError
from .gen_layer_params import resistor_flavor_for_class
from .pdk import PdkNotFoundError, find_pdk
from .pdk_families import pdk_variant_family


def _resolve_family(pdk_spec: dict[str, Any], family: str | None) -> str:
    """``family`` when a previous group already resolved it, else the plan's
    PDK variant (or the discovered install's) reduced to its family."""
    if family is not None:
        return family
    try:
        variant = (
            pdk_spec.get("variant") or find_pdk(root=pdk_spec.get("root"))["variant"]
        )
    except PdkNotFoundError as exc:
        raise GenError(str(exc)) from exc
    return pdk_variant_family(variant)


def apply_resistor_flavor(
    group: dict[str, Any],
    params: dict[str, Any],
    pdk_spec: dict[str, Any],
    family: str | None,
) -> list[str]:
    """Select the first mapped device class and disclose mixed materials."""
    if (
        group["generator"] != "res_array"
        or "flavor" in params
        or "metal_level" in params
    ):
        return []
    family = _resolve_family(pdk_spec, family)
    selected = []
    for device in group["devices"]:
        flavor = resistor_flavor_for_class(family, device["device_class"])
        if flavor is not None and flavor not in selected:
            selected.append(flavor)
    if not selected:
        return []
    first = selected[0]
    warnings = []
    group_label = f"device_groups (id '{group['id']}')"
    if first != "generic":
        params["flavor"] = first
        warnings.append(
            f"{group_label}: derived params.flavor='{first}' "
            "from the declared resistor class"
        )
    if len(selected) > 1:
        warnings.append(
            f"{group_label}: devices disagree on resistor flavor "
            f"({', '.join(selected)}). Using '{first}'"
        )
    return warnings


#: The generic MOS device-class names a netlist digest reports (KLayout's
#: own ``NFET``/``PFET`` primitive classes, what a ``form: "subckt-call"``
#: reference converts a ``sky130_fd_pr__nfet_*``/``__pfet_*`` subcircuit
#: call to) mapped to the ``flavor`` request parameter ``mos_array`` /
#: ``diff_pair`` draw that class with. An explicit
#: ``params.flavor`` always wins; any other class name simply derives
#: nothing (#6912 -- without this, a ``device_class: "PFET"`` group drew
#: the ``nfet`` default silently, no well, wrong device polarity).
_MOS_FLAVOR_FOR_CLASS = {"NFET": "nfet", "PFET": "pfet"}

#: The generators whose ``klt gen`` request declares that ``flavor`` param.
#: ``esd_device`` is deliberately absent: it has no ``flavor`` option (it is
#: always an NMOS-style device, see ``gen_layer_params.py``), so an injected
#: ``flavor`` would abort the group with ``unknown params: flavor`` -- and a
#: ``pfet`` would mis-trigger the ring generators' Nwell-enclosure branch.
#: It belongs in ``GATE_CONTACT_GENERATORS`` / ``BODY_TIE_GENERATORS`` (it
#: declares ``gate_contact``), not here.
_MOS_FLAVOR_GENERATORS = ("mos_array", "diff_pair")


def apply_mos_flavor(group: dict[str, Any], params: dict[str, Any]) -> list[str]:
    """Derive ``params.flavor`` from the declared MOS class (#6912).

    Mirrors :func:`apply_resistor_flavor` (#6919): a MOS group whose
    ``params`` do not name a ``flavor`` reads it from its declared
    ``devices[].device_class`` -- ``PFET`` draws ``pfet`` (the flavour that
    draws its own well), ``NFET`` draws ``nfet`` -- so a declared PFET can
    no longer silently extract as the wrong polarity. Mixed classes in one
    group warn and use the first, exactly as a mixed-material ``res_array``
    group already does.
    """
    if group["generator"] not in _MOS_FLAVOR_GENERATORS or "flavor" in params:
        return []
    selected = []
    for device in group["devices"]:
        flavor = _MOS_FLAVOR_FOR_CLASS.get((device["device_class"] or "").upper())
        if flavor is not None and flavor not in selected:
            selected.append(flavor)
    if not selected:
        return []
    first = selected[0]
    params["flavor"] = first
    group_label = f"device_groups (id '{group['id']}')"
    warnings = [
        f"{group_label}: derived params.flavor='{first}' from the declared MOS class"
    ]
    if len(selected) > 1:
        warnings.append(
            f"{group_label}: devices disagree on MOS flavor "
            f"({', '.join(selected)}). Using '{first}'"
        )
    return warnings


#: Per PDK family, the ``mos_array``/``diff_pair`` ``voltage_flavor`` a MOS
#: subcircuit *model* is drawn with (#8614): ``{family: {model flavour:
#: voltage_flavor}}``. A model flavour is the ``pdk_models._MOS_MODEL_FLAVOURS``
#: key the digest carries as ``model_flavour`` (sky130's
#: ``*_g5v0d10v5`` -> ``hvi``, ``*_01v8_lvt`` -> ``lvt``, ``*_05v0_nvt`` ->
#: ``nvt``). The read-only ``hvt`` has no drawable marker. An unrecognised
#: qualifier on a mapped class supplies no voltage evidence.
#: sky130 only: the other families spell their markers
#: differently (``hv``, ``medium_voltage``) and are separate work. Every marker
#: must be a key of ``gen_layer_params._PDK_VOLTAGE_FLAVOR_LAYERS[family]``
#: (a test pins it), so this cannot name a marker the generators do not draw.
_VOLTAGE_FLAVOR_FOR_MODEL_FLAVOUR: dict[str, dict[str | None, str | None]] = {
    "sky130": {None: None, "hvi": "hvi", "lvt": "lvt", "nvt": "nvt", "hvt": None},
}

#: ``voltage_flavor`` names that draw exactly the marker pair of another
#: (sky130's ``native`` is ``nvt``'s hvi + lvtn pair), so an explicit alias is
#: not a conflict with the model it names. A test pins the equivalence.
_VOLTAGE_FLAVOR_ALIASES = {"native": "nvt"}


def _canonical_voltage_flavor(value: Any) -> Any:
    """``value`` with aliases folded and ``""`` (draw nothing) as ``None``.

    Only a string is folded. Anything else is returned as given and never
    reaches the alias dict, which would hash it: a ``[]``/``{}`` override would
    raise ``TypeError`` here, ahead of the generator's own structured
    ``params.voltage_flavor must be a string`` error that reports it."""
    if not isinstance(value, str):
        return value
    if value == "":
        return None
    return _VOLTAGE_FLAVOR_ALIASES.get(value, value)


def _group_model_flavours(
    group: dict[str, Any],
    digest_devices_by_key: Mapping[tuple[str, str], Mapping[str, Any]],
) -> list[str | None]:
    """The distinct ``model_flavour`` values of ``group``'s devices, in device
    order (``None`` = an ordinary model). A device the digest does not carry the
    key for -- a plain-element netlist, a legacy digest, an unresolved
    reference -- contributes nothing: unknown is not "ordinary"."""
    models: list[str | None] = []
    for device in group["devices"]:
        entry = digest_devices_by_key.get((device["name"], device["device_class"]))
        if entry is None or "model_flavour" not in entry:
            continue
        model = entry["model_flavour"]
        # Only an ordinary MOS class establishes an unmarked device.
        if model is None and device["device_class"] not in _MOS_FLAVOR_FOR_CLASS:
            continue
        if model not in models:
            models.append(model)
    return models


def _voltage_markers(
    models: list[str | None], table: Mapping[str | None, str | None]
) -> list[str | None]:
    """Return the known markers in device order, including unmarked models."""
    return list(dict.fromkeys(table[model] for model in models if model in table))


def _explicit_voltage_flavor_warnings(
    group_label: str, explicit: Any, markers: list[str | None]
) -> list[str]:
    """Disclose an explicit ``params.voltage_flavor`` the netlist contradicts.
    The explicit value is never rewritten."""
    if len(markers) > 1:
        return [
            f"{_disagreement(group_label, markers)}. "
            f"The explicit value ({explicit!r}) is kept"
        ]
    if _canonical_voltage_flavor(explicit) != markers[0]:
        return [
            f"{group_label}.params.voltage_flavor override ({explicit!r}) "
            f"diverges from the netlist-derived value ({markers[0]!r})"
        ]
    return []


def _disagreement(group_label: str, markers: list[str | None]) -> str:
    names = ", ".join(marker or "none" for marker in markers)
    return f"{group_label}: devices disagree on params.voltage_flavor ({names})"


def _undrawable_flavor_warnings(
    group_label: str,
    models: list[str | None],
    table: Mapping[str | None, str | None],
) -> list[str]:
    """Disclose every known model flavour in ``models`` the family has no
    marker for (sky130's read-only ``hvt``, #9058).

    :func:`_voltage_markers` folds such a flavour into ``None`` together with
    the ordinary model -- both are drawn unmarked -- but only the ordinary
    model is unmarked by design. A flavour that is a key of ``table`` and maps
    to ``None`` leaves a layout that disagrees with the netlist's device
    flavour, so each one is named. An unrecognised flavour is not a key and
    supplies no evidence, so it still says nothing."""
    return [
        f"{group_label}: the MOS model flavour '{model}' has no marker the "
        "generator can draw; no params.voltage_flavor is derived from it"
        for model in models
        if model is not None and model in table and table[model] is None
    ]


def apply_mos_voltage_flavor(
    group: dict[str, Any],
    params: dict[str, Any],
    pdk_spec: dict[str, Any],
    family: str | None,
    digest_devices_by_key: Mapping[tuple[str, str], Mapping[str, Any]],
) -> list[str]:
    """Derive ``params.voltage_flavor`` from the netlist's MOS models (#8614).

    The voltage twin of :func:`apply_mos_flavor`: where that reads polarity
    from the declared class, this reads the marker from each device's
    ``model_flavour`` (the digest's per-device record of the subcircuit model it
    was called as), looked up by the ``(name, device_class)`` key the plan's
    references use. Without it a ``sky130_fd_pr__*_g5v0d10v5`` device drew no
    ``hvi`` marker -- a 1.8 V layout of a 5 V netlist that a default ``klt lvs``
    still matched, and no diagnostic said so.

    Independent of polarity: an explicit ``params.flavor`` does not suppress
    it. An explicit ``params.voltage_flavor`` always wins and is never
    rewritten, but one that disagrees with the model warns, and so does a
    group whose devices want different markers (the first device's is used,
    as for a mixed MOS class). Derives nothing for a device the digest carries
    no ``model_flavour`` for (a plain-element netlist, a legacy digest), for an
    ordinary model, for a model flavour the family has no marker for (sky130's
    ``hvt``; unlike the ordinary model it is named in a warning, #9058), for a
    generator without a ``voltage_flavor`` param, or off sky130.
    """
    if group["generator"] not in _MOS_FLAVOR_GENERATORS:
        return []
    models = _group_model_flavours(group, digest_devices_by_key)
    if not models:
        return []
    table = _VOLTAGE_FLAVOR_FOR_MODEL_FLAVOUR.get(_resolve_family(pdk_spec, family))
    if table is None:
        return []

    markers = _voltage_markers(models, table)
    if not markers:
        return []
    group_label = f"device_groups (id '{group['id']}')"
    if "voltage_flavor" in params:
        return _explicit_voltage_flavor_warnings(
            group_label, params["voltage_flavor"], markers
        )

    first = markers[0]
    warnings = []
    if first is not None:
        params["voltage_flavor"] = first
        warnings.append(
            f"{group_label}: derived params.voltage_flavor='{first}' "
            "from the declared MOS model flavour"
        )
    warnings += _undrawable_flavor_warnings(group_label, models, table)
    if len(markers) > 1:
        using = f"'{first}'" if first is not None else "none"
        warnings.append(f"{_disagreement(group_label, markers)}. Using {using}")
    return warnings


def apply_derived_flavors(
    group: dict[str, Any],
    params: dict[str, Any],
    pdk_spec: dict[str, Any],
    family: str | None,
    digest_devices_by_key: Mapping[tuple[str, str], Mapping[str, Any]] | None = None,
) -> list[str]:
    """Apply every flavor derivation in one call: the MOS class derivation
    (:func:`apply_mos_flavor`, #6912), the MOS voltage-marker one
    (:func:`apply_mos_voltage_flavor`, #8614; only when the caller passes the
    digest's devices keyed by ``(name, device_class)``) then the resistor-class
    one (:func:`apply_resistor_flavor`, #6919), each a no-op for the others'
    generators."""
    warnings = apply_mos_flavor(group, params)
    if digest_devices_by_key is not None:
        warnings += apply_mos_voltage_flavor(
            group, params, pdk_spec, family, digest_devices_by_key
        )
    return warnings + apply_resistor_flavor(group, params, pdk_spec, family)
