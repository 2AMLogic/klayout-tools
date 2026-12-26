"""Serialize extracted KLayout devices, matched groups, and nets for the report.

Net and layer diagnostics live in `extract_report_checks`. Existing callers
can import the shared case-collision helper and report checks here.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from .extract_base import (
    _PARAM_PRECISION_FARAD,
    _PARAM_PRECISION_OHM,
    _PARAM_PRECISION_UM,
    MOM_FEED_TOKENS,
)
from .extract_parasitics import spice_safe_net_name
from .extract_pin_clusters import _pin_index_by_net_id
from .extract_report_checks import (
    _ANONYMOUS_NET_PREFIX as _ANONYMOUS_NET_PREFIX,
)
from .extract_report_checks import (
    _case_collision_warnings as _case_collision_warnings,
)
from .extract_report_checks import (
    _describe_parasitics_metal_gaps as _describe_parasitics_metal_gaps,
)
from .extract_report_checks import (
    _describe_parasitics_overlap_gaps as _describe_parasitics_overlap_gaps,
)
from .extract_report_checks import (
    _detect_single_terminal_nets as _detect_single_terminal_nets,
)
from .extract_report_checks import (
    detect_case_colliding_net_names as detect_case_colliding_net_names,
)
from .extract_resistor_bends import (
    BEND_SPACE_PARAM,
    BENDS_PARAM,
    RUN_LENGTH_PARAM,
)

if TYPE_CHECKING:
    import klayout.db as kdb


#: KLayout MOS device-parameter name -> ``devices[].params`` key, for the four
#: source/drain junction measurements (issue #695) that are all reported the
#: same way: rounded to ``_PARAM_PRECISION_UM``, present regardless of
#: ``--pdk``. Kept as a table rather than four identical ``elif`` branches in
#: :func:`_describe_devices` -- see the branch that reads it for what each key
#: means. No other device class registers these parameter names.
_MOS_JUNCTION_PARAM_JSON_KEYS = {
    "AS": "as_um2",
    "AD": "ad_um2",
    "PS": "ps_um",
    "PD": "pd_um",
}

# DeviceClass parameter names map to report units and their rounding precision.
# The extractor has already applied the deck's capacitance and resistance corrections.
_SCALAR_PARAM_SPECS = {
    "W": ("w_um", _PARAM_PRECISION_UM),
    "L": ("l_um", _PARAM_PRECISION_UM),
    "C": ("c_f", _PARAM_PRECISION_FARAD),
    "A": ("area_um2", _PARAM_PRECISION_UM),
    "P": ("perimeter_um", _PARAM_PRECISION_UM),
    "R": ("r_ohm", _PARAM_PRECISION_OHM),
}
# FinFET fin/finger counts and MoM metal layer indices are integer-valued.
_INT_PARAM_NAMES = {"NFIN", "FINGERS", "MMIN", "MMAX"}

# A folded resistor body's vendor-runset measurements (issue #9428), as
# `extract_resistor_bends` attaches them to a device of a class carrying a
# bend model: KLayout parameter name -> `devices[].params` key. Reported
# only on a folded device, so a straight body's entry is unchanged.
_BEND_PARAM_JSON_KEYS = {
    BENDS_PARAM: "b",
    BEND_SPACE_PARAM: "ps_um",
    RUN_LENGTH_PARAM: "run_l_um",
}

#: Every KLayout parameter name :func:`_describe_devices` has a report key of
#: its own for, in a table or as the ``feed`` field. A runset's device class
#: may define others (issue #11061: a finger count ``NF`` beside MOS4's own
#: parameters); those are reported under their lowercased name, and only
#: under ``--engine klayout-runset``.
_KEYED_PARAM_NAMES = (
    frozenset(_SCALAR_PARAM_SPECS)
    | frozenset(_MOS_JUNCTION_PARAM_JSON_KEYS)
    | _INT_PARAM_NAMES
    | frozenset(_BEND_PARAM_JSON_KEYS)
    | {"FEED"}
)


def _add_class_params(
    params: dict[str, float], device: kdb.Device, device_class: kdb.DeviceClass
) -> None:
    """Add to ``params`` each parameter with no report key of its own."""
    for param in device_class.parameter_definitions():
        if param.name not in _KEYED_PARAM_NAMES:
            # `setdefault`: an added name never overwrites a key,
            # nor an earlier added one of the same spelling.
            params.setdefault(param.name.lower(), device.parameter(param.id()))


def _describe_devices(
    circuit: kdb.Circuit,
    device_instance_paths: Mapping[int, list[dict[str, Any]]] | None = None,
    *,
    carry_class_params: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Build the response's ``devices[]`` array and ``device_counts`` map.

    Every reported parameter is read straight off the ``kdb.Device`` object
    -- including ``c_f`` and ``r_ohm``, whose deck-declared two-term
    corrections (``CapacitorDevice.perim_cap_f_um``, issue #512, and
    ``ResistorDevice.fixed_offset_ohm``, issue #518) have already been
    applied to the device itself by
    :func:`_apply_device_parameter_corrections` inside
    :func:`_extract_netlist`. Those corrections used to be computed *here*,
    into the returned dict only, which left the written SPICE netlist and
    ``klt lvs``'s ``NetlistComparer`` reading the uncorrected value (issue
    #521); reading the already-corrected device back keeps this function's
    output identical while making it a report of the netlist rather than a
    second, independent computation.

    ``device_instance_paths`` (issue #1666), keyed by ``Device.id()``, is
    :func:`_device_instance_paths`'s result -- folded into each returned
    entry's ``instance_path``, empty (``[]``) for a device that resolved to
    no path (see that function's docstring) or when ``device_instance_paths``
    itself is ``None`` (a caller with none to offer, matching
    ``net_label_positions``'s own default-empty convention below).

    ``carry_class_params`` (issue #11061) is the runset engine's: its device
    classes are the PDK runset's own and may define any parameter, while a
    curated deck's report is a documented shape that stays as it is. With it
    set, every parameter with no report key of its own is added under its
    lowercased KLayout name, the value exactly as KLayout holds it -- no unit
    is inferred, so none is rescaled and none is rounded, and an added name
    never overwrites an existing key. A FinFET class's junction keys are then
    kept when measured rather than always omitted. Unset, the tables alone
    are read and the report is byte-identical to before the flag existed.
    """
    devices: list[dict[str, Any]] = []
    device_counts: dict[str, int] = {}
    instance_paths = device_instance_paths or {}

    for device in circuit.each_device():
        device_class = device.device_class()
        class_name = device_class.name

        nets: dict[str, str | None] = {}
        for terminal in device_class.terminal_definitions():
            net = device.net_for_terminal(terminal.id())
            nets[terminal.name.lower()] = (
                spice_safe_net_name(net.expanded_name()) if net is not None else None
            )

        params: dict[str, float] = {}
        feed_token: str | None = None
        # Issue #9428: only a device valued through a bend model (it carries
        # a per-run length) reports its measurements; a straight body of the
        # same class carries the parameter defaults and stays byte-identical,
        # and a folded body of a class without a bend model has `BENDS` alone
        # and reports none of them -- see `resistor_bend_approximations`.
        folded = device_class.has_parameter(RUN_LENGTH_PARAM) and (
            device.parameter(RUN_LENGTH_PARAM) > 0
        )
        for param in device_class.parameter_definitions():
            if param.name == "FEED":
                # Issue #2445, `cap_cmomi` only: the feed variant is a
                # *string* token (`none`/`same`/`double`), which `params` (an
                # object of numbers) cannot carry without breaking typed
                # consumers, so it is reported as an additive optional
                # top-level device field instead -- present only when
                # measured (the integer code `0` is "unmeasured").
                feed_token = MOM_FEED_TOKENS.get(
                    int(round(device.parameter(param.id())))
                )
            elif param.name in _SCALAR_PARAM_SPECS:
                key, precision = _SCALAR_PARAM_SPECS[param.name]
                params[key] = round(device.parameter(param.id()), precision)
            elif param.name in _MOS_JUNCTION_PARAM_JSON_KEYS and (
                # FinFET classes (issue #2761) do not measure junction
                # geometry; omit the keys rather than report fake zeros.
                # A runset's class may define `NFIN` and still measure them
                # (issue #11061): there a zero is the unmeasured value and
                # stays omitted, while a measured one is kept under the key
                # it has on a planar class.
                not device_class.has_parameter("NFIN")
                or (carry_class_params and device.parameter(param.id()) != 0)
            ):
                # MOS source/drain junction geometry (issue #695), all four
                # rounded to the same micrometre-domain precision, so one
                # name->key table replaces four identical branches:
                #
                #   AS -> as_um2  source-diffusion area, square micrometres
                #   AD -> ad_um2  drain-diffusion area, square micrometres
                #   PS -> ps_um   source-diffusion perimeter, micrometres
                #   PD -> pd_um   drain-diffusion perimeter, micrometres
                #
                # Present regardless of `--pdk`: these are the same values
                # the unbound `M`-card form's `AS=`/`AD=`/`PS=`/`PD=` already
                # carry and, since #695, the same values a `--pdk`-bound `X`
                # card's own carry -- so a caller reading these fields never
                # needs an unbound extraction just to recover them.
                params[_MOS_JUNCTION_PARAM_JSON_KEYS[param.name]] = round(
                    device.parameter(param.id()), _PARAM_PRECISION_UM
                )
            elif param.name in _INT_PARAM_NAMES:
                params[param.name.lower()] = int(round(device.parameter(param.id())))
            elif param.name in _BEND_PARAM_JSON_KEYS and folded:
                value = device.parameter(param.id())
                key = _BEND_PARAM_JSON_KEYS[param.name]
                params[key] = (
                    int(round(value))
                    if param.name == BENDS_PARAM
                    else round(value, _PARAM_PRECISION_UM)
                )

        if carry_class_params:
            _add_class_params(params, device, device_class)

        feed_field = {"feed": feed_token} if feed_token is not None else {}
        devices.append(
            {
                # expanded_name() yields a bare $<n> for anonymous devices:
                # deliberately NOT backslash-escaped, unlike net names. A
                # device name always follows a class-letter prefix (M$1, R$22)
                # on its SPICE instance line, so ngspice's leading-$ comment
                # hazard that spice_safe_net_name() guards against cannot
                # arise here. See issue #1439 and docs/cli/extract.md.
                "name": device.expanded_name(),
                "class": class_name,
                "nets": nets,
                "params": params,
                # Issue #1666: which GDS-level repeated instance this device
                # positionally resolved to -- see
                # `_device_instance_paths`/`_instance_path_for_point`'s
                # docstrings. `[]` when it resolved to none (drawn directly
                # in the top cell) or `device_instance_paths` was not given.
                "instance_path": instance_paths.get(device.id(), []),
                **feed_field,
            }
        )
        device_counts[class_name] = device_counts.get(class_name, 0) + 1

    devices.sort(key=lambda entry: entry["name"])
    return devices, device_counts


