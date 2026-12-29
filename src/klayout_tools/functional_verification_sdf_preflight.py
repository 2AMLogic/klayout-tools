"""Pre-build ``options.sdf`` refusals of ``klt functional-verification``: what
would otherwise abort ``vvp``, or only be reported after the build and the run.

Issue #11990 (measured on Icarus 13.0): ``$sdf_annotate`` inserts at most one
interconnect modpath per bit of a top-level input bus, for the last load
elaborated on it (#5705). A nonzero ``INTERCONNECT`` from that bit onto an
instance declared earlier than another instance on it therefore never
annotates, in any SDF order. The post-run gate already refuses such a run
(#5769); this module says so before the build.

The check is one-sided: it refuses only when the netlist shows a later
instance on the same bit. Only the root module's direct, scalar
``.pin(port[i])`` connections count. Anything else -- an ``assign`` alias, a
concatenation or whole-bus connection, two pins of the last instance, a
deeper destination path, a netlist the gate-level parser cannot read -- is
left to the post-run gate.
"""

from __future__ import annotations

import re
from typing import Any

from ._verilog_netlist_parse import GateLevelModule, flat_gate_level_wiring
from ._verilog_text import split_top_level, split_verilog_modules
from .functional_verification_base import FunctionalVerificationError
from .functional_verification_sdf import (
    _SDF_BUS_PORT_TOKEN_RE,
    _SDF_INTERCONNECT_HEAD_RE,
    _read_sdf_text,
    _read_verilog_source_texts,
    _reject_sdf_escaped_divider_interconnects,
    _reject_sdf_mis_scoped_top_cell,
    _sdf_interconnect_entries,
    _sdf_interconnect_is_zero_delay,
)
from .functional_verification_sdf_instance import (
    _non_ansi_gate_level_chunk,
    _reject_sdf_unresolvable_scopes,
)
from .functional_verification_sdf_internal_bus import _reject_sdf_internal_bus_delays
from .functional_verification_sdf_rename import _sdf_divider, _split_sdf_path
from .functional_verification_sdf_steps import _bus_input_port_names
from .sdf_syntax import mask_comments


def _reject_unannotatable_sdf(
    snapshot: str,
    sdf: dict[str, Any],
    sources: list[str],
    hdl_toplevel: str,
    parameters: dict[str, Any],
) -> None:
    """Refuse, before generating the build scaffolding, what would otherwise
    abort ``vvp`` rather than read as a request error: an escaped-divider
    pin/port in an ``INTERCONNECT`` (#1890; an *instance* of that shape is
    renamed instead, #2897), an SDF rooted below the annotation scope
    (#4521), an endpoint naming an instance the netlist lacks (#3740); a
    delay on an internal bus bit, which never annotates (#11977); and
    ``request.parameters``, whose override would silently target the
    generated wrapper instead of the real DUT (#1056)."""
    _reject_sdf_escaped_divider_interconnects(snapshot)
    _reject_sdf_mis_scoped_top_cell(snapshot, sources, hdl_toplevel, sdf.get("scope"))
    _reject_sdf_unresolvable_scopes(snapshot, sources, hdl_toplevel, sdf.get("scope"))
    _reject_sdf_internal_bus_delays(snapshot, sources, hdl_toplevel, sdf.get("scope"))
    if parameters:
        raise FunctionalVerificationError(
            "request.parameters cannot currently be combined with "
            "options.sdf on Icarus: the top-level-port workaround "
            "(issue #1056) elaborates a generated wrapper module as the "
            "new -s root, and cocotb's own parameter-override syntax "
            "would then target that wrapper instead of the real DUT"
        )


