"""Lumped-star leg-resistance spread across matched devices (issue #9407).

``klt extract --parasitics`` gives every device terminal on a net its own
star leg, ``r_total_ohm * weight``, where the weight comes from the
terminal's layout position (:func:`klayout_tools.extract_parasitics_emit.
emit_star_topology`). Two devices a schematic would call matched (same
model, W and L) therefore get *different* leg resistances whenever they sit
at different distances from the net's terminal centroid, and a post-layout
bias comparison shows a current shift that is a property of the star
topology, not of the routed current path.

This module makes that visible without changing a single extracted number.
:func:`star_leg_resistance_spread` groups each lumped net's leg terminals
by (device model, W, L, terminal role) and returns one record for every
group whose largest leg resistance exceeds its smallest by more than
:data:`LEG_RESISTANCE_SPREAD_RATIO`. :func:`attach_star_leg_spread` runs it
over a freshly injected ``parasitics`` report, adds the additive
``leg_resistance_spread`` field and appends one ``warnings`` entry per
record. When nothing is flagged nothing is added: the report is
byte-identical to a run without this check.

"Matched" is inferred from layout geometry because the extractor has no
schematic at this stage; the warning text says so. Nets on the distributed
ladder or the reduced network are not a star and are skipped, as are
hub-only terminals (``drop-r`` / ``drop-r-body``), which carry no leg
resistor.

Like the rest of the parasitics subsystem this is a **private
implementation module, not part of the public API**.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

MatchKey = tuple[str, float | None, float | None]

#: A group's largest leg resistance must exceed its smallest by more than
#: this ratio for the group to be flagged.
LEG_RESISTANCE_SPREAD_RATIO = 1.5

_MATCH_PARAMETERS = ("W", "L")


def device_match_key(device: Any) -> MatchKey:
    """``(model, W, L)`` of one ``kdb.Device``, in micrometres.

    The model is the device class name; an unnamed class falls back to its
    Python type name so two different classes never share a key. A class
    that does not define ``W`` or ``L`` (a diode, a BJT) yields ``None``
    for it -- ``Device.parameter`` raises on an undefined name, so every
    read is guarded by ``DeviceClass.has_parameter``.
    """
    device_class = device.device_class()
    model = device_class.name
    if not model:
        model = type(device_class).__name__
    return (
        model,
        *(
            device.parameter(name) if device_class.has_parameter(name) else None
            for name in _MATCH_PARAMETERS
        ),
    )


def circuit_device_match_keys(circuit: Any) -> dict[str, MatchKey]:
    """:func:`device_match_key` for every device in ``circuit``, keyed by
    ``Device.expanded_name()`` -- the spelling ``parasitics.nets[].
    terminals[].device`` carries."""
    return {
        device.expanded_name(): device_match_key(device)
        for device in circuit.each_device()
    }


def star_leg_resistance_spread(
    nets: Iterable[Mapping[str, Any]], device_keys: Mapping[str, MatchKey]
) -> list[dict[str, Any]]:
    """One record per over-spread (model, W, L, terminal role) group.

    ``nets`` is ``parasitics.nets[]`` and ``device_keys`` maps each
    ``terminals[].device`` to its :func:`device_match_key`. Only
    ``rc_model == "lumped"`` nets are stars, so only they are grouped;
    within one, a terminal is skipped when its leg carries ``0`` ohm (a
    hub-only terminal, i.e. every terminal under ``drop-r`` and the
    body-class terminals under ``drop-r-body``) or when its device is
    absent from ``device_keys`` (its geometry is unknown, so "matched"
    cannot be claimed). A group needs at least two members and a
    max/min leg ratio strictly above :data:`LEG_RESISTANCE_SPREAD_RATIO`.

    Records follow ``nets`` order, then each net's first-appearance group
    order, and a record's ``terminals`` keep the net's own emission order
    (the order of its ``R<net>_t<i>`` cards). ``min_resistance_ohm`` /
    ``max_resistance_ohm`` are the reported (rounded) leg values.
    """
    records: list[dict[str, Any]] = []
    for net_entry in nets:
        if net_entry.get("rc_model") != "lumped":
            continue
        groups: dict[tuple[str, float | None, float | None, Any], list[Any]] = {}
        for terminal in net_entry.get("terminals") or ():
            if not terminal.get("resistance_ohm"):
                continue
            key = device_keys.get(terminal.get("device"))
            if key is None:
                continue
            groups.setdefault((*key, terminal.get("terminal")), []).append(terminal)
        for (model, w_um, l_um, role), members in groups.items():
            if len(members) < 2:
                continue
            lo = min(m["resistance_ohm"] for m in members)
            hi = max(m["resistance_ohm"] for m in members)
            if hi / lo <= LEG_RESISTANCE_SPREAD_RATIO:
                continue
            records.append(
                {
                    "net": net_entry["net"],
                    "net_id": net_entry.get("net_id"),
                    "group": {
                        "model": model,
                        "w_um": w_um,
                        "l_um": l_um,
                        "terminal": role,
                    },
                    "min_resistance_ohm": lo,
                    "max_resistance_ohm": hi,
                    "ratio": round(hi / lo, 4),
                    "threshold_ratio": LEG_RESISTANCE_SPREAD_RATIO,
                    "terminals": [
                        {
                            "device": m["device"],
                            "terminal": m["terminal"],
                            "resistance_ohm": m["resistance_ohm"],
                        }
                        for m in members
                    ],
                }
            )
    return records


def _describe_group(group: Mapping[str, Any]) -> str:
    parts = [f"device model {group['model']}"]
    if group["w_um"] is not None:
        parts.append(f"W={group['w_um']} um")
    if group["l_um"] is not None:
        parts.append(f"L={group['l_um']} um")
    parts.append(f"terminal {group['terminal']}")
    return ", ".join(parts)


def format_star_leg_spread_warning(record: Mapping[str, Any]) -> str:
    """The ``warnings`` text for one spread record: the net, every member
    terminal with its leg R, the geometric basis of "matched", the fact
    that the spread is a lumped-star modelling artifact, and the
    ``--distributed-rc --critical-net`` cross-check."""
    net = record["net"]
    legs = ", ".join(
        f"{t['device']}.{t['terminal']} {t['resistance_ohm']} ohm"
        for t in record["terminals"]
    )
    return (
        f"--parasitics star leg resistances on net {net!r} differ "
        f"{record['ratio']:.2f}x across terminals matched by layout geometry "
        f"({_describe_group(record['group'])}; the extractor has no schematic "
        f"at this stage): {legs}. The spread is a lumped-star modelling "
        "artifact of the per-terminal position weights, not a property of the "
        "routed current path -- cross-check with --distributed-rc "
        f"--critical-net {net!r}. See docs/cli/extract.md's "
        "'Leg-resistance spread across matched devices' section."
    )


def attach_star_leg_spread(
    parasitics_report: dict[str, Any],
    warnings: list[str],
    circuit: Any,
) -> None:
    """Flag star leg-resistance spread on an injected ``parasitics``
    report, in place.

    Runs :func:`star_leg_resistance_spread` over the report's ``nets[]``
    with the match keys read from ``circuit`` (the netlist
    ``_inject_parasitics`` just wrote into, so every ``terminals[].device``
    still resolves). When at least one group is flagged the report gains
    the additive ``leg_resistance_spread`` field and ``warnings`` gains one
    entry per record; otherwise both are left untouched, so a run with no
    spread is byte-identical to one without this check.
    """
    records = star_leg_resistance_spread(
        parasitics_report.get("nets") or (), circuit_device_match_keys(circuit)
    )
    if not records:
        return
    parasitics_report["leg_resistance_spread"] = records
    warnings.extend(format_star_leg_spread_warning(record) for record in records)
