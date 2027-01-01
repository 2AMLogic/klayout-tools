"""The clock handling of a map-based ``"yosys-sequential"`` stage 1 (issue
#12502), without Yosys: the script lines, and which nets a retry unpairs so
that no ``x`` of the gold reaches a gate clock.
``tests/test_equiv_fsm_clock_yosys.py`` proves real pairs.

The gate below is the issue's: ``q`` is clocked by ``gclk = clk & lat``, the
latch holds ``en`` while ``clk`` is high, and ``en`` is logic on the state
register and on ``tog``, another register. The gold computes ``en`` from the
same registers, but leaves it ``x`` in state 3.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import equiv_sequential
from klayout_tools.equiv_fsm_clock import (
    PAIR_DESIGN,
    clock_port_diagnostics,
    clocked_model_lines,
    pair_export_lines,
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
#: The gold numbers its bits its own way, as every exported module does.
_GOLD_X_EN = _cell("$mux", {"A": [101], "B": ["x"], "S": [102]}, {"Y": [103]})
_GOLD = {
    "cells": {
        "tog_ff": _flop(104, [105], [106]),
        "tog_next": _cell("$not", {"A": [106]}, {"Y": [105]}),
        "now": _cell("$and", {"A": [107], "B": [106]}, {"Y": [101]}),
        "last": _cell("$and", {"A": [107], "B": [108]}, {"Y": [102]}),
        "en": _GOLD_X_EN,
        "low": _cell("$not", {"A": [104]}, {"Y": [109]}),
        "latch": _cell("$dlatch", {"EN": [109], "D": [103]}, {"Q": [110]}),
        "gate": _cell("$and", {"A": [104], "B": [110]}, {"Y": [111]}),
        "q_ff": _flop(111, [112], [113]),
        "state_ff": _flop(104, [105, 101], [107, 108]),
    },
    "ports": {
        "clk": {"direction": "input", "bits": [104]},
        "rst": {"direction": "input", "bits": [_RST]},
        "d": {"direction": "input", "bits": [112]},
        "q": {"direction": "output", "bits": [113]},
    },
    "nets": {
        "clk": [104],
        "rst": [_RST],
        "d": [112],
        "q": [113],
        "state": [107, 108],
        "tog": [106],
        "en": [103],
        "lat": [110],
        "gclk": [111],
        "nclk": [109],
        "wide": [112, 103, "0", "1"],
        "mixed": [110, 103],
    },
}
_HIDDEN = {"$and$gate.v:7$3_Y": [_AND], "$0\\tog[0:0]": [_NTOG]}
_PAIRED = ("clk", "rst", "d", "q", "state", "tog", "en", "wide", "$and$gate.v:7$3_Y")


def _named(nets: dict) -> dict:
    return {name: {"hide_name": 0, "bits": bits} for name, bits in nets.items()}


def _export(
    tmp_path: Path,
    cells: dict = _CELLS,
    ports: tuple[str, ...] = (),
    *,
    nets: dict | None = None,
    gold_cells: dict | None = None,
    gold_nets: dict | None = None,
) -> str:
    """Write both modules' export and return the stage's netlist path. The
    keywords add to or replace the modules' own cells and nets."""

    gold = {
        "ports": _GOLD["ports"],
        "cells": _GOLD["cells"] | (gold_cells or {}),
        "netnames": _named(_GOLD["nets"] | (gold_nets or {})),
    }
    nets = _named(_NETS | (nets or {}))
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
    (tmp_path / PAIR_DESIGN).write_text(
        json.dumps({"modules": {"gold": gold, "gate": module}}), encoding="utf-8"
    )
    return str(tmp_path / "equiv_seq_netlist.v")


def _log(names: tuple[str, ...] = _PAIRED) -> str:
    return "3. Executing EQUIV_MAKE pass.\n" + "".join(
        f"Presumably equivalent wires: {name}_gold (\\{name}_gold), "
        f"{name}_gate (\\{name}_gate) -> {name}\n"
        for name in names
    )


