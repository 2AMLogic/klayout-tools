"""The clock handling of a map-based ``"yosys-sequential"`` stage 1 (issue
#12502), without Yosys: the script lines, and which nets of a gate count as
its clock logic. ``tests/test_equiv_fsm_clock_yosys.py`` proves real pairs.

The gate below is the issue's: ``q`` is clocked by ``gclk = clk & lat``, the
latch holds ``en`` while ``clk`` is high, and ``en`` is logic on the state
register and on ``tog``, another register.
"""

from __future__ import annotations

import json
from pathlib import Path

from klayout_tools import equiv_sequential
from klayout_tools.equiv_fsm_clock import (
    GATE_DESIGN,
    clock_port_diagnostics,
    clocked_model_lines,
    gate_export_lines,
    paired_clock_nets,
)
from klayout_tools.equiv_stage import stage1_refinement_diagnostics

_CLK, _RST, _D, _Q, _TOG, _EN, _LAT, _GCLK, _AND, _NTOG, _NCLK = range(2, 13)
_STATE = [20, 21, 22, 23]


def _cell(kind: str, inputs: dict, outputs: dict) -> dict:
    ways = {**dict.fromkeys(inputs, "input"), **dict.fromkeys(outputs, "output")}
    return {"type": kind, "port_directions": ways, "connections": inputs | outputs}


def _flop(clock: int, data: list[int], out: list[int]) -> dict:
    return _cell("$adff", {"CLK": [clock], "ARST": [_RST], "D": data}, {"Q": out})


_CELLS = {
    "state_ff": _flop(_CLK, [_STATE[3], *_STATE[:3]], _STATE),
    "tog_ff": _flop(_CLK, [_NTOG], [_TOG]),
    "tog_next": _cell("$not", {"A": [_TOG]}, {"Y": [_NTOG]}),
    "and": _cell("$and", {"A": [_STATE[1]], "B": [_TOG]}, {"Y": [_AND]}),
    "or": _cell("$or", {"A": [_AND], "B": [_STATE[3]]}, {"Y": [_EN]}),
    "low": _cell("$not", {"A": [_CLK]}, {"Y": [_NCLK]}),
    "latch": _cell("$dlatch", {"EN": [_NCLK], "D": [_EN]}, {"Q": [_LAT]}),
    "gate": _cell("$and", {"A": [_CLK], "B": [_LAT]}, {"Y": [_GCLK]}),
    "q_ff": _flop(_GCLK, [_D], [_Q]),
}
_NETS = {
    "clk": [_CLK],
    "rst": [_RST],
    "d": [_D],
    "q": [_Q],
    "state": _STATE,
    "tog": [_TOG],
    "en": [_EN],
    "lat": [_LAT],
    "gclk": [_GCLK],
    "nclk": [_NCLK],
    "wide": [_D, _EN, "0", "x"],
    "mixed": [_LAT, _EN],
}
_HIDDEN = {"$and$gate.v:7$3_Y": [_AND], "$0\\tog[0:0]": [_NTOG]}
_PAIRED = ("clk", "rst", "d", "q", "state", "tog", "en", "wide", "$and$gate.v:7$3_Y")


def _export(tmp_path: Path, cells: dict = _CELLS, ports: tuple[str, ...] = ()) -> str:
    """Write the gate's export and return the stage's netlist path."""

    nets = {name: {"hide_name": 0, "bits": bits} for name, bits in _NETS.items()}
    nets |= {name: {"hide_name": 1, "bits": bits} for name, bits in _HIDDEN.items()}
    directions = {"clk": "input", "rst": "input", "d": "input", "q": "output"}
    directions |= dict.fromkeys(ports, "output")
    module = {
        "ports": {
            name: {"direction": way, "bits": _NETS[name]}
            for name, way in directions.items()
        },
        "cells": cells,
        "netnames": nets,
    }
    (tmp_path / GATE_DESIGN).write_text(
        json.dumps({"modules": {"gate": module}}), encoding="utf-8"
    )
    return str(tmp_path / "equiv_seq_netlist.v")


def _log(names: tuple[str, ...] = _PAIRED) -> str:
    return "3. Executing EQUIV_MAKE pass.\n" + "".join(
        f"Presumably equivalent wires: {name}_gold (\\{name}_gold), "
        f"{name}_gate (\\{name}_gate) -> {name}\n"
        for name in names
    )


