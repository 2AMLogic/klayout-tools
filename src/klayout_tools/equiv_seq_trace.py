"""Leaf helpers for the ``"yosys-sequential"`` engine's stage-2 trace: the
multi-cycle ``sat -seq`` table parser, the multi-cycle counterexample
builder, and the multi-cycle simulation testbench and replay helpers
(#8734). The flattened-netlist port parser lives in
:mod:`klayout_tools.equiv_seq_ports` (#10930), which this module re-imports
under the names that predate the split, as does the clock-port parser its
testbench's drive order reads (#10948). Split out of ``equiv_sequential.py``
so that module and ``equiv_counterexample.py`` no longer import each other;
every name this module exported before the split is re-exported from
:mod:`klayout_tools.equiv_sequential`.
"""

from __future__ import annotations

import re
from collections.abc import Collection
from typing import Any

from .equiv_errors import EquivError
from .equiv_replay import (
    DEFAULT_SIM_BACKEND,
    diverging_names,
    run_counterexample_confirmation,
)
from .equiv_replay_linewrap import instance_lines
from .equiv_seq_ports import (  # noqa: F401  (re-exported)
    _MODULE_END_RE,
    _MODULE_START_RE,
    _PORT_DECL_RE,
    _clock_inputs,
    _parse_module_port_decls,
    _parse_module_ports,
)
from .equiv_yosys import _decode_bin

#: Multi-cycle counterpart of `_SIGNAL_TABLE_HEADER_RE`/`_parse_signal_table`
#: -- `sat -seq N`'s own dump prepends a leading "Time" column and repeats
#: the "Signal Name / Dec / Hex / Bin" table once per timestep (see
#: `_parse_multicycle_signal_table`).
_SEQ_TIME_HEADER_RE = re.compile(r"Time Signal Name.*Bin\s*$")

_SEQ_SIM_DISPLAY_RE = re.compile(r"^EQUIV_SIM_CYCLE (\d+) (gold|gate) (\S+) ([01xz]+)$")

#: A Verilog-2005 *simple* identifier: no escape needed when emitting it
#: into generated source. Anything else (a flattened hierarchical name
#: `q.x`, a bit-blasted `q[0]`, a path-shaped `top/u1/z`) must be written as
#: a whitespace-terminated escaped identifier -- see `_verilog_ident`.
_SIMPLE_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*$")


def _verilog_ident(name: str) -> str:
    """Render ``name`` -- a port name as
    :func:`_parse_module_ports`/:func:`_parse_multicycle_signal_table`
    return it, i.e. already stripped of Yosys's leading ``\\`` -- as a
    legal Verilog identifier for emission into generated source.

    Simple identifiers pass through verbatim, so every testbench this
    module already generated is byte-for-byte unchanged. A name that is not
    a simple identifier (a flattened hierarchical output ``q.x``, a
    bit-blasted ``q[0]``) becomes a Verilog *escaped* identifier: a leading
    ``\\`` and a **trailing space**, which is the escape's terminator and
    therefore part of the token, not decoration (issue #1999).
    """
    if _SIMPLE_IDENT_RE.match(name):
        return name
    return f"\\{name} "


def _parse_multicycle_signal_table(stdout: str) -> dict[str, dict[str, str]]:
    """Parse ``sat -seq N -show-...``'s multi-cycle ``Time Signal Name ...
    Bin`` table into ``{time_label: {signal_name: bin_string}}``.

    ``time_label`` is ``"init"`` for the pre-first-cycle sample-tracking
    block ``clk2fflogic``'s own internal helper signals populate (discarded
    by :func:`_build_sequential_counterexample`, which only wants the
    numbered cycles) or a stringified cycle number (``"1"``, ``"2"``, ...)
    for every other block. Mirrors :func:`_parse_signal_table`'s own
    whitespace-split parsing, generalised for the extra leading "Time"
    column and the repeated per-timestep table blocks."""
    lines = stdout.splitlines()
    cycles: dict[str, dict[str, str]] = {}
    seen_header = False
    in_table = False
    for line in lines:
        if not seen_header:
            if _SEQ_TIME_HEADER_RE.search(line):
                seen_header = True
            continue
        stripped = line.strip()
        if stripped.startswith("----"):
            in_table = True
            continue
        if not in_table:
            continue
        if not stripped:
            break
        parts = stripped.split()
        if len(parts) < 4:
            break
        time_label = parts[0]
        name = parts[1].removeprefix("\\")
        bin_str = parts[-1]
        cycles.setdefault(time_label, {})[name] = bin_str
    return cycles


