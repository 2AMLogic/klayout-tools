"""`klt characterize` and ``.GLOBAL`` nodes no source holds (issue #12337).

Every instance of a characterization deck shares a global node, so an
extracted netlist's floating ``vsubs`` couples them. The classification and
the decks are tested here with a stubbed simulator. The companion ngspice
tests exercise the same circuits through the complete characterization run.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from klayout_tools import (
    characterize,
    characterize_async,
    characterize_bisect_deck,
    characterize_netlist,
    extract_base,
    liberty_writer,
)
from klayout_tools.characterize_netlist import GlobalNodes, resolve_global_nodes
from klayout_tools.characterize_netlist_reader import ModelInputs
from test_characterize import _inverter_request, _plan_for

_ANCHOR = "Rvsubs_dctie vsubs 0 1e+12\n"
_RAILS = {"VDD": "vdd", "VSS": "0"}


def _inverter(body: str = _ANCHOR, *, head: str = ".GLOBAL vsubs\n", tail: str = ""):
    """An extracted-style inverter: capacitances to the substrate, then
    ``body`` inside the ``.subckt`` and ``tail`` after it."""
    return (
        f"* extracted\n{head}"
        ".subckt inv_demo Y A VDD VSS\n"
        "MN Y A VSS VSS nfet_demo w=1u l=0.15u\n"
        "MP Y A VDD VDD pfet_demo w=2u l=0.15u\n"
        "C1 Y vsubs 0.5f\n"
        "C2 A vsubs 0.3f\n"
        "C3 VDD vsubs 0.4f\n"
        f"{body}"
        f".ends inv_demo\n{tail}"
    )


def _resolve(tmp_path: Path, text: str) -> GlobalNodes:
    path = tmp_path / "cell.spice"
    path.write_text(text)
    return resolve_global_nodes(str(path), "inv_demo", _RAILS)


# --------------------------------------------------------------------------- #
# Which nodes are tied, warned about, or left alone
# --------------------------------------------------------------------------- #


def test_dc_anchor_threshold_is_extracts_default_tie():
    assert (
        characterize_netlist.DC_ANCHOR_MIN_OHM
        == extract_base.SUBSTRATE_DC_TIE_RESISTANCE_OHM
    )


def test_anchor_only_substrate_nodes_are_tied_including_isolated_ones(tmp_path):
    found = _resolve(
        tmp_path,
        _inverter(
            _ANCHOR + "C4 Y vsubs_iso0 0.1f\nRvsubs_iso0_dctie vsubs_iso0 0 1e+12\n",
            head=".global VSUBS\n+ vsubs_iso0\n",
        ),
    )
    assert found == GlobalNodes(tie=("VSUBS", "vsubs_iso0"))


@pytest.mark.parametrize(
    "text",
    [
        pytest.param(_inverter(tail="Vtie vsubs 0 0\n"), id="source-at-top"),
        pytest.param(_inverter(_ANCHOR + "Vsub vsubs VSS 0\n"), id="source-inside"),
        pytest.param(_inverter("Rvsubs_dctie vsubs 0 0.001\n"), id="extract-hard-tie"),
        pytest.param(_inverter("Rsub vsubs VSS 500m\n"), id="hard-tie-to-gnd-pin"),
        pytest.param(_inverter(tail="Bsub vsubs 0 V=0\n"), id="behavioral-source"),
        pytest.param(_inverter(head=""), id="no-global-card"),
        pytest.param(
            ".GLOBAL vsubs vdd 0\n.subckt inv_demo Y A VDD VSS\n"
            "R1 Y A 1k\n.ends\n"
            ".subckt other X\nRdc vsubs 0 1e12\nC1 X vsubs 1f\n.ends\n",
            id="global-used-only-by-another-cell",
        ),
    ],
)
def test_held_or_absent_nodes_are_left_alone(tmp_path, text):
    assert _resolve(tmp_path, text) == GlobalNodes()


def test_anchor_in_an_instantiated_child_subcircuit_counts(tmp_path):
    text = (
        ".GLOBAL vsubs\n"
        ".subckt leaf A\nC1 A vsubs 1f\nRdc vsubs 0 1T\n.ends\n"
        ".subckt inv_demo Y A VDD VSS\nXl A leaf m=1\nR1 Y A 1k\n.ends\n"
    )
    assert _resolve(tmp_path, text) == GlobalNodes(tie=("vsubs",))


def test_named_resistance_spelling_and_a_self_include(tmp_path):
    text = _inverter("Rdc vsubs 0 tc1=0 r={1e12}\n", tail=".include cell.spice\n")
    assert _resolve(tmp_path, text) == GlobalNodes(tie=("vsubs",))


def test_included_files_are_read(tmp_path):
    (tmp_path / "extracted.spice").write_text(_inverter())
    assert _resolve(tmp_path, '.include "extracted.spice"\n') == GlobalNodes(
        tie=("vsubs",)
    )
    # The documented workaround: a wrapper that appends the source.
    wrapper = ".include extracted.spice\nVtie vsubs 0 0\n"
    assert _resolve(tmp_path, wrapper) == GlobalNodes()


def test_unread_include_blocks_the_tie(tmp_path):
    """The unread file may hold a source; a second one would be singular."""
    found = _resolve(tmp_path, _inverter(tail=".include missing.spice\n"))
    assert found.tie == ()
    assert "include could not be read" in found.floating[0][1]
    assert "missing.spice" in found.floating[0][1]


# --------------------------------------------------------------------------- #
# Every generated deck
# --------------------------------------------------------------------------- #


def _cell_with_nodes(**overrides) -> dict:
    return {
        "name": "dff",
        "subckt": "dff",
        "netlist_path": "dff.spice",
        "global_nodes": GlobalNodes(tie=("vsubs", "vsubs_iso0")),
        "terminals": ("Q", "CLK", "D", "R", "VDD", "VSS"),
        "output_pins": ("Q",),
        "clock_pin": "CLK",
        **overrides,
    }


_TIE_LINES = [
    ".include dff.spice",
    "Vklt_gtie0 vsubs 0 DC 0",
    "Vklt_gtie1 vsubs_iso0 0 DC 0",
]


def _assert_tied(netlist_text: str):
    lines = netlist_text.splitlines()
    start = lines.index(_TIE_LINES[0])
    assert lines[start : start + 3] == _TIE_LINES


_DECK_KWARGS = dict(
    rail_nodes={"VDD": "vdd", "VSS": "0"},
    vdd=1.8,
    thresholds=liberty_writer.Thresholds(),
    ramps_ns=(0.1,),
    settle_ns=2.0,
    edge="rising",
)


def test_constraint_deck_ties_the_global_nodes():
    case = characterize_bisect_deck.ConstraintCase(
        pin="D",
        edge="rise",
        kind="setup",
        output_pin="Q",
        others=(("R", False),),
        start_level=False,
        captured_level=True,
        out_rising=True,
    )
    text, _, _ = characterize_bisect_deck.build_deck(
        cell=_cell_with_nodes(),
        cases=(case,),
        probes=[(0, 0, 0, 0.5)],
        window_ns=(-1.0, 2.0),
        load_pf=0.005,
        **_DECK_KWARGS,
    )
    _assert_tied(text)


def test_async_deck_ties_the_global_nodes():
    case = characterize_async.AsyncCase(
        pin="R",
        active_level=True,
        output_pin="Q",
        high_state=(("D", True),),
        low_state=(("D", False),),
    )
    text, _, _ = characterize_async.build_async_deck(
        cell=_cell_with_nodes(),
        cases=(case,),
        probes=[(0, 0, 0, False)],
        loads_pf=(0.005,),
        **_DECK_KWARGS,
    )
    _assert_tied(text)


@pytest.mark.parametrize("slew_rows", [None, frozenset({1})])
def test_main_deck_and_split_grid_legs_tie_the_global_nodes(tmp_path, slew_rows):
    netlist = tmp_path / "extracted.spice"
    netlist.write_text(_inverter())
    request = _inverter_request(tmp_path)
    request["cell"]["netlist"] = str(netlist)
    _, resolved = _plan_for(tmp_path, request)
    plan = characterize._build_stimulus_plan(**resolved, slew_rows=slew_rows)
    lines = plan["netlist_text"].splitlines()
    assert lines[lines.index(f".include {netlist}") + 1] == "Vklt_gtie0 vsubs 0 DC 0"


# Port bindings, ``.lib`` sections, ``.if`` blocks and floating references.

_BIAS_CELL = ".subckt bias B\nVref B 0 0.2\n.ends\n"
_BIAS_INSTANCE = _inverter(tail=_BIAS_CELL + "Xref vsubs bias\n")
_LIB_SOURCE = _inverter(tail=".lib parts.lib on\n")
_PARTS_LIB = ".lib off\n.endl\n.LIB ON\nVsub vsubs 0 0.2\n.endl on\n"
_INACTIVE = _inverter(tail=".if (0)\nVoff vsubs 0 0\n.endif\n")
_PROBE = _inverter(_ANCHOR + "Vp vsubs sense 0\nCs sense Y 0.5f\n")


@pytest.mark.parametrize(
    "text",
    [
        pytest.param(_BIAS_INSTANCE, id="source-behind-a-top-level-port"),
        pytest.param(
            _inverter(_ANCHOR + "Xref vsubs bias m=1\n", tail=_BIAS_CELL),
            id="source-behind-a-port-inside-the-cell",
        ),
        pytest.param(
            _inverter(
                tail=".subckt via P\nXb P bias\n.ends\nXv vsubs via\n" + _BIAS_CELL
            ),
            id="source-two-ports-down",
        ),
        pytest.param(_LIB_SOURCE, id="source-in-a-selected-lib-section"),
        pytest.param(_inverter(tail="Vs vsubs mid 0\nRm mid 0 0.5\n"), id="chain"),
        pytest.param(
            _inverter(_ANCHOR + "Vs vsubs VDD 0\n"), id="source-to-a-supply-terminal"
        ),
    ],
)
def test_a_source_reached_through_the_hierarchy_holds_the_node(tmp_path, text):
    (tmp_path / "parts.lib").write_text(_PARTS_LIB)
    assert _resolve(tmp_path, text) == GlobalNodes()


def test_only_the_selected_lib_section_is_read(tmp_path):
    (tmp_path / "parts.lib").write_text(_PARTS_LIB)
    text = _inverter(tail=".lib 'parts.lib' off\n")
    assert _resolve(tmp_path, text) == GlobalNodes(tie=("vsubs",))


@pytest.mark.parametrize("card", [".lib parts.lib nope\n", ".lib missing.lib on\n"])
def test_an_unread_lib_section_blocks_the_tie(tmp_path, card):
    (tmp_path / "parts.lib").write_text(_PARTS_LIB)
    found = _resolve(tmp_path, _inverter(tail=card))
    assert found.tie == ()
    assert "could not be read" in found.floating[0][1]


@pytest.mark.parametrize(
    "text",
    [
        pytest.param(_INACTIVE, id="inactive-source"),
        pytest.param(_inverter(tail=".if(1)\nVon vsubs 0 0\n.endif\n"), id="active"),
        pytest.param(
            _inverter(tail=".if (0)\n.include source.spice\n.endif\n"), id="include"
        ),
        pytest.param(
            _inverter(tail=_BIAS_CELL + "Xref vsubs extra bias\n"), id="port-mismatch"
        ),
    ],
)
def test_an_undecidable_connection_is_reported_not_tied(tmp_path, text):
    (tmp_path / "source.spice").write_text("Vsub vsubs 0 0\n")
    found = _resolve(tmp_path, text)
    assert found.tie == ()
    assert "cannot be told" in found.floating[0][1]


def test_a_source_with_a_floating_reference_holds_nothing(tmp_path):
    assert _resolve(tmp_path, _PROBE) == GlobalNodes(tie=("vsubs",))
    loaded = _inverter(_ANCHOR + "Vp vsubs sense 0\nRs sense 0 10k\n")
    [(_, why)] = _resolve(tmp_path, loaded).floating
    assert "smallest resistor to ground is 10000 ohm" in why


def test_joined_global_nodes_get_one_tie(tmp_path):
    """A second 0 V source would close a loop through the joining one."""
    body = _ANCHOR + "Rdc2 sub2 0 1e12\nVj vsubs sub2 0\n"
    text = _inverter(body, head=".GLOBAL vsubs sub2\n")
    assert _resolve(tmp_path, text) == GlobalNodes(tie=("vsubs",))


def test_a_short_to_a_signal_terminal_is_reported(tmp_path):
    [(_, why)] = _resolve(tmp_path, _inverter(_ANCHOR + "Vs vsubs A 0\n")).floating
    assert "signal terminal" in why


@pytest.mark.parametrize(
    "card",
    [
        "Sbias tap bias en 0 swbias",
        "Wbias tap bias Vcontrol swbias",
        "Ibias tap 0 1n",
        "Dclamp tap vdd dbias",
        "Abridge %vd(tap bias) %d(out) bridge",
    ],
)
def test_possible_dc_drive_reached_through_a_probe_blocks_the_tie(tmp_path, card):
    found = _resolve(tmp_path, _inverter(tail=f"Vprobe vsubs tap 0\n{card}\n"))
    assert not found.tie
    [(node, why)] = found.floating
    assert node == "vsubs"
    assert card.split()[0] in why


def test_switch_sensing_the_substrate_does_not_drive_it(tmp_path):
    found = _resolve(tmp_path, _inverter(tail="S1 out bias vsubs 0 swbias\n"))
    assert found == GlobalNodes(tie=("vsubs",))


@pytest.mark.parametrize(
    "model", [".model dev NMOS (level=1)", ".model dev.0 nmos(level=1)"]
)
def test_known_nmos_body_can_load_an_anchored_substrate(tmp_path, model):
    text = _inverter("Rdc vsubs 0 1T\n", tail=f"Mload (d g s vsubs) dev\n{model}\n")
    assert _resolve(tmp_path, text) == GlobalNodes(tie=("vsubs",))


@pytest.mark.parametrize(
    ("pins", "model"),
    [
        ("vsubs gate s vsubs", ".model dev nmos"),
        ("d gate vsubs vsubs", ".model dev nmos"),
        ("d gate s vsubs", ".model dev pmos"),
        ("d gate s vsubs", ""),
        ("d gate s vsubs", ".model dev.0 nmos\n.model dev.1 pmos"),
        ("d gate s vsubs", ".if (1)\n.model dev nmos\n.endif"),
        ("d gate s vsubs extra", ".model dev nmos"),
    ],
)
def test_possible_mos_bias_preserves_the_circuit(tmp_path, pins, model):
    found = _resolve(tmp_path, _inverter(tail=f"Mbias {pins} dev\n{model}\n"))
    assert not found.tie
    [(_, why)] = found.floating
    assert "Mbias" in why


def test_nmos_bulk_without_an_anchor_preserves_the_circuit(tmp_path):
    text = _inverter("", tail="Mload d g s vsubs dev\n.model dev nmos\n")
    [(_, why)] = _resolve(tmp_path, text).floating
    assert "bulk of `Mload`" in why
    assert "Vtie" not in why


@pytest.mark.parametrize(
    ("supply", "can_tie"),
    [
        ("Vrail channel 0 DC 1.8", True),
        ("Vrail 0 channel -1.8", True),
        ("Vrail d channel 0", True),
        ("Vrail channel 0 -1", False),
        ("Vrail channel ref 0.3", False),
        ("Vrail channel 0 PULSE(0 -1 1n 1n 1n 1n 10n)", False),
        ("Ibias channel 0 1u", False),
    ],
)
def test_nmos_body_junction_can_be_forward_biased(tmp_path, supply, can_tie):
    text = _inverter(
        tail=f"Mbody channel 0 channel vsubs dev\n.model dev nmos\n{supply}\n"
    )
    found = _resolve(tmp_path, text)
    if can_tie:
        assert found == GlobalNodes(tie=("vsubs",))
    else:
        assert not found.tie
        [(_, why)] = found.floating
        assert supply.split()[0] in why and "forward-bias" in why


@pytest.mark.parametrize("pin", ["vsubs", "other"])
def test_unresolved_instance_can_drive_global_internally(tmp_path, pin):
    text = _inverter(head=".global vsubs unused\n", tail=f"Xref {pin} unknown_bias\n")
    found = _resolve(tmp_path, text)
    assert not found.tie
    [(node, why)] = found.floating
    assert node == "vsubs" and "unknown_bias" in why


def test_only_global_referenced_in_a_code_model_port_group_is_reported(tmp_path):
    text = (
        ".global unused bias[1]\n.subckt inv_demo Y A VDD VSS\n"
        "Abridge %vd([bias[1] Y]) %d(out) bridge\n.ends\n"
    )
    found = _resolve(tmp_path, text)
    [(node, why)] = found.floating
    assert node == "bias[1]" and "Abridge" in why


def test_parenthesized_ports_bind_actuals_before_parameters(tmp_path):
    text = _inverter(
        tail=(
            ".subckt bias (A B) params: v=0.2\nVref A B {v}\n.ends\n"
            "Xref (vsubs, 0) bias v=0.25\n"
        )
    )
    assert _resolve(tmp_path, text) == GlobalNodes()


def test_unread_runner_pdk_cannot_hide_a_bias_source(tmp_path):
    cell = tmp_path / "cell.spice"
    cell.write_text(_inverter())
    inputs = ModelInputs(
        {"pdk": "remote-only", "pdk_root": str(tmp_path / "absent"), "lib": "pdk.lib"},
        "tt",
        str(tmp_path),
    )
    result = resolve_global_nodes(str(cell), "inv_demo", _RAILS, inputs)
    assert not result.tie
    [(node, why)] = result.floating
    assert node == "vsubs" and "pdk.lib" in why


def test_processless_corner_ignores_unselected_library(tmp_path):
    cell = tmp_path / "cell.spice"
    cell.write_text(_inverter())
    inputs = ModelInputs({"lib": "unused.lib"}, None, str(tmp_path))
    assert resolve_global_nodes(str(cell), "inv_demo", _RAILS, inputs) == GlobalNodes(
        tie=("vsubs",)
    )