# --------------------------------------------------------------------------- #
# The script
# --------------------------------------------------------------------------- #


def test_only_a_map_changes_the_clocked_model(tmp_path):
    assert clocked_model_lines(None) == ["clk2fflogic"]
    assert gate_export_lines(str(tmp_path / "netlist.v"), None) == []


def test_edge_detectors_become_eq_and_a_designs_own_eqx_keeps_its_type():
    tag, convert, retype = clocked_model_lines("map.enc")

    assert tag == "setattr -set klt_source_eqx 1 t:$eqx"
    assert convert == "clk2fflogic"
    assert retype == "chtype -map $eqx $eq t:$eqx a:klt_source_eqx %d"


def test_the_gate_is_exported_beside_the_netlist(tmp_path):
    spaced = tmp_path / "run dir"
    assert gate_export_lines(str(spaced / "netlist.v"), "map.enc") == [
        "select gate",
        f'write_json -selected "{spaced / GATE_DESIGN}"',
        "select -clear",
    ]


def _stage1_lines(tmp_path: Path, encfile: str | None) -> list[str]:
    script = tmp_path / "stage1.ys"
    equiv_sequential._write_sequential_stage1_script(
        script_path=str(script),
        gold={"sources": [str(tmp_path / "gold.v")], "top": "top"},
        gate={"sources": [str(tmp_path / "gate.v")], "top": "top"},
        port_map={},
        netlist_path=str(tmp_path / "netlist.v"),
        induction_depth=4,
        encfile=encfile,
    )
    return script.read_text(encoding="utf-8").splitlines()


def test_stage1_exports_the_gate_before_pairing_and_retypes_before_proving(tmp_path):
    lines = _stage1_lines(tmp_path, "map.enc")
    order = [
        lines.index(f"write_json -selected {tmp_path / GATE_DESIGN}"),
        lines.index("equiv_make -encfile map.enc gold gate equiv"),
        lines.index("clk2fflogic"),
        lines.index("chtype -map $eqx $eq t:$eqx a:klt_source_eqx %d"),
        lines.index("equiv_simple -undef"),
    ]
    assert order == sorted(order)


def test_stage1_without_a_map_runs_plain_clk2fflogic(tmp_path):
    lines = _stage1_lines(tmp_path, None)

    assert lines[-4:] == [
        "clk2fflogic",
        "equiv_simple",
        "equiv_induct -seq 4",
        "equiv_status",
    ]
    assert not any(
        line.startswith(("write_json", "chtype")) or "klt_source_eqx" in line
        for line in lines
    )


# --------------------------------------------------------------------------- #
# The clock logic
# --------------------------------------------------------------------------- #


def test_clock_logic_crosses_latches_but_keeps_their_outputs_paired(tmp_path):
    netlist = _export(tmp_path)

    # Reach both D (en) and EN (nclk) through lat. Keep the state in lat,
    # state and tog, and skip the hidden `$and` between the registers and en.
    assert paired_clock_nets(netlist, _log()) == {"en", "wide"}
    assert paired_clock_nets(netlist, _log((*_PAIRED, "gclk", "lat", "nclk"))) == {
        "en",
        "wide",
        "gclk",
        "nclk",
    }
    assert paired_clock_nets(netlist, "") == set()


def test_a_mixed_bus_keeps_the_last_pair_for_a_latch_bit(tmp_path):
    netlist = _export(tmp_path)

    assert paired_clock_nets(netlist, _log(("mixed",))) == set()
    assert paired_clock_nets(netlist, _log(("mixed", "lat"))) == {"mixed"}


def test_a_gate_level_flip_flop_and_a_memory_port_start_a_cone(tmp_path):
    fine = _cell("$_DFF_P_", {"C": [_GCLK], "D": [_D]}, {"Q": [_Q]})
    memory = _cell("$mem_v2", {"WR_CLK": [_GCLK], "RD_CLK": ["x"]}, {"RD_DATA": [_Q]})

    for clocked in (fine, memory):
        netlist = _export(tmp_path, _CELLS | {"q_ff": clocked})
        assert paired_clock_nets(netlist, _log()) == {"en", "wide"}