def _build_sequential_counterexample(
    cycles: dict[str, dict[str, str]], ports: dict[str, str]
) -> dict[str, Any]:
    """Turn :func:`_parse_multicycle_signal_table`'s parsed per-cycle signal
    dump into the documented multi-cycle ``counterexample`` shape: a
    ``cycles`` list (each entry the same ``inputs``/``gold_outputs``/
    ``gate_outputs``/``diverging_outputs`` shape the combinational engine's
    own :func:`_build_counterexample` produces, plus ``time``), a top-level
    ``diverging_outputs`` (the union across every cycle), and
    ``first_diverging_cycle`` (the earliest cycle with a nonempty
    ``diverging_outputs``, or ``None``).

    Every port's gold/gate values are read from the ``<name>_gold``/
    ``<name>_gate`` signal pair ``-show`` dumped (see
    :func:`_write_sequential_stage2_script`) -- for an ``input`` port, both
    sides are ``equiv_make``-matched and asserted equal by construction, so
    only the gold-side value is recorded once (matching the combinational
    engine's own single-vector ``inputs`` shape); for an ``output``/
    ``inout`` port, both sides are recorded separately so a genuine
    divergence is visible.
    """
    time_labels = sorted((label for label in cycles if label != "init"), key=int)
    cycle_entries: list[dict[str, Any]] = []
    diverging_union: set[str] = set()

    for label in time_labels:
        signals = cycles[label]
        inputs: dict[str, Any] = {}
        gold_outputs: dict[str, Any] = {}
        gate_outputs: dict[str, Any] = {}

        for name, direction in ports.items():
            gold_bin = signals.get(f"{name}_gold")
            gate_bin = signals.get(f"{name}_gate")
            if direction == "input":
                bin_str = gold_bin if gold_bin is not None else gate_bin
                if bin_str is not None:
                    inputs[name] = {
                        "bin": bin_str,
                        "width": len(bin_str),
                        "value": _decode_bin(bin_str),
                    }
            else:
                if gold_bin is not None:
                    gold_outputs[name] = {
                        "bin": gold_bin,
                        "width": len(gold_bin),
                        "value": _decode_bin(gold_bin),
                    }
                if gate_bin is not None:
                    gate_outputs[name] = {
                        "bin": gate_bin,
                        "width": len(gate_bin),
                        "value": _decode_bin(gate_bin),
                    }

        diverging = sorted(
            name
            for name in gold_outputs
            if name in gate_outputs
            and gold_outputs[name]["bin"] != gate_outputs[name]["bin"]
        )
        diverging_union.update(diverging)
        cycle_entries.append(
            {
                "time": int(label),
                "inputs": inputs,
                "gold_outputs": gold_outputs,
                "gate_outputs": gate_outputs,
                "diverging_outputs": diverging,
            }
        )

    first_diverging_cycle = next(
        (entry["time"] for entry in cycle_entries if entry["diverging_outputs"]),
        None,
    )

    return {
        "cycles": cycle_entries,
        "diverging_outputs": sorted(diverging_union),
        "first_diverging_cycle": first_diverging_cycle,
        "confirmed_by_simulation": None,
        "simulation": None,
        "simulation_cross_check": None,
    }