def _to_unpair(netlist: str, stdout: str, failed: tuple[str, ...] = ("q",)) -> set:
    """What a retry unpairs after the comparisons in ``failed`` failed."""

    return paired_clock_nets(netlist, stdout, set(failed))


# --------------------------------------------------------------------------- #
# The script
# --------------------------------------------------------------------------- #


def test_only_a_map_changes_the_clocked_model(tmp_path):
    assert clocked_model_lines(None) == ["clk2fflogic"]
    assert pair_export_lines(str(tmp_path / "netlist.v"), None) == []


def test_edge_detectors_become_eq_and_a_designs_own_eqx_keeps_its_type():
    tag, convert, retype = clocked_model_lines("map.enc")

    assert tag == "setattr -set klt_source_eqx 1 t:$eqx"
    assert convert == "clk2fflogic"
    assert retype == "chtype -map $eqx $eq t:$eqx a:klt_source_eqx %d"


def test_both_modules_are_exported_beside_the_netlist(tmp_path):
    spaced = tmp_path / "run dir"
    assert pair_export_lines(str(spaced / "netlist.v"), "map.enc") == [
        "select gold gate",
        f'write_json -selected "{spaced / PAIR_DESIGN}"',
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


def test_stage1_exports_the_pair_before_pairing_and_retypes_before_proving(tmp_path):
    lines = _stage1_lines(tmp_path, "map.enc")
    order = [
        lines.index(f"write_json -selected {tmp_path / PAIR_DESIGN}"),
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

    # Reach D (en) through lat. Keep the state in lat, state and tog, and
    # skip the hidden `$and` between the registers and en. The gold never
    # leaves nclk undefined, so the gate may go on reading it.
    assert _to_unpair(netlist, _log()) == {"en", "wide"}
    assert _to_unpair(netlist, _log((*_PAIRED, "gclk", "lat", "nclk"))) == {
        "en",
        "wide",
        "gclk",
    }
    assert _to_unpair(netlist, "") == set()


def test_a_mixed_bus_keeps_the_last_pair_for_a_latch_bit(tmp_path):
    netlist = _export(tmp_path)

    assert _to_unpair(netlist, _log(("mixed",))) == set()
    assert _to_unpair(netlist, _log(("mixed", "lat"))) == {"mixed"}


def test_a_net_the_gold_always_defines_stays_paired(tmp_path):
    defined = _cell("$mux", {"A": [101], "B": ["0"], "S": [102]}, {"Y": [103]})
    netlist = _export(tmp_path, gold_cells={"en": defined})

    assert _to_unpair(netlist, _log((*_PAIRED, "gclk", "lat"))) == set()


def test_only_a_failure_behind_the_clock_unpairs_its_logic(tmp_path):
    """`n` reads `r`, which the plain clock loads, and `o` reads `q`."""

    cells = {
        "r_ff": _flop(_CLK, [_D], [40]),
        "n": _cell("$and", {"A": [40], "B": [_D]}, {"Y": [41]}),
        "o": _cell("$not", {"A": [_Q]}, {"Y": [42]}),
        "late_ff": _flop(_CLK, [42], [43]),
    }
    nets = {"r": [40], "n": [41], "o": [42], "late": [43]}
    netlist = _export(tmp_path, _CELLS | cells, nets=nets)
    log = _log()

    assert _to_unpair(netlist, log, ("n",)) == set()
    assert _to_unpair(netlist, log, ("n", "q")) == {"en", "wide"}
    # A reader of a paired `q` reads the gold's, whatever clocks the gate's.
    for reader in ("o", "late"):
        assert _to_unpair(netlist, log, (reader,)) == set()
        unpaired_q = _log(tuple(name for name in _PAIRED if name != "q"))
        assert _to_unpair(netlist, unpaired_q, (reader,)) == {"en", "wide"}
    # The cause of a failure that cannot be located may be any clock.
    for unknown in ((), ("gone",), ("n", "gone")):
        assert _to_unpair(netlist, log, unknown) == {"en", "wide"}


def test_the_lookup_keeps_the_escapes_that_yosys_prints(tmp_path):
    for name in ("\\0en", "\\$en", "\\\\en"):
        netlist = _export(tmp_path, nets={name: [_EN]}, gold_nets={name: [103]})
        assert _to_unpair(netlist, _log((name,))) == {name}


def test_an_undriven_bit_and_a_cell_that_makes_x_leave_a_net_undefined(tmp_path):
    def unpaired(mux_b: object, **cells: dict) -> set[str]:
        mux = _cell("$mux", {"A": [101], "B": [mux_b], "S": [102]}, {"Y": [103]})
        netlist = _export(
            tmp_path, gold_cells={"en": mux, **cells}, gold_nets={"b": [120]}
        )
        return _to_unpair(netlist, _log())

    inputs = {"A": [107, 108], "B": [106]}
    box = {"type": "macro", "connections": {"O": [120]}}
    assert unpaired("0") == set()
    assert unpaired(120) == {"en", "wide"}
    for kind in ("$div", "$modfloor"):
        assert unpaired(120, b=_cell(kind, inputs, {"Y": [120]})) == {"en", "wide"}
        constant = inputs | {"B": ["0", "1"]}
        assert unpaired(120, b=_cell(kind, constant, {"Y": [120]})) == set()
    # Anything else that may drive the bit defines it.
    for driver in (_cell("$shr", inputs, {"Y": [120]}), _flop(104, ["x"], [120]), box):
        assert unpaired(120, b=driver) == set()


@pytest.mark.parametrize(
    ("index", "width", "signed", "defined"),
    [
        ([106], 1, False, True),  # 0 or 1, into two bits
        ([106, "0", "0"], 1, True, True),
        (["1", "0"], 1, False, True),
        ([106, 107], 1, False, False),  # up to 3
        ([106], 2, False, False),  # the upper bit of a slice at 1
        ([106], 1, True, False),  # 0 or -1
    ],
)
def test_a_select_makes_an_x_only_if_it_can_be_out_of_range(
    tmp_path, index, width, signed, defined
):
    select = _cell("$shiftx", {"A": [107, 108], "B": index}, {"Y": [103, 120][:width]})
    select["parameters"] = {"B_SIGNED": f"{int(signed):032b}"}
    netlist = _export(tmp_path, gold_cells={"en": select})

    assert _to_unpair(netlist, _log()) == (set() if defined else {"en", "wide"})


def test_a_name_that_stores_a_value_on_either_side_stays_paired(tmp_path):
    """The gate keeps the complement of what the gold stores under `mode`,
    so only the pairing relates the two, whatever the gold stores there."""

    inverter = _cell("$not", {"A": [31]}, {"Y": [30]})
    stored = {
        "mode_ff": _flop(_CLK, [_D], [31]),
        "mode": inverter,
        "use": _cell("$and", {"A": [_EN], "B": [30]}, {"Y": [32]}),
        "latch": _cell("$dlatch", {"EN": [_NCLK], "D": [32]}, {"Q": [_LAT]}),
    }
    nets = {"mode": [30], "copy": [30]}
    log = _log(("en", "mode"))
    for gold in (
        {"mode": _flop(104, ["x"], [130])},
        {"mode": _cell("$dlatch", {"EN": [109], "D": ["x"]}, {"Q": [130]})},
    ):
        netlist = _export(
            tmp_path,
            _CELLS | stored,
            nets=nets,
            gold_cells=gold,
            gold_nets={"mode": [130], "copy": [130]},
        )
        assert _to_unpair(netlist, log) == {"en"}

    # As plain logic in the gold that an `x` reaches, it is a candidate.
    logic = {"mode": _cell("$not", {"A": ["x"]}, {"Y": [130]})}
    netlist = _export(
        tmp_path,
        _CELLS | stored,
        nets=nets,
        gold_cells=logic,
        gold_nets={"mode": [130]},
    )
    assert _to_unpair(netlist, log) == {"en", "mode"}


def test_a_gate_level_flip_flop_and_a_memory_port_start_a_cone(tmp_path):
    fine = _cell("$_DFF_P_", {"C": [_GCLK], "D": [_D]}, {"Q": [_Q]})
    memory = _cell("$mem_v2", {"WR_CLK": [_GCLK], "RD_CLK": ["x"]}, {"RD_DATA": [_Q]})

    for clocked in (fine, memory):
        netlist = _export(tmp_path, _CELLS | {"q_ff": clocked})
        assert _to_unpair(netlist, _log()) == {"en", "wide"}


def test_a_data_input_named_c_and_a_memory_output_start_no_cone(tmp_path):
    mux = _cell("$_AOI3_", {"A": [_D], "B": [_LAT], "C": [_GCLK]}, {"Y": [_Q]})
    assert _to_unpair(_export(tmp_path, _CELLS | {"q_ff": mux}), _log()) == set()

    # The clock is read from a memory: what the memory reads is not its logic.
    read = _cell("$mem_v2", {"WR_CLK": [_CLK], "RD_ADDR": [_EN]}, {"RD_DATA": [_LAT]})
    netlist = _export(tmp_path, _CELLS | {"latch": read})
    assert _to_unpair(netlist, _log((*_PAIRED, "lat", "gclk"))) == {"gclk"}


def test_a_cell_of_unknown_direction_ends_the_path(tmp_path):
    box = {"type": "macro", "connections": {"I": [_EN], "O": [_LAT]}}
    netlist = _export(tmp_path, _CELLS | {"latch": box})

    assert _to_unpair(netlist, _log((*_PAIRED, "gclk"))) == {"gclk"}


def test_no_readable_export_unpairs_nothing(tmp_path):
    netlist = str(tmp_path / "equiv_seq_netlist.v")
    assert _to_unpair(netlist, _log()) == set()

    for text in (
        "{",
        "[]",
        '{"modules": {"gold": [], "gate": []}}',
        '{"modules": {"gold": {}, "gate": {}}}',
        '{"modules": {}}',
    ):
        (tmp_path / PAIR_DESIGN).write_text(text, encoding="utf-8")
        assert _to_unpair(netlist, _log()) == set()
        assert clock_port_diagnostics(netlist, "map.enc") == []


# --------------------------------------------------------------------------- #
# What stage 1 does with it
# --------------------------------------------------------------------------- #


def _gold_netlist(tmp_path: Path, ports: str = "clk") -> None:
    text = f"module gold({ports});\n  input clk;\nendmodule\n"
    (tmp_path / "equiv_seq_netlist.v").write_text(text, encoding="utf-8")


def test_a_failed_mapped_pass_unpairs_the_clock_logic_before_the_unproven(tmp_path):
    netlist = _export(tmp_path)
    _gold_netlist(tmp_path)
    stdout = _log() + "  Unproven $equiv $y: \\acc_gold \\acc_gate\n"
    candidates = equiv_sequential._new_blacklist_candidates

    assert candidates(stdout, netlist, set()) == {"acc"}
    # `acc` is not in the export, so its clock may be why it is unproven.
    assert candidates(stdout, netlist, set(), frozenset(), "map.enc") == {"en", "wide"}
    assert candidates(stdout, netlist, {"en", "wide"}, encfile="m") == {"acc"}
    # Already unpaired: the loop has reached its fixpoint.
    assert candidates(stdout, netlist, {"acc", "en", "wide"}, encfile="m") is None


def test_a_failure_the_clock_cannot_explain_is_unpaired_at_once(tmp_path):
    cells = _CELLS | {"n": _cell("$not", {"A": [_D]}, {"Y": [41]})}
    netlist = _export(tmp_path, cells, nets={"n": [41]})
    _gold_netlist(tmp_path)
    stdout = _log() + "  Unproven $equiv $y: \\n_gold \\n_gate\n"
    candidates = equiv_sequential._new_blacklist_candidates

    assert candidates(stdout, netlist, set(), encfile="map.enc") == {"n"}
    stdout += "  Unproven $equiv $z: \\q_gold \\q_gate\n"
    assert candidates(stdout, netlist, set(), encfile="map.enc") == {"en", "wide"}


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
        "could not be proven equivalent, or that can pass an undefined value "
        "to a gate clock, and so were dropped as cut points" in mapped["message"]
    )
    assert {plain["code"], mapped["code"]} == {"equiv_cutpoint_refinement"}
