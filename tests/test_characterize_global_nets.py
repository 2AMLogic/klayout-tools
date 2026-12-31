"""`klt characterize` and ``.GLOBAL`` nodes no source holds (issue #12337).

Every instance of a characterization deck shares a global node, so an
extracted netlist's floating ``vsubs`` couples them. The classification and
the decks are tested with no simulator; `sim.run_sim` is stubbed for the
response fields, and one ``ngspice`` run pins the numbers.
"""

from __future__ import annotations

import json
import zlib
from pathlib import Path

import pytest

from helpers.tool_probes import SKIP_NO_NGSPICE as _SKIP_NO_NGSPICE
from klayout_tools import (
    characterize,
    characterize_async,
    characterize_bisect_deck,
    characterize_netlist,
    extract_base,
    liberty_writer,
    sim,
)
from klayout_tools.characterize_netlist import GlobalNodes, resolve_global_nodes
from klayout_tools.cli import main
from test_characterize import _inverter_request, _plan_for, _write_request

_EXAMPLE_MODELS = (
    Path(__file__).parent.parent / "examples" / "characterize" / "models.lib"
)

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


@pytest.mark.parametrize(
    ("body", "why"),
    [
        pytest.param("Rsub vsubs 0 10k\n", "only through 10000 ohm", id="resistive"),
        pytest.param("", "no voltage source or resistor", id="capacitors-only"),
        pytest.param(
            _ANCHOR + "Rnet vsubs tap 20\n", "only through 1e+12 ohm", id="network"
        ),
        pytest.param(
            "Rsub vsubs 0 {rsub}\n", "no voltage source or resistor", id="expression"
        ),
    ],
)
def test_other_floating_nodes_are_reported_not_replaced(tmp_path, body, why):
    found = _resolve(tmp_path, _inverter(body))
    assert found.tie == ()
    [(node, reason)] = found.floating
    assert node == "vsubs"
    assert why in reason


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


# --------------------------------------------------------------------------- #
# The response and stderr
# --------------------------------------------------------------------------- #


def _stub_run_sim(path, **_kwargs):
    with open(path, encoding="utf-8") as handle:
        request = json.load(handle)
    return {
        "corners": [
            {
                "corner_id": "c0",
                "status": "pass",
                "runtime_s": 1.0,
                "measurements": [
                    {"name": m["name"], "value": 1e-12 * (1 + zlib.crc32(b"v") % 7)}
                    for m in request["measurements"]
                ],
            }
        ],
        "environment": {},
    }


def _run_cli(tmp_path, monkeypatch, capsys, netlist_text):
    monkeypatch.setattr(sim, "run_sim", _stub_run_sim)
    netlist = tmp_path / "extracted.spice"
    netlist.write_text(netlist_text)
    request = _inverter_request(tmp_path)
    request["cell"]["netlist"] = str(netlist)
    path = _write_request(tmp_path, request)
    code = main(
        ["characterize", str(path), "--outdir", str(tmp_path / "out")]
        + ["--format", "json"]
    )
    captured = capsys.readouterr()
    assert code == 0, captured.out + captured.err
    report = json.loads(captured.out)
    deck = Path(report["simulation"]["testbench"]).read_text()
    return report, deck, captured.err


def test_tie_is_reported_in_the_response(tmp_path, monkeypatch, capsys):
    report, deck, err = _run_cli(tmp_path, monkeypatch, capsys, _inverter())
    assert report["simulation"]["tied_global_nodes"] == ["vsubs"]
    assert report["cells"][0]["simulation"]["tied_global_nodes"] == ["vsubs"]
    assert "warnings" not in report
    assert "Vklt_gtie0 vsubs 0 DC 0" in deck
    assert "floating" not in err


@pytest.mark.parametrize(
    "netlist_text",
    [_inverter(tail="Vtie vsubs 0 0\n"), _inverter(head="")],
    ids=["already-driven", "no-global-card"],
)
def test_nothing_is_added_or_reported_otherwise(
    tmp_path, monkeypatch, capsys, netlist_text
):
    report, deck, err = _run_cli(tmp_path, monkeypatch, capsys, netlist_text)
    assert "tied_global_nodes" not in report["simulation"]
    assert "warnings" not in report
    assert "Vklt_gtie" not in deck
    assert "WARNING" not in err


def test_floating_node_warns_in_json_and_on_stderr(tmp_path, monkeypatch, capsys):
    report, deck, err = _run_cli(
        tmp_path, monkeypatch, capsys, _inverter("Rsub vsubs 0 10k\n")
    )
    [warning] = report["warnings"]
    assert warning["category"] == "floating_global_node"
    assert warning["count"] == 1
    assert "'vsubs' of cell(s) inv_demo" in warning["text"]
    assert "Vtie vsubs 0 0" in warning["text"]
    assert f"WARNING: {warning['text']}" in err
    assert "Vklt_gtie" not in deck