def _testbench_net_widths(
    counterexample: dict[str, Any],
    ports: dict[str, str],
    port_widths: dict[str, int] | None,
) -> dict[str, int]:
    """``{port_name: width}`` for every port in ``ports``, the width its
    confirmation-testbench net is declared at: the width ``counterexample``
    records for it, else -- for a port no replayed cycle has an entry for
    -- the width ``port_widths`` declares it at, else one bit (issue
    #10930).

    A net used to be one bit wide whatever its port, so the replay drove
    bit 0 of a multi-bit input and displayed bit 0 of a multi-bit output: a
    solver counterexample that diverged above bit 0 never reproduced and was
    downgraded to ``"inconclusive"``.
    """
    widths = {name: 1 for name in ports} | dict(port_widths or {})
    for cycle in counterexample["cycles"]:
        for entries in (cycle["inputs"], cycle["gold_outputs"], cycle["gate_outputs"]):
            for name, entry in entries.items():
                widths[name] = entry["width"]
    return widths


def _declared_port_widths(netlist_path: str) -> dict[str, int]:
    """``{port_name: width}`` as the flattened netlist declares ``gold``'s
    ports, for the testbench nets no replayed cycle has an entry for.

    ``{}`` when the netlist cannot be read: the replay compiles that same
    netlist next and reports the failure itself, and without the widths
    only a net without an entry is affected, which then stays one bit wide
    as every net used to.
    """
    try:
        decls = _parse_module_port_decls(netlist_path, "gold")
    except EquivError:
        return {}
    return {name: width for name, (_direction, width) in decls.items()}


def _tb_net_decl(keyword: str, width: int, *nets: str, init: str | None = None) -> str:
    """One declaration line of the confirmation testbench,
    ``keyword [msb:0] net, net;``, with the range only on a multi-bit net and
    ``= init`` only when an initial value is given."""
    range_text = "" if width == 1 else f"[{width - 1}:0] "
    init_text = "" if init is None else f" = {init}"
    return f"  {keyword} {range_text}{', '.join(nets)}{init_text};"


def _tb_clock_init(cycles: list[dict[str, Any]], name: str) -> str | None:
    """The initial value of clock ``name``'s ``reg``: the level its first
    replayed step records, so that the first step is no clock edge (see
    :func:`_build_sequential_testbench`). ``None`` when no step records
    the clock."""
    for cycle in cycles:
        entry = cycle["inputs"].get(name)
        if entry is not None:
            return f"{entry['width']}'b{entry['bin']}"
    return None


def _tb_drive_lines(names: list[str], cycle: dict[str, Any]) -> list[str]:
    """The blocking assignments that drive the inputs ``names`` to the
    values ``cycle`` records, each at its recorded width; an input the
    cycle has no entry for is left holding its value."""
    lines: list[str] = []
    for name in names:
        entry = cycle["inputs"].get(name)
        if entry is None:
            continue
        width = entry["width"]
        literal = f"1'b{entry['bin']}" if width == 1 else f"{width}'b{entry['bin']}"
        lines.append(f"    {_verilog_ident(name)} = {literal};")
    return lines


