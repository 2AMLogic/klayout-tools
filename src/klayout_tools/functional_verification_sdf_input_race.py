"""Issue #11859: report a stimulus that races the annotated clock tree.

A routed netlist has a clock tree. Annotating its ``IOPATH`` delays gives the
tree an insertion delay, so a flop sees a clock edge later than the port does.
A bench that changes a DUT input on the port's active edge (``await
RisingEdge(clk)``, then drive) then changes it *before* the flop is clocked,
and a short data path lets the flop sample the new value one cycle early. The
values are wrong at every clock period, the unannotated run of the same bench
passes, and STA stays clean where the input ports are unconstrained.

This module watches for exactly that. For each data/clock pin pair the SDF's
``SETUP``/``HOLD`` checks name, the clock pin is traced back through
``INTERCONNECT`` and single-input ``IOPATH`` entries to its top-level port. A
generated root samples the data pin whenever that port moves and compares at
the pin's own clock edge; a difference, after a data input changed and with no
asynchronous set/reset held, is reported as ``environment.sdf.input_race``. It
is report-only: the verdict stays the bench's, and a run with no race carries
no field. A pin that cannot be traced or resolved is left unwatched, never
refused.

"A data input changed" means any of them: inputs are not traced to data pins.
With a bench that drives on the active edge, a long path that legitimately
settles between the port edge and the cell's own edge is listed too.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Any

from . import sdf_syntax
from ._text import read_text
from .functional_verification_base import _with_root_before_annotator
from .functional_verification_hdl_units import _verilog_time_units
from .functional_verification_sdf_instance import _sdf_scope_and_ports
from .functional_verification_sdf_rename import _sdf_divider, _split_sdf_path
from .functional_verification_sdf_timing_monitors import (
    _items,
    _module_ports,
    _pin_reference,
    _plain_pin,
    _ports_and_limits,
    prepare_timing_checks,
)
from .functional_verification_sdf_timing_report import sdf_timing_checks_verdict
from .functional_verification_sdf_unit_syntax import (
    _SDF_CELL_RE,
    _SDF_DELAY_RE,
    _sdf_cell_target,
)

INPUT_RACE_MODULE = "klt_sdf_input_race"
#: One line per raced pin and ``vvp`` run: its index in the plan. A file of its
#: own, so a buffered transcript cannot split a line.
INPUT_RACE_LOG = "klt_sdf_input_race.log"
#: Pins listed in the report before ``count`` alone stands.
_MAX_LISTED = 50

INPUT_RACE_REASON = (
    "A data input changed after a clock edge at its port, and these sequential "
    "cells' data pins changed before the annotated clock tree delivered that "
    "edge to them, so each sampled a newer value than it held at the port "
    "edge. A stimulus that drives inputs too early does this. Inputs are not "
    "traced to pins, so this does not by itself rule out a timing problem. "
    "Drive inputs after the clock has reached every cell (for example on the "
    "inactive edge) and run again."
)

_TIMINGCHECK_RE = re.compile(r"\(\s*TIMINGCHECK\b", re.IGNORECASE)
_ENTRY_KEYWORD_RE = re.compile(r"\(\s*([A-Za-z]+)")
_SIMPLE_NAME = re.compile(r"[A-Za-z_][\w$]*")
_SAMPLING_KINDS = frozenset({"SETUP", "HOLD", "SETUPHOLD"})
_ASYNC_KINDS = frozenset({"RECOVERY", "REMOVAL", "RECREM"})


@dataclass(frozen=True)
class _Sample:
    """One watched data pin: what the report names it, then the hierarchical
    references the monitor reads. ``held`` is one ``(reference, level)`` per
    asynchronous pin of the cell, the level at which it is asserted."""

    instance: str
    data_pin: str
    clock_pin: str
    clock_port: str
    edge: str
    data_ref: str
    clock_ref: str
    port_ref: str
    held: tuple[tuple[str, str], ...]


@dataclass
class _Netlist:
    """What the SDF says about connectivity and which pins sample what."""

    divider: str
    #: ``INTERCONNECT`` destination -> source, as full SDF paths.
    drivers: dict[str, str]
    #: ``(instance, output pin)`` -> its ``IOPATH`` input pins.
    arcs: dict[tuple[str, str], set[str]]
    #: ``(instance, data pin, clock edge, clock pin)``, first-seen order.
    samples: dict[tuple[str, str, str, str], None]
    #: ``instance`` -> ``(async pin, asserted level)`` pairs.
    held: dict[str, set[tuple[str, str]]]


def _section_entries(syntax: str, start: int) -> Iterator[tuple[str, int, int]]:
    """``(KEYWORD, start, end)`` of each clause directly inside the one at
    ``start``."""
    for entry, entry_end in sdf_syntax.child_clauses(syntax, start + 1):
        keyword = _ENTRY_KEYWORD_RE.match(syntax, entry)
        yield keyword[1].upper() if keyword else "", entry, entry_end


def _leading_ports(text: str, syntax: str, start: int, end: int) -> list[str]:
    """The two port specs a delay entry opens with, edge keywords dropped."""
    keyword = _ENTRY_KEYWORD_RE.match(syntax, start)
    assert keyword is not None
    ports = []
    for item in _items(text, syntax, keyword.end(), end)[:2]:
        if item[0] == "token":
            ports.append(item[1])
        elif item[1] in ("posedge", "negedge"):
            ports.append(item[2])
    return ports


def _read_delays(
    text: str, syntax: str, section: int, instance: str, netlist: _Netlist
) -> None:
    prefix = instance + netlist.divider if instance else ""
    for _, group, _end in _section_entries(syntax, section):
        for kind, entry, entry_end in _section_entries(syntax, group):
            if kind not in ("IOPATH", "INTERCONNECT"):
                continue
            ports = _leading_ports(text, syntax, entry, entry_end)
            if len(ports) != 2:
                continue
            if kind == "INTERCONNECT":
                netlist.drivers[prefix + ports[1]] = prefix + ports[0]
            else:
                netlist.arcs.setdefault((instance, ports[1]), set()).add(ports[0])


def _read_checks(
    text: str, syntax: str, section: int, instance: str, netlist: _Netlist
) -> None:
    for kind, entry, entry_end in _section_entries(syntax, section):
        if kind not in _SAMPLING_KINDS | _ASYNC_KINDS:
            continue
        keyword = _ENTRY_KEYWORD_RE.match(syntax, entry)
        assert keyword is not None
        read = _ports_and_limits(_items(text, syntax, keyword.end(), entry_end))
        if read is None or len(read[0]) != 2:
            continue
        first, clock = (_plain_pin(pin) for pin in read[0])
        if first is None or clock is None or not clock.edge:
            continue
        if kind in _SAMPLING_KINDS:
            netlist.samples[(instance, first.name, clock.edge, clock.name)] = None
        elif first.edge:
            # The recovery edge releases the pin, so the other level holds.
            level = "1'b0" if first.edge == "posedge" else "1'b1"
            netlist.held.setdefault(instance, set()).add((first.name, level))


def _read_netlist(paths: Sequence[str]) -> _Netlist:
    netlist = _Netlist(".", {}, {}, {}, {})
    for path in paths:
        text = read_text(path)
        if text is None:
            continue
        netlist.divider = _sdf_divider(text)
        syntax = sdf_syntax.mask_syntax(text)
        for start, end in sdf_syntax.file_clauses(syntax):
            if not _SDF_CELL_RE.match(syntax, start):
                continue
            _, instance = _sdf_cell_target(text, syntax, start, end)
            for section, _ in sdf_syntax.child_clauses(syntax, start + 1):
                if _SDF_DELAY_RE.match(syntax, section):
                    _read_delays(text, syntax, section, instance, netlist)
                elif _TIMINGCHECK_RE.match(syntax, section):
                    _read_checks(text, syntax, section, instance, netlist)
    return netlist


def _clock_port(netlist: _Netlist, pin_path: str) -> str | None:
    """The top-level port ``pin_path`` is clocked from, walking back through
    buffers, inverters and clock gates (one ``IOPATH`` input each); ``None``
    for a clock the SDF does not trace to one port."""
    node, seen = pin_path, set()
    while node in netlist.drivers and node not in seen:
        seen.add(node)
        parts = _split_sdf_path(netlist.drivers[node], netlist.divider)
        if len(parts) == 1:
            return re.sub(r"\\(.)", r"\1", parts[0])
        instance = netlist.divider.join(parts[:-1])
        inputs = netlist.arcs.get((instance, parts[-1]), set())
        if len(inputs) != 1:
            return None
        node = instance + netlist.divider + next(iter(inputs))
    return None


def _traced_pins(
    sdf: dict[str, Any],
) -> tuple[_Netlist, dict[tuple[str, str, str, str], str]]:
    """The SDF's connectivity and ``sample -> clock port`` for each sampled pin
    whose clock traces to one.

    The annotated copies carry any instance renames the build applied, so they
    are read first. A normalization drop can cut a clock path out of them
    (``entries: "interconnect"`` removes every buffer arc), so a pin left
    untraced has them read again beside the snapshot, which is complete."""
    paths = list(sdf.get("annotate_paths") or [])
    while True:
        netlist = _read_netlist(paths)
        traced = {}
        for key in netlist.samples:
            instance, _, _, clock_pin = key
            port = _clock_port(netlist, f"{instance}{netlist.divider}{clock_pin}")
            if port is not None:
                traced[key] = port
        snapshot = sdf.get("snapshot")
        if len(traced) == len(netlist.samples) or snapshot in (None, *paths):
            return netlist, traced
        paths.insert(0, snapshot)


def _spell(name: str) -> str:
    """``name`` as a Verilog identifier. A netlist instance called ``a[0]``
    is one escaped identifier, never an index, so it stays escaped."""
    return name if _SIMPLE_NAME.fullmatch(name) else f"\\{name} "


def _plan(
    sdf: dict[str, Any],
    sources: list[str],
    hdl_toplevel: str,
    verilog_tb: dict[str, Any] | None,
) -> tuple[list[_Sample], list[str]]:
    """``(watched pins, data-input references)`` for this build."""
    # Imported here, as ``prepare_timing_checks`` does: both modules import
    # this package's facade.
    from .functional_verification_sdf import (
        _parse_toplevel_ports,
        _read_verilog_source_texts,
    )
    from .functional_verification_sdf_pipeline import _sdf_annotate_scope

    netlist, traced = _traced_pins(sdf)
    if not traced:
        return [], []

    texts = _read_verilog_source_texts(sources)
    units = _verilog_time_units(texts, None)
    scope_module, scope_ports = _sdf_scope_and_ports(
        sources,
        hdl_toplevel,
        sdf.get("scope"),
        _parse_toplevel_ports(sources, hdl_toplevel),
    )
    top_ports = _module_ports(sources, texts, scope_module)
    prefix = _sdf_annotate_scope(verilog_tb, sdf.get("scope"))
    cell_ports: dict[str, Any] = {}

    samples = []
    for (instance, data_pin, edge, clock_pin), port in traced.items():
        parts = [
            re.sub(r"\\(.)", r"\1", part)
            for part in _split_sdf_path(instance, netlist.divider)
        ]
        module = units.follow(units.top.get(scope_module), parts)
        port_ref = _pin_reference(port, top_ports)
        if module is None or port_ref is None:
            continue
        if module.name not in cell_ports:
            cell_ports[module.name] = _module_ports(sources, texts, module.name)
        ports = cell_ports[module.name]
        scope = ".".join([prefix, *(_spell(part) for part in parts)])
        data_ref = _pin_reference(data_pin, ports)
        clock_ref = _pin_reference(clock_pin, ports)
        if data_ref is None or clock_ref is None:
            continue
        held = tuple(
            (f"{scope}.{ref}", level)
            for pin, level in sorted(netlist.held.get(instance, ()))
            if (ref := _pin_reference(pin, ports)) is not None
        )
        samples.append(
            _Sample(
                instance=instance,
                data_pin=data_pin,
                clock_pin=clock_pin,
                clock_port=port,
                edge=edge,
                data_ref=f"{scope}.{data_ref}",
                clock_ref=f"{scope}.{clock_ref}",
                port_ref=f"{prefix}.{port_ref}",
                held=held,
            )
        )

    clocks = {port.partition("[")[0] for port in traced.values()}
    inputs = [
        f"{prefix}.{_spell(name)}"
        for direction, _, name in scope_ports
        if direction == "input" and name not in clocks
    ]
    return samples, inputs


def _monitor_text(
    samples: Sequence[_Sample], inputs: Sequence[str], log_path: str
) -> str:
    """The ``klt_sdf_input_race`` root. ``$simtime`` orders the last data-input
    change against the last clock-port edge; each pin reports once. It declares
    no ``timeunit``, so it takes the one in force beside the annotation shim."""
    escaped = log_path.replace("\\", "\\\\").replace('"', '\\"')
    lines = [
        "// Generated by klt functional-verification -- do not edit.",
        f"module {INPUT_RACE_MODULE};",
        f'  integer fd = $fopen("{escaped}", "a");',
        "  reg [63:0] data_time;",
        f"  always @({' or '.join(inputs)}) data_time = $simtime;",
    ]
    by_port: dict[str, list[int]] = {}
    for index, sample in enumerate(samples):
        by_port.setdefault(sample.port_ref, []).append(index)
    for number, (port_ref, members) in enumerate(by_port.items()):
        lines.append(f"  reg [63:0] edge_time{number};")
        lines += [f"  reg s{i}; reg r{i} = 0;" for i in members]
        lines += [f"  always @({port_ref}) begin", f"    edge_time{number} = $simtime;"]
        lines += [f"    s{i} = {samples[i].data_ref};" for i in members]
        lines.append("  end")
        for i in members:
            sample = samples[i]
            condition = " && ".join(
                [
                    f"!r{i}",
                    f"data_time >= edge_time{number}",
                    f"(s{i} === 1'b0 || s{i} === 1'b1)",
                    f"{sample.data_ref} !== s{i}",
                    *(f"{ref} !== {level}" for ref, level in sample.held),
                ]
            )
            lines += [
                f"  always @({sample.edge} {sample.clock_ref})",
                f"    if ({condition}) begin",
                f'      r{i} = 1; $fdisplay(fd, "{i}");',
                "    end",
            ]
    return "\n".join([*lines, "endmodule", ""])


def prepare_sdf_monitors(
    sdf: dict[str, Any],
    sources: list[str],
    build_args: list[str],
    hdl_toplevel: str,
    verilog_tb: dict[str, Any] | None,
    output_dir: str,
) -> tuple[list[str], list[str]]:
    """``(sources, build_args)`` with every generated monitor root appended:
    the opt-in timing checks, then the input-race watch whenever the SDF names
    a data pin whose clock traces to a port. The plan is stashed on ``sdf``
    for the report."""
    sources, build_args = prepare_timing_checks(
        sdf, sources, build_args, hdl_toplevel, verilog_tb, output_dir
    )
    samples, inputs = _plan(sdf, sources, hdl_toplevel, verilog_tb)
    if not samples or not inputs:
        return sources, build_args
    log_path = os.path.join(output_dir, INPUT_RACE_LOG)
    if os.path.lexists(log_path):
        os.remove(log_path)
    module_path = os.path.join(output_dir, f"{INPUT_RACE_MODULE}.v")
    with open(module_path, "w", encoding="utf-8") as handle:
        handle.write(_monitor_text(samples, inputs, log_path))
    sdf["input_race_plan"] = (samples, log_path)
    build_args = _with_root_before_annotator(build_args, INPUT_RACE_MODULE)
    return [*sources, module_path], build_args


def input_race_report(
    samples: Sequence[_Sample], log_path: str
) -> dict[str, Any] | None:
    """``environment.sdf.input_race`` from the monitor's log (the union over
    seeds), or ``None`` when no watched pin raced."""
    raced = {int(line) for line in (read_text(log_path) or "").split()}
    pins = [samples[i] for i in sorted(raced) if i < len(samples)]
    if not pins:
        return None
    return {
        "monitored": len(samples),
        "count": len(pins),
        "pins": [
            {
                "instance": pin.instance,
                "data_pin": pin.data_pin,
                "clock_pin": pin.clock_pin,
                "clock_port": pin.clock_port,
            }
            for pin in pins[:_MAX_LISTED]
        ],
        "pins_truncated": len(pins) > _MAX_LISTED,
        "reason": INPUT_RACE_REASON,
    }


def sdf_monitor_verdicts(
    sdf: dict[str, Any] | None,
    report: dict[str, Any],
    run_specs: Sequence[dict[str, Any]],
    *,
    bench: str,
    repo_root: str | None,
) -> None:
    """After the runs: fold each monitor's evidence into ``report``."""
    sdf_timing_checks_verdict(sdf, report, run_specs, bench=bench, repo_root=repo_root)
    plan = (sdf or {}).get("input_race_plan")
    if not plan:
        return
    block = input_race_report(*plan)
    if block is not None:
        report["environment"]["sdf"]["input_race"] = block