def _unaliased_netlist_module(
    source_paths: list[str], module: str
) -> GateLevelModule | None:
    """``module``'s instances with each connection as written, or ``None`` when
    the gate-level parser cannot read them. ``assign`` statements are left
    out: Icarus does not treat a net alias as the port bit's own net."""
    header = re.compile(rf"\bmodule\s+{re.escape(module)}(?![\w$]).*", re.DOTALL)
    for text in _read_verilog_source_texts(source_paths):
        for chunk in split_verilog_modules(text)[:-1]:
            match = header.search(chunk)
            if match is None:
                continue
            normalized = _non_ansi_gate_level_chunk(match.group(), module)
            if normalized is None:
                return None
            structural = [
                statement
                for statement in split_top_level(normalized[0], seps=";")
                if not re.match(r"assign(?![\w$])", statement)
            ]
            try:
                return flat_gate_level_wiring(
                    " ;\n".join(structural) + " ;\nendmodule"
                )[0]
            except Exception:  # A preflight that cannot read it must not fail.
                return None
    return None


def _sdf_shadowed_bus_port_loads(
    module: GateLevelModule, bus_ports: set[str]
) -> dict[tuple[str, str], str]:
    """``{(instance, pin): bit}`` for every instance pin on a bit of a bus input
    that a later-declared instance is also connected to."""
    loads: dict[str, list[tuple[str, str]]] = {}
    for instance in module.instances:
        for pin, net in instance.connections.items():
            if not isinstance(net, str):
                continue
            bit = _SDF_BUS_PORT_TOKEN_RE.match(net)
            if bit is not None and bit.group(1) in bus_ports:
                loads.setdefault(net, []).append((instance.name, pin))
    return {
        (instance, pin): bit
        for bit, pins in loads.items()
        for instance, pin in pins
        if instance != pins[-1][0]
    }


def _reject_sdf_bus_port_fanout_interconnects(
    sdf_path: str,
    source_paths: list[str],
    module_name: str,
    ports: list[tuple[str, str, str]],
    renamed: list[dict[str, str]],
    dropped_report: dict[str, dict[str, Any]],
) -> None:
    """Raise over every nonzero root-cell ``INTERCONNECT`` entry that runs from
    a bus input bit onto a pin :func:`_sdf_shadowed_bus_port_loads` names
    (issue #11990). ``renamed`` maps renamed instances (#2897) back to their
    netlist names; ``dropped_report`` rides along as the refusal's
    ``details``, like the post-run gate's (#5854)."""
    bus_ports = _bus_input_port_names(ports)
    if not bus_ports:
        return
    module = _unaliased_netlist_module(source_paths, module_name)
    if module is None:
        return
    shadowed = _sdf_shadowed_bus_port_loads(module, bus_ports)
    text = _read_sdf_text(sdf_path) if shadowed else None
    if text is None:
        return
    divider = _sdf_divider(text)
    original_names = {entry["to"]: entry["from"] for entry in renamed}
    arcs: dict[str, None] = {}
    for cell_instance, _, entry in _sdf_interconnect_entries(mask_comments(text)):
        head = _SDF_INTERCONNECT_HEAD_RE.match(entry)
        if cell_instance not in ("", "*") or head is None:
            continue
        sink = _split_sdf_path(head.group(2), divider, unescape=True)
        if (
            len(sink) != 2
            or shadowed.get((sink[0], sink[1])) != head.group(1)
            or _sdf_interconnect_is_zero_delay(entry)
        ):
            continue
        instance = original_names.get(sink[0], sink[0])
        arcs[f"{head.group(1)} → {instance}.{sink[1]}"] = None
    if not arcs:
        return
    named = ", ".join(list(arcs)[:5])
    more = f" (+{len(arcs) - 5} more)" if len(arcs) > 5 else ""
    error = FunctionalVerificationError(
        "options.sdf: Icarus Verilog cannot annotate the nonzero INTERCONNECT "
        "delay(s) from a bit of a top-level input bus to these instance "
        f"pin(s): {named}{more}. $sdf_annotate inserts at most one "
        "interconnect modpath per such bit, and a later-declared instance on "
        "the same bit takes it (issue #5705), so the run was refused before "
        "the simulator build. Workaround: insert a buffer on that bit in the "
        "netlist, so every load is driven by the buffer's output pin, and "
        "regenerate the SDF from that netlist"
    )
    if dropped_report:
        error.details = {"sdf": {"dropped": dropped_report}}
    raise error