def _build_sequential_testbench(
    counterexample: dict[str, Any],
    ports: dict[str, str],
    port_widths: dict[str, int] | None = None,
    clock_inputs: Collection[str] = frozenset(),
) -> str:
    """Generate a multi-cycle Verilog testbench that replays
    ``counterexample``'s entire captured cycle-by-cycle input sequence (not
    a single vector) through ``gold``/``gate`` (as written by
    ``write_verilog`` to the stage-1 ``netlist_path``) and ``$display``s
    both modules' output values after each cycle -- the sequential
    generalisation of :func:`build_testbench`.

    **Drive order (issue #10948).** The solver's ``clk2fflogic`` model
    holds, at step ``t``, the state an edge between step ``t - 1`` and
    step ``t`` produced, loading the register input as it was at step
    ``t - 1``: the data of the *preceding* step. Each replayed step thus
    drives its inputs in two phases, ``#1`` apart: the clock inputs
    (``clock_inputs``, see :func:`_clock_inputs``) take the step's level, so
    that an edge fires while every other input still holds the preceding
    step's value; then the remaining inputs -- data, and an asynchronous
    set, reset or load, which acts at once and so belongs after the edge --
    take the step's value, and the outputs are displayed.

    A clock ``reg`` is declared at the level its first step records (see
    :func:`_tb_clock_init``), so that step is no edge: the solver's model
    makes a first-step edge load nothing, as every register starts at zero,
    where a replayed one would load whatever the inputs start at. Driving
    a step's clock and data in one time step, as before #10948, let the
    edge sample either step's data, by the simulator's ordering of the
    register's ``always`` block against the logic feeding it: a genuine
    counterexample then did not reproduce, or the two replay backends
    disagreed. With no clock inputs -- no ``always`` block is sensitive to
    an edge of an input port, as for a gated clock -- a step is driven
    together, as before.

    Undriven registers start at ``x``, not at ``-set-init-zero``'s zero,
    which is why :func:`_confirm_sequential_counterexample` counts a
    divergence wherever in the trace it reproduces.

    Every net is declared at its port's full width (issue #10930): the width
    ``counterexample`` records for the port, else the width ``port_widths``
    declares it at in the flattened netlist, else one bit. See
    :func:`_testbench_net_widths` for why anything narrower hides a
    counterexample.

    Port names that are not simple Verilog identifiers (a flattened
    hierarchical ``q.x``, a bit-blasted ``q[0]``) are emitted through
    :func:`_verilog_ident` so the generated testbench still compiles; the
    ``$display`` *text* keeps the plain, unescaped spelling, since that is
    what :data:`_SEQ_SIM_DISPLAY_RE` parses back out (issue #1999).
    """
    input_names = sorted(
        name for name, direction in ports.items() if direction == "input"
    )
    output_names = sorted(
        name for name, direction in ports.items() if direction != "input"
    )
    clock_names = [name for name in input_names if name in clock_inputs]
    data_names = [name for name in input_names if name not in clock_inputs]

    def _tb_net(prefix: str, name: str) -> str:
        """The testbench-local net carrying ``prefix``'s copy of ``name``."""
        return _verilog_ident(f"{prefix}_{name}")

    widths = _testbench_net_widths(counterexample, ports, port_widths)

    lines = ["module equiv_tb;"]
    cycles = counterexample["cycles"]
    for name in input_names:
        init = _tb_clock_init(cycles, name) if name in clock_inputs else None
        lines.append(_tb_net_decl("reg", widths[name], _verilog_ident(name), init=init))
    for name in output_names:
        lines.append(
            _tb_net_decl(
                "wire", widths[name], _tb_net("gold", name), _tb_net("gate", name)
            )
        )

    def _conns(prefix: str) -> list[str]:
        conns = [
            f".{_verilog_ident(name)}({_verilog_ident(name)})" for name in input_names
        ]
        conns += [
            f".{_verilog_ident(name)}({_tb_net(prefix, name)})" for name in output_names
        ]
        return conns

    lines += instance_lines("gold u_gold", _conns("gold"))
    lines += instance_lines("gate u_gate", _conns("gate"))
    lines.append("  initial begin")
    for cycle in cycles:
        if clock_names:
            lines += _tb_drive_lines(clock_names, cycle)
            lines.append("    #1;")
        lines += _tb_drive_lines(data_names, cycle)
        lines.append("    #1;")
        time_value = cycle["time"]
        for name in output_names:
            lines.append(
                f'    $display("EQUIV_SIM_CYCLE {time_value} gold {name} %b", '
                f"{_tb_net('gold', name)});"
            )
            lines.append(
                f'    $display("EQUIV_SIM_CYCLE {time_value} gate {name} %b", '
                f"{_tb_net('gate', name)});"
            )
    lines.append("    $finish;")
    lines.append("  end")
    lines.append("endmodule")
    return "\n".join(lines) + "\n"


