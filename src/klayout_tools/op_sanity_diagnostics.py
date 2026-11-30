"""Finding evaluation and diagnostic construction for the op-sanity lint,
split out of :mod:`klayout_tools.op_sanity`.

A leaf module: :class:`~klayout_tools.op_sanity.MosInstance` and
:class:`~klayout_tools.op_sanity.ParsedNetlist` are imported under
``TYPE_CHECKING`` only, never at runtime (``op_sanity`` imports this
module), so the pair stays acyclic.

Issue #5644: ``op_sanity.py`` is pinned by the ``file-size-baseline.json``
ratchet, and giving the unexpanded-instance warning a model-library-aware
wording would have grown it past its ceiling -- so the construction moved
here instead (a pure move; only the wording itself is new behaviour).
Issue #8238 moved the ``# Checks`` finding helpers here for the same
reason, again as a pure move: ``op_sanity`` imports them back for its own
calls, so every name stays reachable as ``op_sanity.<helper>`` with no
compatibility shims.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from ._jsonnum import is_finite_number

if TYPE_CHECKING:
    from .op_sanity import MosInstance, ParsedNetlist

#: Boltzmann constant over elementary charge, in volts per kelvin -- the
#: thermal-voltage scale the default triode margin is expressed in (see
#: :func:`_triode_margin_v`).
_KT_OVER_Q_V_PER_K = 8.617333262e-5

#: Default multiple of the thermal voltage ``kT/q`` used as the triode
#: margin. 2 kT/q is ~52 mV at 27 C, ~40 mV at -40 C and ~69 mV at 125 C --
#: i.e. the margin widens with temperature exactly as the moderate-inversion
#: transition it is meant to cover does, which is what makes this
#: "corner-aware" rather than one hardcoded millivolt count. Deliberately
#: small: a device sitting *within* one transition region's width of
#: ``Vdsat`` is what this warns about, not a device comfortably in
#: saturation.
_DEFAULT_TRIODE_MARGIN_KT = 2.0

#: A ``v(<node>)`` / ``v(<node>,<node>)`` reference inside a ``.meas`` card.
_MEAS_NODE_RE = re.compile(r"\bv\s*\(\s*([^),\s]+)\s*(?:,\s*([^)\s]+)\s*)?\)", re.I)

_UNEXPANDED_HEAD = (
    "could not expand subcircuit instance {name}: its definition was not "
    "found in the netlist or its `.include`d files and it is not a "
    "recognised MOS model"
)


def unexpanded_instance_diagnostics(
    unexpanded: list[str], models_lib: str | None
) -> list[dict[str, str]]:
    """One ``unsupported_hierarchy`` warning per unexpanded ``X`` instance.

    The hierarchy walk reads only the netlist body and its ``.include``
    closure -- never the model library resolved from ``models.lib``, which
    is where an open PDK ships its non-MOS device primitives (a resistor
    as a ``.subckt`` wrapper, say). When a ``models_lib`` was resolved the
    warning says the definition may live there instead of implying the
    netlist alone was searched, so a design whose operating point is *set*
    by an unlinted passive does not read as silently "clean". Without a
    resolved ``models_lib`` the original wording is kept verbatim.
    """
    if models_lib:
        tail = (
            "; if it is a PDK device primitive its definition may live in "
            "the model library (models.lib), which this lint's hierarchy "
            "walk does not read, so any devices inside it were not linted."
        )
    else:
        tail = ", so any devices inside it were not linted."
    return [
        {
            "severity": "warning",
            "code": "unsupported_hierarchy",
            "message": _UNEXPANDED_HEAD.format(name=name) + tail,
        }
        for name in unexpanded
    ]


# --------------------------------------------------------------------------- #
# Checks
# --------------------------------------------------------------------------- #


def _triode_margin_v(temperature_c: float, thresholds: dict[str, Any]) -> float:
    """Corner-aware ``Vdsat`` margin, in volts.

    ``op_lint.thresholds.triode_margin_v`` pins it absolutely; otherwise it
    is ``triode_margin_kt`` (default :data:`_DEFAULT_TRIODE_MARGIN_KT`)
    thermal voltages at *this corner's* temperature -- see that constant's
    comment for why the thermal voltage is the right scale.
    """
    explicit = thresholds.get("triode_margin_v")
    if is_finite_number(explicit):
        return float(explicit)
    multiple = thresholds.get("triode_margin_kt", _DEFAULT_TRIODE_MARGIN_KT)
    if not is_finite_number(multiple):
        multiple = _DEFAULT_TRIODE_MARGIN_KT
    kelvin = float(temperature_c) + 273.15
    return float(multiple) * _KT_OVER_Q_V_PER_K * kelvin


def _finding(
    check: str,
    severity: str,
    message: str,
    suggestion: str,
    *,
    device: MosInstance | None = None,
    node: str | None = None,
    values: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """One ``findings[]`` entry. Every key is always present (``null`` when
    it does not apply) so a consumer never has to branch on key existence --
    the same "flat, fully-populated payload" convention the rest of the JSON
    contract follows."""
    return {
        "check": check,
        "severity": severity,
        "device": device.name if device is not None else None,
        "kind": device.kind if device is not None else None,
        "node": node,
        "nodes": dict(device.nodes) if device is not None else None,
        "values": values,
        "message": message,
        "suggestion": suggestion,
    }


def _format_v(value: float | None) -> str:
    return "unknown" if value is None else f"{value:.4g} V"


def _classify_region(device: MosInstance, off_current_a: float, margin_v: float) -> str:
    """Operating region for one device from its reported values."""
    vgs = device.values["vgs_v"]
    vth = device.values["vth_v"]
    vds = device.values["vds_v"]
    vdsat = device.values["vdsat_v"]
    current = device.values["id_a"]
    if vgs is None or vth is None:
        return "unknown"
    if abs(vgs) < abs(vth):
        if current is not None and abs(current) <= off_current_a:
            return "off"
        return "subthreshold"
    if vds is None or vdsat is None:
        return "unknown"
    if abs(vds) < abs(vdsat) + margin_v:
        return "triode"
    return "saturation"


def _operating_point_findings(
    devices: list[MosInstance],
    regions: dict[str, str],
    margin_v: float,
) -> list[dict[str, Any]]:
    """``off``/``triode`` findings, one device at a time, in netlist order."""
    findings: list[dict[str, Any]] = []
    for device in devices:
        region = regions[device.name]
        values = dict(device.values)
        if region == "off":
            findings.append(
                _finding(
                    "off",
                    "error",
                    f"{device.name} ({device.kind}): |Vgs| "
                    f"{_format_v(device.values['vgs_v'])} is below |Vth| "
                    f"{_format_v(device.values['vth_v'])} and Id is "
                    f"{device.values['id_a']:.3g} A -- the device is off and "
                    "contributes no transconductance",
                    f"raise the gate bias on node `{device.nodes['gate']}` "
                    f"above Vth (or check that node has a DC path at all); "
                    "an off device makes every small-signal measurement "
                    "downstream of it meaningless",
                    device=device,
                    values=values,
                )
            )
        elif region == "triode":
            findings.append(
                _finding(
                    "triode",
                    "warning",
                    f"{device.name} ({device.kind}): |Vds| "
                    f"{_format_v(device.values['vds_v'])} is below |Vdsat| "
                    f"{_format_v(device.values['vdsat_v'])} + "
                    f"{margin_v * 1e3:.0f} mV margin -- the device is in "
                    "triode, not saturation",
                    f"give node `{device.nodes['drain']}` more headroom "
                    f"above `{device.nodes['source']}` (or reduce the "
                    "overdrive) if this device is meant to act as a "
                    "transconductor rather than a switch/resistor",
                    device=device,
                    values=values,
                )
            )
    return findings


def _wiring_findings(
    devices: list[MosInstance], ground: set[str], supply: set[str]
) -> list[dict[str, Any]]:
    """Structural "this can never work" wiring smells, computed from the
    netlist alone (no simulator needed -- see :mod:`klayout_tools.op_sanity`'s
    "Structural checks never need the simulator")."""
    findings: list[dict[str, Any]] = []
    for device in devices:
        nodes = device.nodes
        own_rail = ground if device.kind == "nmos" else supply
        other_rail = supply if device.kind == "nmos" else ground

        if device.kind in ("nmos", "pmos") and nodes["drain"] in own_rail:
            rail_name = "ground" if device.kind == "nmos" else "the positive supply"
            findings.append(
                _finding(
                    "drain_tied_to_rail",
                    "error",
                    f"{device.name} ({device.kind}): drain node "
                    f"`{nodes['drain']}` is {rail_name}, the same rail this "
                    "device's source normally returns to -- its drain "
                    "voltage can never move, so the device drives nothing",
                    "re-check the terminal order on this instance "
                    "(`<drain> <gate> <source> <bulk>`); a drain shorted to "
                    "its own rail is almost always a swapped drain/source "
                    "or a mistyped node name",
                    device=device,
                )
            )

        if nodes["gate"] == nodes["source"]:
            findings.append(
                _finding(
                    "gate_shorted_to_source",
                    "error",
                    f"{device.name} ({device.kind}): gate and source are the "
                    f"same node `{nodes['gate']}` -- Vgs is 0 by "
                    "construction, so the device is permanently off",
                    "drive the gate from the intended bias/signal node; if "
                    "a diode connection was intended, tie the gate to the "
                    "*drain*, not the source",
                    device=device,
                )
            )

        if device.kind in ("nmos", "pmos") and nodes["bulk"] not in own_rail:
            if nodes["bulk"] != nodes["source"]:
                detail = "the positive supply" if device.kind == "pmos" else "ground"
                extra = " and is the other rail" if nodes["bulk"] in other_rail else ""
                findings.append(
                    _finding(
                        "bulk_not_tied",
                        "warning",
                        f"{device.name} ({device.kind}): bulk node "
                        f"`{nodes['bulk']}` is tied to neither its own "
                        f"source `{nodes['source']}` nor {detail}{extra} -- "
                        "the body effect (and any forward-biased junction) "
                        "is not what the sizing assumed",
                        f"tie the bulk to {detail}, or to the device's own "
                        "source if this is a deep-nwell/isolated device "
                        "that genuinely needs it",
                        device=device,
                    )
                )
    return findings


def _hygiene_findings(
    parsed: ParsedNetlist,
    declared_nodes: list[tuple[str, str]],
    ground: set[str],
    supply: set[str],
) -> list[dict[str, Any]]:
    """Netlist-hygiene findings: a declared I/O node that is not in the
    netlist at all, and a node with exactly one terminal on it."""
    findings: list[dict[str, Any]] = []
    for node, origin in declared_nodes:
        if node in parsed.nodes:
            continue
        findings.append(
            _finding(
                "missing_node",
                "error",
                f"declared node `{node}` ({origin}) does not appear "
                "anywhere in the netlist",
                "fix the spelling, or add the missing connection -- a "
                "measurement referencing a node the netlist never creates "
                "can only ever report 0 V or fail outright",
                node=node,
            )
        )

    for node in sorted(parsed.node_degree):
        if node in ground or node in supply:
            continue
        if parsed.node_degree[node] != 1:
            continue
        findings.append(
            _finding(
                "floating_node",
                "warning",
                f"node `{node}` has exactly one element terminal on it -- "
                "it is floating, with no DC path to anywhere",
                "connect it, or give it a DC reference (`.options rshunt`); "
                "a floating node is the usual cause of the singular-matrix / "
                "gmin-stepping narration `klt sim` classifies separately",
                node=node,
            )
        )
    return findings


def _declared_nodes(
    request: dict[str, Any], op_lint: dict[str, Any]
) -> list[tuple[str, str]]:
    """Node names the request claims exist, each paired with where the claim
    came from (for the finding's message).

    Two sources: an explicit ``op_lint.nodes`` declaration (a flat list, or
    an ``{"inputs": [...], "outputs": [...]}`` object), and every
    ``v(<node>)`` reference inside the request's own measurements -- the
    latter is what makes the common Loop A failure ("my measurement reads a
    node that does not exist") a named finding instead of a silent 0 V.

    A measurement contributes its ``v(...)`` references whether it is declared
    as a ``.meas`` card (``spice``) or as a post-analysis expression (``expr``,
    issue #2533) -- see :func:`_measurement_node_references`.
    """
    collected: list[tuple[str, str]] = []
    seen: set[str] = set()

    def _add(node: str, origin: str) -> None:
        lowered = node.strip().lower()
        if not lowered or lowered in seen:
            return
        seen.add(lowered)
        collected.append((lowered, origin))

    declared = op_lint.get("nodes")
    if isinstance(declared, list):
        for node in declared:
            _add(str(node), "op_lint.nodes")
    elif isinstance(declared, dict):
        for role in ("inputs", "outputs"):
            for node in declared.get(role) or []:
                _add(str(node), f"op_lint.nodes.{role}")

    for node, origin in _measurement_node_references(request):
        _add(node, origin)
    return collected


def _measurement_node_references(
    request: dict[str, Any],
) -> list[tuple[str, str]]:
    """Every ``v(<node>)`` reference in the request's own measurements, paired
    with the measurement name it came from.

    Scans both declarable measurement forms: a ``.meas`` card (``spice``) and
    a post-analysis expression (``expr``, issue #2533). ``expr`` is
    specifically how an *operating-point* quantity is declared -- the very
    analysis this lint runs -- so leaving it unscanned would blind the lint to
    exactly the measurements most likely to reach it.

    Also scans each ``analysis_steps[].measurements[]`` entry (issue #2482),
    reported as ``<step>.<name>`` -- with a step sequence, the top-level list
    holds only derived expressions, and the node references live in the
    steps.

    Split out of :func:`_declared_nodes` so that function's branch count does
    not grow with the number of scanned fields (see
    ``scripts/check_complexity_baseline.py``).
    """
    references: list[tuple[str, str]] = []
    for label, spec in _all_measurement_specs(request):
        origin = f"measurement {label!r}"
        for field in ("spice", "expr"):
            text = spec.get(field)
            if not isinstance(text, str):
                continue
            for match in _MEAS_NODE_RE.finditer(text):
                references.extend((group, origin) for group in match.groups() if group)
    return references


def _all_measurement_specs(
    request: dict[str, Any],
) -> list[tuple[str, dict[str, Any]]]:
    """``(label, spec)`` for every measurement object the request declares:
    the top-level ``measurements[]`` (shape-checked by
    :func:`klayout_tools.op_sanity.load_request`), then each
    ``analysis_steps[]`` step's own (``<step>.<name>``), whose malformed
    entries are skipped -- ``klt sim`` owns validating those."""
    specs = [
        (str(spec.get("name", "?")), spec) for spec in request.get("measurements", [])
    ]
    steps = request.get("analysis_steps")
    for step in steps if isinstance(steps, list) else []:
        if not isinstance(step, dict) or not isinstance(step.get("measurements"), list):
            continue
        specs.extend(
            (f"{step.get('name', '?')}.{spec.get('name', '?')}", spec)
            for spec in step["measurements"]
            if isinstance(spec, dict)
        )
    return specs
