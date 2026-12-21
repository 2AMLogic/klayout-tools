"""Leaf helpers for the ``"yosys-sequential"`` engine's stage-2 trace: the
flattened-netlist port parser, the multi-cycle ``sat -seq`` table parser, the
multi-cycle counterexample builder, and the multi-cycle simulation testbench
and replay helpers (#8734). Split out of ``equiv_sequential.py`` so that
module and ``equiv_counterexample.py`` no longer import each other; every
name is re-exported from :mod:`klayout_tools.equiv_sequential`.
"""

from __future__ import annotations

import re
from typing import Any

from .equiv_errors import EquivError
from .equiv_replay import (
    DEFAULT_SIM_BACKEND,
    diverging_names,
    run_counterexample_confirmation,
)
from .equiv_yosys import _decode_bin

#: Multi-cycle counterpart of `_SIGNAL_TABLE_HEADER_RE`/`_parse_signal_table`
#: -- `sat -seq N`'s own dump prepends a leading "Time" column and repeats
#: the "Signal Name / Dec / Hex / Bin" table once per timestep (see
#: `_parse_multicycle_signal_table`).
_SEQ_TIME_HEADER_RE = re.compile(r"Time Signal Name.*Bin\s*$")

_SEQ_SIM_DISPLAY_RE = re.compile(r"^EQUIV_SIM_CYCLE (\d+) (gold|gate) (\S+) ([01xz]+)$")

#: Parses one `write_verilog -noattr`-emitted port declaration line, e.g.
#: `  input clk;`, `  output [3:0] sum;` or -- for a Verilog *escaped*
#: identifier -- `  output \q.x ;` (issue #1999). An escaped identifier is
#: terminated by whitespace, not by the next non-identifier character, so
#: Yosys emits a space between the name and the `;`; the `\s*` before the
#: `;` is what lets such a port be recognised at all. Without it the port
#: is silently invisible to `_parse_module_ports`, and `_run_sequential`'s
#: cut-point refinement then mistakes a top-level port for an internal wire
#: and blacklists away the very obligation that defines equivalence.
_PORT_DECL_RE = re.compile(
    r"^\s*(input|output|inout)\s+(?:\[[^\]]+\]\s+)?(\S+?)\s*;\s*$"
)
_MODULE_START_RE = re.compile(r"^\s*module\s+(\S+)\s*\(")
_MODULE_END_RE = re.compile(r"^\s*endmodule\s*$")

#: The first and last line of a `function` or `task` written inside a module.
#: Its arguments are declared with the same `input`/`output` lines as the
#: module's ports, and `write_verilog` renders every `$pmux` cell as such a
#: function with arguments `a`, `b` and `s` (issue #10173). Both words are
#: Verilog keywords, so no other line of a module body starts with one.
_SUBROUTINE_START_RE = re.compile(r"^\s*(?:function|task)\b")
_SUBROUTINE_END_RE = re.compile(r"^\s*end(?:function|task)\b")

#: A Verilog-2005 *simple* identifier: no escape needed when emitting it
#: into generated source. Anything else (a flattened hierarchical name
#: `q.x`, a bit-blasted `q[0]`, a path-shaped `top/u1/z`) must be written as
#: a whitespace-terminated escaped identifier -- see `_verilog_ident`.
_SIMPLE_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*$")