def _confirm_sequential_counterexample(
    *,
    counterexample: dict[str, Any],
    ports: dict[str, str],
    netlist_path: str,
    output_dir: str,
    diagnostics: list[dict[str, str]],
    sim_backend: str = DEFAULT_SIM_BACKEND,
    request_doc: dict[str, Any],
    request_dir: str,
) -> None:
    """Multi-cycle counterpart of :func:`confirm_counterexample`:
    independently re-runs ``counterexample``'s entire captured trace through
    the flattened ``gold``/``gate`` netlists via the selected replay backend
    (``iverilog``/``vvp`` by default -- see this module's docstring,
    "Replay backend").

    Mutates ``counterexample`` in place (``confirmed_by_simulation``,
    ``simulation``); appends to ``diagnostics`` on any degradation, exactly
    as :func:`confirm_counterexample` does. ``request_doc``/``request_dir``
    (issue #2423) are threaded down to :func:`run_replay_backend` the same
    way.

    **Drive order (issue #10948).** The testbench
    (:func:`_build_sequential_testbench`) replays each step in two phases:
    the clock inputs first, so that an edge fires while the other inputs
    still hold the preceding step's values -- the data the solver's own
    ``clk2fflogic`` model loads at that edge -- and then the remaining
    inputs, before the outputs are displayed.

    **Confirmed if the reported divergence reproduces anywhere in the
    trace, not necessarily at the identical cycle index.** A real Verilog
    simulation's registers start at ``x`` (undefined) per standard Verilog
    semantics, while the solver's own ``-set-init-zero`` search assumed an
    all-zero start -- so the first one or two cycles can legitimately
    disagree on timing/settling details even for a fully accurate replay.
    Requiring only that the *same output signal* diverges *at some* replayed
    cycle -- not literally the solver's own cycle index -- is the same
    "confirm the reported divergence is real, not the solver's exact
    bookkeeping" bar :func:`confirm_counterexample` already applies to the
    combinational engine's single-vector case, generalised for the
    additional timing degree of freedom a multi-cycle trace introduces.
    """
    if not ports:
        diagnostics.append(
            {
                "severity": "warning",
                "code": "simulation_unavailable",
                "message": "could not determine gold/gate module port list "
                "for the confirmation testbench",
            }
        )
        return

    def _summary(stdout):
        cycles, diverging_union = _parse_sequential_replay_outputs(stdout)
        fields = {"cycles": cycles}
        fields["diverging_outputs"] = sorted(diverging_union)
        by_time = {
            entry["time"]: {
                "gold": entry["gold_outputs"],
                "gate": entry["gate_outputs"],
            }
            for entry in cycles
        }
        return fields, by_time

    port_widths = _declared_port_widths(netlist_path)
    clock_inputs = _clock_inputs(netlist_path)
    run_counterexample_confirmation(
        counterexample=counterexample,
        netlist_path=netlist_path,
        output_dir=output_dir,
        diagnostics=diagnostics,
        tb_source=_build_sequential_testbench(
            counterexample, ports, port_widths, clock_inputs
        ),
        sequential=True,
        parse_outputs=_summary,
        sim_backend=sim_backend,
        request_doc=request_doc,
        request_dir=request_dir,
    )


def _parse_sequential_replay_outputs(
    stdout: str,
) -> tuple[list[dict[str, Any]], set[str]]:
    """Split a multi-cycle replay run's ``stdout`` into its per-cycle
    ``{time, gold_outputs, gate_outputs, diverging_outputs}`` entries plus
    the union of every cycle's own diverging output names."""
    sim_cycles: dict[int, dict[str, dict[str, str]]] = {}
    for line in stdout.splitlines():
        match = _SEQ_SIM_DISPLAY_RE.match(line.strip())
        if not match:
            continue
        time_str, side, name, bits = match.groups()
        entry = sim_cycles.setdefault(int(time_str), {"gold": {}, "gate": {}})
        entry[side][name] = bits

    sim_cycle_entries: list[dict[str, Any]] = []
    sim_diverging_union: set[str] = set()
    for time_value in sorted(sim_cycles):
        gold_outputs = sim_cycles[time_value]["gold"]
        gate_outputs = sim_cycles[time_value]["gate"]
        diverging = diverging_names(gold_outputs, gate_outputs)
        sim_diverging_union.update(diverging)
        sim_cycle_entries.append(
            {
                "time": time_value,
                "gold_outputs": gold_outputs,
                "gate_outputs": gate_outputs,
                "diverging_outputs": diverging,
            }
        )
    return sim_cycle_entries, sim_diverging_union