def _mismatched_group_fields(resolved: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Report differing values of parameters shared by every resolved device."""
    if len(resolved) < 2:
        return []
    common_fields = set(resolved[0]["params"])
    for device in resolved[1:]:
        common_fields.intersection_update(device["params"])
    mismatched_fields = []
    for field in sorted(common_fields):
        values = {device["name"]: device["params"][field] for device in resolved}
        if len(set(values.values())) > 1:
            mismatched_fields.append({"field": field, "values": values})
    return mismatched_fields


def _describe_matched_device_groups(
    matched_device_groups: Mapping[str, Sequence[str]] | None,
    devices: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[str]]:
    """Build the response's ``matched_device_groups[]`` array and its
    aggregate ``warnings[]`` entries (issue #1018).

    ``matched_device_groups`` is ``{<group name>: (<instance name>, ...),
    ...}`` -- ``run_extract``'s own parsed form of ``--matched-group
    NAME=INST1,INST2[,...]``. ``devices`` is the already-built ``devices[]``
    array (see :func:`_describe_devices`), so every comparison reads the
    exact same rounded ``params`` values every other consumer of the response
    sees -- this is a report on the extracted netlist, not a second,
    independent measurement.

    For each declared group, every member name is resolved against
    ``devices[].name`` (a KLayout-synthesized ``"$<n>"`` instance name unless
    the deck's writer names it otherwise); a name matching no extracted
    device is collected into that group's ``unresolved_instances`` rather
    than raising -- a caller may legitimately reuse one group declaration
    across several layout variants, the same tolerant convention
    ``--critical-net`` already follows for an unmatched net name. With two or
    more *resolved* members, every parameter name present in **every**
    resolved member's ``params`` (the intersection, so a group mixing device
    classes only compares the fields they actually share) is compared for
    exact equality across the group -- already-rounded values
    (``_PARAM_PRECISION_UM``/``_PARAM_PRECISION_OHM``), so no separate
    numeric-tolerance concept is needed. Fewer than two resolved members
    (nothing to compare) always reports an empty ``mismatched_fields``.

    Returns ``(matched_device_groups_report, warnings)``: the former is one
    entry per declared group, in the order given, each ``{"name": <group
    name>, "instances": [<instance name>, ...], "unresolved_instances":
    [<instance name>, ...], "mismatched_fields": [{"field": <param name>,
    "values": {<instance name>: <float>, ...}}, ...]}`` (``instances`` echoes
    the declaration verbatim, ``unresolved_instances`` sorted); the latter is
    one aggregate prose ``warnings[]`` entry per group with unresolved
    members and one per group with mismatched fields (both empty, `[]`
    overall, when ``matched_device_groups`` is empty/``None``).
    """
    if not matched_device_groups:
        return [], []

    devices_by_name = {device["name"]: device for device in devices}
    groups: list[dict[str, Any]] = []
    warnings: list[str] = []

    for group_name, instance_names in matched_device_groups.items():
        resolved: list[dict[str, Any]] = []
        unresolved: list[str] = []
        for instance_name in instance_names:
            device = devices_by_name.get(instance_name)
            if device is None:
                unresolved.append(instance_name)
            else:
                resolved.append(device)

        mismatched_fields = _mismatched_group_fields(resolved)

        groups.append(
            {
                "name": group_name,
                "instances": list(instance_names),
                "unresolved_instances": sorted(unresolved),
                "mismatched_fields": mismatched_fields,
            }
        )

        if unresolved:
            names_str = ", ".join(repr(name) for name in sorted(unresolved))
            warnings.append(
                f"matched-group {group_name!r} names instance(s) {names_str} "
                "that match no extracted device in this layout -- geometry "
                "consistency was not checked for them. See "
                "docs/cli/extract.md's 'Matched-device geometry check' "
                "section."
            )
        if mismatched_fields:
            fields_str = "; ".join(
                f"{entry['field']}: "
                + ", ".join(
                    f"{name}={value}" for name, value in entry["values"].items()
                )
                for entry in mismatched_fields
            )
            instances_str = ", ".join(instance_names)
            warnings.append(
                f"matched-group {group_name!r} declares {instances_str} as "
                "intentionally matched, but their extracted geometry "
                f"diverges -- {fields_str} -- this likely breaks the "
                "layout's matching assumption (a hand-edit slip or a "
                "mis-parameterized generator call). See "
                "docs/cli/extract.md's 'Matched-device geometry check' "
                "section."
            )

    return groups, warnings


def _net_label_positions(
    l2n: kdb.LayoutToNetlist,
    circuit: kdb.Circuit,
    dbu: float,
    label_layer_index: list[int],
) -> dict[int, list[dict[str, Any]]]:
    """Per-net drawn-label geometry, keyed by ``Net.cluster_id`` (issue #1540).

    A flat extraction of a layout with internally-repeated sub-cells (e.g. a
    ring of N identical 2-input stages, each stage's output touching the
    next's input) can produce several genuinely distinct nets that all carry
    the identical ``expanded_name()`` -- the collision is structural, not a
    bug (see :func:`spice_safe_net_name`'s docstring and issue #765/#811,
    which hit the same "several distinct nets, one shared label" shape for
    parasitics ground islands). A name-keyed map cannot disambiguate them;
    this one is keyed by ``net.cluster_id`` instead -- unique across every
    net *object* in ``circuit``, exactly like ``net_id`` elsewhere in this
    module -- so a caller with independent floorplan knowledge (e.g. the
    physical (x, y) location it externally routed a wire to, in this
    top cell's own local coordinate frame) can positively identify which of
    several identically-named promoted pins is the one it means, without
    guessing from the name alone or re-running ``klt lvs`` against a
    reference schematic.

    Returns ``{cluster_id: [{"text": str, "x_um": float, "y_um": float},
    ...], ...}`` -- one entry per net that carries at least one drawn label
    on any of ``label_layer_index``'s registered layers (``deck.well_label``/
    ``poly_label``/``metal_labels``, via ``l2n.texts_of_net``); a net with no
    drawn label (an internal, unnamed node) is simply absent from the map.
    Each label's ``(x_um, y_um)`` is its anchor point (``kdb.Text.x``/``.y``),
    converted to micrometres via ``dbu`` -- the same coordinate frame
    ``black_box_regions[].bbox_um`` and ``unmodelled_poly[].bbox_um`` already
    report in. Must be called while ``l2n`` is still alive (``texts_of_net``
    is a live ``LayoutToNetlist`` API, unusable once the owning
    :func:`_extract_netlist` call returns -- the same constraint
    ``polygons_of_net`` has, see :func:`_compute_parasitics`'s docstring).

    A net with ``cluster_id == 0`` (KLayout's sentinel for "not tied to a
    layout cluster", see :func:`_compute_parasitics`'s own ``cluster_id ==
    0`` guard) is skipped -- passing it to ``texts_of_net`` would fault the
    same way it does for ``polygons_of_net``. In the rare case where more
    than one such sentinel-id net carries a label (a synthesized global net,
    e.g. a ``connect_global`` substrate tie with no drawn geometry of its
    own), skipping all of them is the correct, crash-free answer: a
    cluster-less net has no reliable single position to report by
    definition.
    """
    positions: dict[int, list[dict[str, Any]]] = {}
    for net in circuit.each_net():
        if net.cluster_id == 0:
            continue
        entries: list[dict[str, Any]] = []
        for layer_index in label_layer_index:
            texts = l2n.texts_of_net(net, layer_index, False)
            for text in texts.each():
                entries.append(
                    {
                        "text": text.string,
                        "x_um": round(text.x * dbu, 6),
                        "y_um": round(text.y * dbu, 6),
                    }
                )
        if entries:
            entries.sort(
                key=lambda entry: (entry["text"], entry["x_um"], entry["y_um"])
            )
            positions[net.cluster_id] = entries
    return positions


def _net_structural_id(net: kdb.Net, runset_label_ids: set[int] | None) -> str | None:
    """Identify an unnamed net by its own device terminals, even if names collide."""
    if net.name:
        if runset_label_ids is None or net.pin_count():
            return None
        numbered = re.fullmatch(r"\$[1-9][0-9]*", net.name)
        if not numbered or net.cluster_id in runset_label_ids:
            return None
    attachments = sorted(
        f"{ref.device().expanded_name()}.{ref.terminal_def().name.lower()}"
        for ref in net.each_terminal()
    )
    return f"$anon<{','.join(attachments)}>" if attachments else None


def _describe_nets(
    circuit: kdb.Circuit,
    net_label_positions: Mapping[int, list[dict[str, Any]]] | None = None,
    *,
    runset_label_ids: set[int] | None = None,
) -> list[dict[str, Any]]:
    """Describe top-level nets, including their drawn labels and SPICE pin positions.

    Flattening repeated cells can give separate nets the same name (#1540).
    ``net_id`` identifies the KLayout cluster within this extraction.
    ``pin_index`` gives its zero-based position in KLayout's original SPICE
    writer order, or ``None`` for an internal net. Explicit ``--pins`` can reorder
    the final top-level header. Both :func:`_pin_index_by_net_id` and
    :func:`_net_label_positions` use cluster identity. ``label_positions_um``
    lists the drawn label locations, defaulting to an empty list.
    """
    pin_index_by_net_id = _pin_index_by_net_id(circuit)
    label_positions = net_label_positions or {}

    nets: list[dict[str, Any]] = []
    for net in circuit.each_net():
        raw_name = net.expanded_name()
        nets.append(
            {
                "name": spice_safe_net_name(raw_name),
                "pin": bool(net.pin_count()),
                "device_count": net.terminal_count(),
                "structural_id": _net_structural_id(net, runset_label_ids),
                "net_id": net.cluster_id,
                "pin_index": pin_index_by_net_id.get(net.cluster_id),
                "label_positions_um": label_positions.get(net.cluster_id, []),
            }
        )

    nets.sort(key=lambda entry: entry["name"])
    return nets