def _parse_module_ports(netlist_path: str, module_name: str) -> dict[str, str]:
    """Parse ``module_name``'s ``input``/``output``/``inout`` port
    declarations out of the flattened Verilog ``write_verilog -noattr``
    already wrote to ``netlist_path`` (see
    :func:`_write_sequential_stage1_script`) -- ``{port_name: direction}``.

    Gold and gate share identical port names by construction (``equiv_make``
    can only match wires with identical names -- a request whose gold/gate
    ports differ needs ``port_map``, exactly as the combinational engine
    already requires), so parsing the ``gold`` module block alone gives the
    complete, correct port list for both sides. ``inout`` ports are recorded
    but treated the same as ``output`` everywhere else in this module (rare
    at the gate-level netlists this engine targets; not specially modelled).

    Only the module's own declarations count. The argument declarations of
    a ``function`` or ``task`` inside it are skipped (issue #10173): read as
    ports they are passed to stage 2's ``sat -show``, which fails on a name
    the miter does not have, and they hide a same-named internal wire from
    stage 1's cut-point refinement.

    Port names are returned with Yosys's leading ``\\`` escape stripped --
    the same spelling :func:`_parse_unproven_equiv_signals` produces, which
    is what makes ``_run_sequential``'s "is this unproven signal a top-level
    port?" test comparable at all (issue #1999), and the same spelling
    ``sat -show``'s own signal table is parsed back into by
    :func:`_parse_multicycle_signal_table`. Use :func:`_verilog_ident` when
    emitting one of these names back into generated Verilog.
    """
    try:
        with open(netlist_path, encoding="utf-8") as handle:
            text = handle.read()
    except OSError as exc:
        raise EquivError(
            f"could not read generated netlist '{netlist_path}': {exc}"
        ) from exc

    ports: dict[str, str] = {}
    in_module = False
    in_subroutine = False
    for line in text.splitlines():
        if not in_module:
            match = _MODULE_START_RE.match(line)
            if match and match.group(1) == module_name:
                in_module = True
            continue
        if _MODULE_END_RE.match(line):
            break
        if in_subroutine:
            in_subroutine = not _SUBROUTINE_END_RE.match(line)
            continue
        if _SUBROUTINE_START_RE.match(line):
            in_subroutine = True
            continue
        match = _PORT_DECL_RE.match(line)
        if match:
            direction, name = match.groups()
            ports.setdefault(name.lstrip("\\"), direction)
    return ports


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
        name = parts[1].lstrip("\\")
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


def _build_sequential_testbench(
    counterexample: dict[str, Any], ports: dict[str, str]
) -> str:
    """Generate a multi-cycle Verilog testbench that replays
    ``counterexample``'s entire captured cycle-by-cycle input sequence (not
    a single vector) through ``gold``/``gate`` (as written by
    ``write_verilog`` to the stage-1 ``netlist_path``) and ``$display``s
    both modules' output values after each cycle -- the sequential
    generalisation of :func:`build_testbench`.

    Every recorded input value is driven directly, cycle by cycle
    (including any clock signal -- the real, still-``posedge``-clocked
    gold/gate modules fire on the replayed transitions exactly as a real
    testbench's clock generator would, since the solver's own ``-seq``
    trace already encodes a self-consistent clock waveform); real Verilog
    simulation semantics (undriven registers start at ``x``, not sat's own
    ``-set-init-zero`` assumption) are why
    :func:`_confirm_sequential_counterexample` checks for the reported
    divergence reproducing *somewhere* in the trace rather than at the
    identical cycle index -- see that function's own docstring.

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

    def _tb_net(prefix: str, name: str) -> str:
        """The testbench-local net carrying ``prefix``'s copy of ``name``."""
        return _verilog_ident(f"{prefix}_{name}")

    lines = ["module equiv_tb;"]
    for name in input_names:
        lines.append(f"  reg {_verilog_ident(name)};")
    for name in output_names:
        lines.append(f"  wire {_tb_net('gold', name)}, {_tb_net('gate', name)};")

    def _conns(prefix: str) -> str:
        conns = [
            f".{_verilog_ident(name)}({_verilog_ident(name)})" for name in input_names
        ]
        conns += [
            f".{_verilog_ident(name)}({_tb_net(prefix, name)})" for name in output_names
        ]
        return ", ".join(conns)

    lines.append(f"  gold u_gold ({_conns('gold')});")
    lines.append(f"  gate u_gate ({_conns('gate')});")
    lines.append("  initial begin")
    for cycle in counterexample["cycles"]:
        for name in input_names:
            entry = cycle["inputs"].get(name)
            if entry is None:
                continue
            width = entry["width"]
            if width == 1:
                lines.append(f"    {_verilog_ident(name)} = 1'b{entry['bin']};")
            else:
                lines.append(f"    {_verilog_ident(name)} = {width}'b{entry['bin']};")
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

    run_counterexample_confirmation(
        counterexample=counterexample,
        netlist_path=netlist_path,
        output_dir=output_dir,
        diagnostics=diagnostics,
        tb_source=_build_sequential_testbench(counterexample, ports),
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