def test_one_warning_covers_every_cell_sharing_a_node():
    results = [
        {
            "cell": {
                "name": f"c{index}",
                "global_nodes": GlobalNodes(floating=(("vsubs", "why"),)),
            }
        }
        for index in range(7)
    ]
    [warning] = characterize_netlist.warning_report(results)["warnings"]
    assert warning["count"] == 7
    assert "c0, c1, c2, c3, c4, +2 more" in warning["text"]


# --------------------------------------------------------------------------- #
# The numbers, through ngspice
# --------------------------------------------------------------------------- #


def _characterize(tmp_path: Path, name: str, netlist_text: str) -> dict:
    netlist = tmp_path / f"{name}.spice"
    netlist.write_text(netlist_text)
    request = _inverter_request(tmp_path, models={"lib": str(_EXAMPLE_MODELS)})
    request["cell"]["netlist"] = str(netlist)
    request["corner"]["process"] = "tt"
    path = _write_request(tmp_path, request, f"{name}.json")
    return characterize.run_characterize(
        str(path), outdir=str(tmp_path / name), backend="local"
    )


@_SKIP_NO_NGSPICE
def test_floating_substrate_measures_like_the_hand_tied_netlist(tmp_path):
    floating = _characterize(tmp_path, "floating", _inverter())
    by_hand = _characterize(tmp_path, "by_hand", _inverter(tail="Vtie vsubs 0 0\n"))

    assert floating["simulation"]["tied_global_nodes"] == ["vsubs"]
    assert "tied_global_nodes" not in by_hand["simulation"]
    for ours, theirs in zip(
        floating["leakage"]["states"], by_hand["leakage"]["states"], strict=True
    ):
        assert ours["value_pw"] == pytest.approx(theirs["value_pw"], rel=1e-3)
    for table in ("cell_rise", "cell_fall", "rise_power", "fall_power"):
        for ours, theirs in zip(
            floating["arcs"][0][table]["values"],
            by_hand["arcs"][0][table]["values"],
            strict=True,
        ):
            assert ours == pytest.approx(theirs, rel=1e-3)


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
    assert "only through 10000 ohm" in why


def test_joined_global_nodes_get_one_tie(tmp_path):
    """A second 0 V source would close a loop through the joining one."""
    body = _ANCHOR + "Rdc2 sub2 0 1e12\nVj vsubs sub2 0\n"
    text = _inverter(body, head=".GLOBAL vsubs sub2\n")
    assert _resolve(tmp_path, text) == GlobalNodes(tie=("vsubs",))


def test_a_short_to_a_signal_terminal_is_reported(tmp_path):
    [(_, why)] = _resolve(tmp_path, _inverter(_ANCHOR + "Vs vsubs A 0\n")).floating
    assert "signal terminal" in why


@_SKIP_NO_NGSPICE
@pytest.mark.parametrize(
    "netlist_text", [_BIAS_INSTANCE, _LIB_SOURCE], ids=["port", "lib-section"]
)
def test_an_already_driven_substrate_still_simulates(tmp_path, netlist_text):
    """A tie beside either source would make the matrix singular.

    The ``.lib`` target is made absolute: the deck runs from another directory,
    and ngspice-42 does not look beside the netlist for a relative one.
    """
    parts = tmp_path / "parts.lib"
    parts.write_text(_PARTS_LIB)
    netlist_text = netlist_text.replace("parts.lib", str(parts))
    report = _characterize(tmp_path, "driven", netlist_text)
    assert "tied_global_nodes" not in report["simulation"]
    assert "warnings" not in report


@_SKIP_NO_NGSPICE
def test_an_inactive_source_is_not_silent(tmp_path):
    report = _characterize(tmp_path, "inactive", _INACTIVE)
    assert "tied_global_nodes" not in report["simulation"]
    assert report["warnings"][0]["category"] == "floating_global_node"


@_SKIP_NO_NGSPICE
def test_a_floating_reference_probe_measures_like_the_hand_tied_netlist(tmp_path):
    probed = _characterize(tmp_path, "probed", _PROBE)
    by_hand = _characterize(tmp_path, "tied", _PROBE + "Vtie vsubs 0 0\n")
    assert probed["simulation"]["tied_global_nodes"] == ["vsubs"]
    for ours, theirs in zip(
        probed["leakage"]["states"], by_hand["leakage"]["states"], strict=True
    ):
        assert ours["value_pw"] == pytest.approx(theirs["value_pw"], rel=1e-3)
