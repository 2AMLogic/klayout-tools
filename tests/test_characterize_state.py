"""``ff``/``latch`` state groups of a sequential cell (issue #11269): the
derivation from the next-state expressions and the async pins' measured
forced levels, the Liberty text it renders to, and the ``dfflibmap`` mapping
the group exists for."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from helpers.tool_probes import SKIP_NO_NGSPICE as _SKIP_NO_NGSPICE
from klayout_tools import characterize, characterize_async, liberty_writer
from klayout_tools import characterize_state as cs
from klayout_tools.characterize_sequential import AsyncPin

_SKIP_NO_YOSYS = pytest.mark.skipif(
    shutil.which("yosys") is None, reason="yosys is not installed"
)


def _pin(name, function=None):
    """One resolved pin entry: an input, or an output with its function."""
    return {
        "name": name,
        "direction": "input" if function is None else "output",
        "function": function,
        "capacitance_pf": None,
    }


def _cell(
    outputs=(("Q", "D"), ("QN", "!D")),
    *,
    data=("D",),
    edge="rising",
    latch=False,
    asyncs=(),
):
    """A resolved sequential cell: a clock (``CLK``) or an enable (``E``),
    the ``data`` pins, the ``asyncs`` and one output per ``(name, function)``."""
    clock = "E" if latch else "CLK"
    pins = [_pin(clock)]
    pins += [_pin(name) for name in data]
    pins += [_pin(spec.pin) for spec in asyncs]
    pins += [_pin(name, function) for name, function in outputs]
    return {
        "name": "demo",
        "area": None,
        "footprint": None,
        "clock_pin": clock,
        "clock_edge": edge,
        "latch": latch,
        "input_pins": tuple(pin["name"] for pin in pins if pin["direction"] == "input"),
        "pins": tuple(pins),
        "async_pins": tuple(asyncs),
    }


def _measured(pin, **forced):
    """Propagation records for ``pin``; ``forced`` maps each output to the
    level the deck saw it driven to."""
    return [
        {
            "case": characterize_async.AsyncCase(
                output_pin=output,
                pin=pin,
                active_level=False,
                high_state=(),
                low_state=(),
            ),
            "out_rising": level == "high",
        }
        for output, level in forced.items()
    ]


# --------------------------------------------------------------------------- #
# Flops
# --------------------------------------------------------------------------- #


def test_a_flop_is_one_state_with_a_complementary_output():
    state = cs.resolve_state(_cell())
    assert state.group == liberty_writer.StateGroup(
        "ff", clocked_on="CLK", next_state="D"
    )
    assert state.functions == {"Q": "IQ", "QN": "IQN"}


def test_a_falling_edge_clock_is_negated():
    assert cs.resolve_state(_cell(edge="falling")).group.clocked_on == "!CLK"


@pytest.mark.parametrize("spelling", ["!D", "D'", "(!D)"])
def test_an_inverted_output_is_iqn_and_its_negation_moves_into_the_role(spelling):
    """The role carries the inversion, so `next_state` itself stays positive."""
    state = cs.resolve_state(_cell(outputs=(("QN", spelling),)))
    assert state.group.next_state == "D"
    assert state.functions == {"QN": "IQN"}


def test_an_inverted_first_output_still_leaves_next_state_positive():
    state = cs.resolve_state(_cell(outputs=(("QN", "!D"), ("Q", "D"))))
    assert state.group.next_state == "D"
    assert state.functions == {"QN": "IQN", "Q": "IQ"}


def test_outputs_are_compared_by_value_not_by_spelling():
    """`!(A*B)` and `!A + !B` are one value, `A*B` its complement. The first
    output is a top-level negation, so it takes the `IQN` role."""
    state = cs.resolve_state(
        _cell(
            outputs=(("Y", "!(A*B)"), ("Z", "!A + !B"), ("W", "A*B")),
            data=("A", "B"),
        )
    )
    assert state.group.next_state == "(A*B)"
    assert state.functions == {"Y": "IQN", "Z": "IQN", "W": "IQ"}


def test_a_next_state_may_name_several_pins():
    mux = "D0*S + D1*!S"
    state = cs.resolve_state(
        _cell(
            outputs=(("Q", mux), ("QN", f"!({mux})")),
            data=("D0", "D1", "S"),
        )
    )
    assert state.group.next_state == mux
    assert state.functions == {"Q": "IQ", "QN": "IQN"}


# --------------------------------------------------------------------------- #
# Latches
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("opening,enable", [("rising", "E"), ("falling", "!E")])
def test_a_latch_names_its_enable_and_what_it_tracks(opening, enable):
    """`clock_edge` is the enable's opening edge: rising for an active-high
    enable, falling for an active-low one."""
    state = cs.resolve_state(_cell(latch=True, edge=opening))
    assert state.group == liberty_writer.StateGroup("latch", enable=enable, data_in="D")
    assert state.functions == {"Q": "IQ", "QN": "IQN"}


def test_an_inverted_latch_output_is_iqn():
    state = cs.resolve_state(_cell(latch=True, outputs=(("QN", "!D"),)))
    assert state.group.data_in == "D" and state.functions == {"QN": "IQN"}


# --------------------------------------------------------------------------- #
# Asynchronous set and reset
# --------------------------------------------------------------------------- #

_R = AsyncPin("R", "clear", "low")
_S = AsyncPin("S", "preset", "low")


def _arcs(*records):
    return {"measured": [record for group in records for record in group]}


def test_async_pins_become_clear_and_preset_from_their_measured_forced_level():
    """An active-low clear drives Q low and the inverted QN high; an
    active-low preset the other way round. Both conditions are negated."""
    state = cs.resolve_state(
        _cell(asyncs=(_R, _S)),
        _arcs(_measured("R", Q="low", QN="high"), _measured("S", Q="high", QN="low")),
    )
    assert state.group == liberty_writer.StateGroup(
        "ff", clocked_on="CLK", next_state="D", clear="!R", preset="!S"
    )


def test_an_active_high_async_pin_is_not_negated():
    state = cs.resolve_state(
        _cell(asyncs=(AsyncPin("R", "clear", "high"),)),
        _arcs(_measured("R", Q="low", QN="high")),
    )
    assert state.group.clear == "R" and state.group.preset is None


def test_an_async_pin_is_read_through_the_iqn_role():
    """A clear pin drives an inverted output *high*; read through `IQN` that
    is still a clear."""
    state = cs.resolve_state(
        _cell(outputs=(("QN", "!D"),), asyncs=(_R,)),
        _arcs(_measured("R", QN="high")),
    )
    assert state.group.clear == "!R"


def test_two_clear_pins_are_or_ed_together():
    r2 = AsyncPin("R2", "clear", "low")
    state = cs.resolve_state(
        _cell(asyncs=(_R, r2)),
        _arcs(
            _measured("R", Q="low", QN="high"),
            _measured("R2", Q="low", QN="high"),
        ),
    )
    assert state.group.clear == "!R + !R2"


# --------------------------------------------------------------------------- #
# Omitted: one (IQ, IQN) pair cannot describe the cell
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "cell,async_arcs",
    [
        # outputs neither equivalent nor complementary
        pytest.param(
            _cell(outputs=(("Q", "D"), ("Z", "E")), data=("D", "E")),
            None,
            id="unrelated",
        ),
        # an input the next-state expression never names (a static input)
        pytest.param(
            _cell(outputs=(("Q", "D"),), data=("D", "EN")), None, id="static-input"
        ),
        # the declared kind contradicts the measured forced level
        pytest.param(
            _cell(asyncs=(_R,)),
            _arcs(_measured("R", Q="high", QN="low")),
            id="kind-contradicted",
        ),
        # the forced levels disagree across the outputs
        pytest.param(
            _cell(asyncs=(_R,)),
            _arcs(_measured("R", Q="low", QN="low")),
            id="inconsistent",
        ),
        # a reset that clears only one of two state outputs
        pytest.param(
            _cell(asyncs=(_R,)), _arcs(_measured("R", Q="low")), id="spared-output"
        ),
        # a declared async pin with no measurement
        pytest.param(_cell(asyncs=(_R,)), None, id="unmeasured-async"),
        # a function that does not parse over the data pins (an `arcs` override)
        pytest.param(_cell(outputs=(("Q", "IQ"),)), None, id="unparsed-function"),
    ],
)
def test_no_group_when_the_state_cannot_be_described(cell, async_arcs):
    state = cs.resolve_state(cell, async_arcs)
    assert state.group is None
    assert state.functions == dict.fromkeys(
        pin["name"] for pin in cell["pins"] if pin["direction"] == "output"
    )


def test_a_combinational_cell_has_no_state_and_keeps_its_pin_functions():
    assert cs.resolve_state({"clock_pin": None}) == cs.SequentialState(None, {})


# --------------------------------------------------------------------------- #
# Liberty text
# --------------------------------------------------------------------------- #


def _result(cell, async_arcs=None):
    """A `_characterize_cell`-shaped result: no arcs, no measured tables."""
    return {
        "cell": cell,
        "arcs": (),
        "tables": {},
        "power_tables": {},
        "pin_capacitance": {},
        "leakage": {"cell_leakage_power_pw": None, "states": []},
        "async_arcs": async_arcs,
    }


def _render(group):
    table = liberty_writer.Table2D((0.02,), (0.005,), ((0.1,),))
    arc = liberty_writer.TimingArc(
        "CLK", "non_unate", table, table, table, table, timing_type="rising_edge"
    )
    pins = (
        liberty_writer.Pin("CLK", "input"),
        liberty_writer.Pin("Q", "output", function="IQ", arcs=(arc,)),
    )
    library = liberty_writer.Library(
        name="t",
        operating_conditions=liberty_writer.OperatingConditions("tt", 1.0, 25.0, 1.8),
        cells=(liberty_writer.Cell("demo", pins, state=group),),
    )
    return liberty_writer.render_library(library)


def test_the_state_group_renders_before_the_pins():
    text = _render(
        liberty_writer.StateGroup(
            "ff", clocked_on="CLK", next_state="D", clear="!R", preset="!S"
        )
    )
    assert (
        "    ff (IQ, IQN) {\n"
        '      clocked_on : "CLK";\n'
        '      next_state : "D";\n'
        '      clear : "!R";\n'
        '      preset : "!S";\n'
        "    }\n"
        "    pin (CLK) {"
    ) in text
    assert "ff (" not in _render(None)


def test_a_latch_group_renders_its_enable_and_data():
    assert (
        '    latch (IQ, IQN) {\n      enable : "!E";\n      data_in : "D";\n    }\n'
    ) in _render(liberty_writer.StateGroup("latch", enable="!E", data_in="D"))


@pytest.mark.parametrize(
    "group",
    [
        liberty_writer.StateGroup("ff", clocked_on="CLK"),
        liberty_writer.StateGroup("ff", next_state="D"),
        liberty_writer.StateGroup("latch", enable="E"),
        liberty_writer.StateGroup("latch", data_in="D"),
    ],
)
def test_a_group_without_its_own_pair_is_refused(group):
    with pytest.raises(liberty_writer.LibertyWriteError, match="needs both"):
        _render(group)


def test_an_unknown_state_group_kind_is_refused():
    with pytest.raises(liberty_writer.LibertyWriteError, match="unknown state group"):
        _render(liberty_writer.StateGroup("sr", clocked_on="CLK", next_state="D"))


def test_a_sequential_result_names_the_state_on_each_output():
    cell = characterize._build_liberty_cell(
        result=_result(_cell()), grid={"output_load_pf": (0.01,)}
    )
    assert cell.state == liberty_writer.StateGroup(
        "ff", clocked_on="CLK", next_state="D"
    )
    assert [(pin.name, pin.function) for pin in cell.pins if pin.function] == [
        ("Q", "IQ"),
        ("QN", "IQN"),
    ]
    # With no describable state the outputs carry no function, as before.
    cell = characterize._build_liberty_cell(
        result=_result(_cell(outputs=(("Q", "D"),), data=("D", "EN"))),
        grid={"output_load_pf": (0.01,)},
    )
    assert cell.state is None and cell.pins[-1].function is None


def test_a_combinational_cell_keeps_its_declared_functions():
    cell = {
        "name": "inv",
        "area": None,
        "footprint": None,
        "clock_pin": None,
        "latch": False,
        "async_pins": (),
        "pins": (_pin("A"), _pin("Y", "!(A)")),
    }
    built = characterize._build_liberty_cell(
        result=_result(cell), grid={"output_load_pf": (0.01,)}
    )
    assert built.state is None
    assert [pin.function for pin in built.pins] == [None, "!(A)"]


# --------------------------------------------------------------------------- #
# End to end
# --------------------------------------------------------------------------- #


@_SKIP_NO_NGSPICE
@_SKIP_NO_YOSYS
def test_the_emitted_flop_is_mapped_by_dfflibmap(tmp_path):
    """The acceptance the group exists for: Yosys maps a `$_DFF_P_` onto the
    characterized flop, where the same `.lib` without its `ff` group and
    output `function` (what the command wrote before #11269) leaves it
    unmapped."""
    example = Path(__file__).parent.parent / "examples" / "characterize"
    request = json.loads((example / "request-dff.json").read_text())
    request["grid"] = {"input_transition_ns": [0.08], "output_load_pf": [0.01]}
    request["cell"]["netlist"] = str(example / "dff.spice")
    request["models"]["lib"] = str(example / "models.lib")
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))
    characterize.run_characterize(
        str(path), outdir=str(tmp_path / "out"), backend="local"
    )
    (lib,) = (tmp_path / "out").glob("*.lib")
    top = tmp_path / "counter.v"
    top.write_text(
        "module counter(input clk, input d, output q);\n"
        "  always @(posedge clk) q <= d;\n"
        "endmodule\n"
    )

    def mapping(lib_path: Path) -> str:
        script = (
            f"read_liberty -lib {lib_path}; read_verilog {top}; "
            f"synth -top counter; dfflibmap -liberty {lib_path}"
        )
        return subprocess.run(
            ["yosys", "-p", script], capture_output=True, text=True, check=False
        ).stdout

    log = mapping(lib)
    assert "is a direct match for cell type $_DFF_P_" in log
    assert re.search(
        r"\\dff_demo _DFF_P_ \(\.CLK\( \w+\), \.D\( \w+\), \.Q\( \w+\)\);", log
    )

    # The negative control is the same file as the command wrote it before
    # #11269: no `ff` group and no output `function`.
    kept: list[str] = []
    in_group = False
    for line in lib.read_text().splitlines():
        if line.startswith("    ff ("):
            in_group = True
        if in_group:
            in_group = line != "    }"
            continue
        if line.startswith('      function : "IQ"'):
            continue
        kept.append(line)
    stripped = tmp_path / "stripped.lib"
    stripped.write_text("\n".join(kept) + "\n")
    log = mapping(stripped)
    assert "unmapped dff cell: $_DFF_P_" in log
    assert "dff_demo _DFF_P_" not in log