def test_a_data_input_named_c_and_a_memory_output_start_no_cone(tmp_path):
    mux = _cell("$_AOI3_", {"A": [_D], "B": [_LAT], "C": [_GCLK]}, {"Y": [_Q]})
    assert paired_clock_nets(_export(tmp_path, _CELLS | {"q_ff": mux}), _log()) == set()

    # The clock is read from a memory: what the memory reads is not its logic.
    read = _cell("$mem_v2", {"WR_CLK": [_CLK], "RD_ADDR": [_EN]}, {"RD_DATA": [_LAT]})
    netlist = _export(tmp_path, _CELLS | {"latch": read})
    assert paired_clock_nets(netlist, _log((*_PAIRED, "lat", "gclk"))) == {"gclk"}


def test_a_cell_of_unknown_direction_ends_the_path(tmp_path):
    box = {"type": "macro", "connections": {"I": [_EN], "O": [_LAT]}}
    netlist = _export(tmp_path, _CELLS | {"latch": box})

    assert paired_clock_nets(netlist, _log((*_PAIRED, "gclk"))) == {"gclk"}


def test_no_readable_export_unpairs_nothing(tmp_path):
    netlist = str(tmp_path / "equiv_seq_netlist.v")
    assert paired_clock_nets(netlist, _log()) == set()

    for text in ("{", "[]", '{"modules": {"gate": []}}', '{"modules": {}}'):
        (tmp_path / GATE_DESIGN).write_text(text, encoding="utf-8")
        assert paired_clock_nets(netlist, _log()) == set()
        assert clock_port_diagnostics(netlist, "map.enc") == []


# --------------------------------------------------------------------------- #
# What stage 1 does with it
# --------------------------------------------------------------------------- #


def _gold_netlist(tmp_path: Path, ports: str = "clk") -> None:
    text = f"module gold({ports});\n  input clk;\nendmodule\n"
    (tmp_path / "equiv_seq_netlist.v").write_text(text, encoding="utf-8")


def test_a_failed_mapped_pass_unpairs_the_clock_logic_with_the_unproven(tmp_path):
    netlist = _export(tmp_path)
    _gold_netlist(tmp_path)
    stdout = _log() + "  Unproven $equiv $y: \\acc_gold \\acc_gate\n"
    candidates = equiv_sequential._new_blacklist_candidates

    assert candidates(stdout, netlist, set()) == {"acc"}
    assert candidates(stdout, netlist, set(), frozenset(), "map.enc") == {
        "acc",
        "en",
        "wide",
    }
    # Already unpaired: the loop has reached its fixpoint.
    assert candidates(stdout, netlist, {"acc", "en", "wide"}, encfile="m") is None


def test_a_port_or_a_mapped_register_in_the_clock_logic_stays_paired(tmp_path):
    netlist = _export(tmp_path, ports=("en",))
    (tmp_path / "equiv_seq_netlist.v").write_text(
        "module gold(clk, en);\n  input clk;\n  output en;\nendmodule\n",
        encoding="utf-8",
    )
    candidates = equiv_sequential._new_blacklist_candidates

    assert candidates(_log(), netlist, set(), frozenset(), "map.enc") == {"wide"}
    assert candidates(_log(), netlist, set(), frozenset({"wide"}), "map.enc") is None


def test_an_output_port_in_the_clock_logic_is_named(tmp_path):
    netlist = _export(tmp_path, ports=("en", "gclk", "lat"))

    [limit] = clock_port_diagnostics(netlist, "map.enc")
    assert limit["severity"] == "warning"
    assert limit["code"] == "fsm_clock_reads_output_port"
    assert limit["message"].startswith("output port(s) en, gclk, lat reach the clock")
    assert clock_port_diagnostics(netlist, None) == []
    # `q` is a port that a flip-flop drives, and inputs are driven by nothing.
    assert clock_port_diagnostics(_export(tmp_path), "map.enc") == []


def test_a_mapped_refinement_says_it_also_drops_clock_logic():
    [plain] = stage1_refinement_diagnostics(1, {"en"})
    [mapped] = stage1_refinement_diagnostics(1, {"en"}, "map.enc")

    assert "gate clock" not in plain["message"]
    assert (
        "could not be proven equivalent, or that reach a gate clock under the "
        "FSM map, and so were dropped as cut points" in mapped["message"]
    )
    assert {plain["code"], mapped["code"]} == {"equiv_cutpoint_refinement"}
