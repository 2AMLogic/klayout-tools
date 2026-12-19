"""The non-fatal gate-level mixed-signal caveat (issue #8340).

Positive and negative controls for the deck scan, then checks that the
caveat reaches the report without changing its grade or exit code.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import _stub_subprocess_run
from klayout_tools import sim
from klayout_tools.cli import main
from klayout_tools.sim_netlist_source import (
    GATE_LEVEL_CAVEAT_CODE,
    gate_level_caveat,
    scan_gate_level_deck,
)

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)

#: A purely digital control: gate models, an ordinary PWL stimulus, and the
#: adc/dac bridges at the boundary. Per the report, this shape (the
#: standalone gate-level deck) did not lose a transition.
DIGITAL = """\
.model lut3 d_genlut(rise_delay=[113e-12] fall_delay=[44e-12] table_values="11100000")
.model ff d_dff(clk_delay=50p)
.model adcb adc_bridge(in_low=0.9 in_high=0.9)
.model dacb dac_bridge(out_low=0 out_high=1.8)
Va a 0 PWL(0 0 1n 1.8)
Ib 0 b DC 1u
Aadc [a b c] [da db dc] adcb
Alut [da db dc] [dy] lut3
Aff dy dclk dset drst dq dqb ff
Adac [dq] [q] dacb
"""


def _scan(text: str):
    return scan_gate_level_deck({"netlist.cir": (text, None)})


# --------------------------------------------------------------------------- #
# Deck scan: positive controls
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("extra", "element"),
    [
        ("M1 q q 0 0 nmos w=1u l=0.15u\n", "M1"),
        ("Rload q 0 10k\n", "Rload"),
        ("Cload q 0 10f\n", "Cload"),
        ("Bsrc out 0 V=v(q)*2\n", "Bsrc"),
        # sky130 transistors are subckt calls into the PDK library, which the
        # scanned closure does not define.
        ("Xm1 q q 0 0 sky130_fd_pr__nfet_01v8 w=1 l=0.15\n", "Xm1"),
        # An analog XSPICE code model is an analog element.
        (".model g1 gain(gain=2)\nAgain q qx g1\n", "Again"),
    ],
)
def test_digital_deck_plus_analog_element_warns(extra, element):
    found = _scan(DIGITAL + extra)
    assert found == {
        "gate_model_types": ["d_dff", "d_genlut"],
        "analog_element": element,
    }


def test_shipped_pll_benchmark_is_a_positive_control():
    deck = (
        Path(__file__).parent.parent
        / "benchmarks/design-agent/reference/charge-pump-pll/pll.spice"
    )
    found = _scan(deck.read_text())
    assert found is not None
    assert found["gate_model_types"] == ["d_dff"]


def test_either_gate_model_alone_is_enough():
    lut_only = '.model lut3 d_genlut(table_values="10")\nR1 a 0 1k\n'
    dff_only = ".model ff d_dff\nR1 a 0 1k\n"
    assert _scan(lut_only)["gate_model_types"] == ["d_genlut"]
    assert _scan(dff_only)["gate_model_types"] == ["d_dff"]


def test_continuation_and_case_are_folded():
    deck = '.MODEL lut3\n+ D_GENLUT(table_values="10")\nr1 a 0 1k\n'
    assert _scan(deck)["gate_model_types"] == ["d_genlut"]


def test_subckt_holding_analog_elements_warns_when_instantiated():
    deck = DIGITAL + ".subckt rc a\nR1 a 0 1k\nC1 a 0 1p\n.ends rc\nXrc q rc\n"
    assert _scan(deck)["analog_element"] == "Xrc"


# --------------------------------------------------------------------------- #
# Deck scan: negative controls
# --------------------------------------------------------------------------- #


def test_purely_digital_control_with_stimulus_and_bridges_is_silent():
    # The ordinary analog stimulus (V/I sources) and the adc/dac bridges are
    # not an analog partition.
    assert _scan(DIGITAL) is None


def test_digital_subckt_wrapper_is_not_analog():
    wrapper = ".subckt cell a y\nAlut2 [a a a] [y] lut3\n.ends cell\n"
    deck = DIGITAL + wrapper + "Xc dq dy2 cell\n"
    assert _scan(deck) is None


def test_uninstantiated_analog_subckt_is_silent():
    assert _scan(DIGITAL + ".subckt rc a\nR1 a 0 1k\n.ends rc\n") is None


def test_unknown_a_model_is_not_counted_as_analog():
    # An A card whose model the closure does not declare cannot be classified.
    assert _scan(DIGITAL + "Amystery q qx somewhere_else\n") is None


def test_recursive_subckt_terminates():
    deck = DIGITAL + ".subckt loop a\nXl a loop\n.ends loop\nXtop q loop\n"
    assert _scan(deck) is None


@pytest.mark.parametrize(
    "mention",
    [
        "* this deck could have used d_genlut and d_dff\n",
        "R1 a 0 1k ; d_genlut d_dff\n",
        "R1 a 0 1k $ .model x d_dff\n",
        ".control\necho .model x d_genlut\n.endc\nR1 a 0 1k\n",
        ".param kind=d_genlut\nR1 a 0 1k\n",
        ".model lut3_like d_and(rise_delay=1n)\nR1 a 0 1k\n",
    ],
)
def test_gate_names_outside_a_model_type_token_are_silent(mention):
    assert _scan(mention) is None


def test_gate_models_without_analog_elements_and_analog_without_gates():
    assert _scan(".model ff d_dff\nVa a 0 1\n") is None
    assert _scan("R1 a 0 1k\nM1 a a 0 0 nmos\n") is None


# --------------------------------------------------------------------------- #
# gate_level_caveat(): request and engine gating, include closure
# --------------------------------------------------------------------------- #


def _netlist(tmp_path: Path, text: str, name: str = "body.spice") -> Path:
    path = tmp_path / name
    path.write_text(text)
    return path


@pytest.mark.parametrize("source", [None, "schematic", "extracted"])
def test_caveat_needs_gate_level_declaration(tmp_path, source):
    path = _netlist(tmp_path, DIGITAL + "R1 q 0 1k\n")
    request = {} if source is None else {"netlist_source": source}
    assert gate_level_caveat(request, str(path), "ngspice", None) is None


def test_caveat_is_ngspice_only(tmp_path):
    path = _netlist(tmp_path, DIGITAL + "R1 q 0 1k\n")
    request = {"netlist_source": "gate-level"}
    assert gate_level_caveat(request, str(path), "xyce", None) is None


def test_caveat_entry_shape_and_attribution(tmp_path):
    path = _netlist(tmp_path, DIGITAL + "R1 q 0 1k\n")
    entry = gate_level_caveat(
        {"netlist_source": "gate-level"}, str(path), "ngspice", None
    )
    assert entry is not None
    assert entry["severity"] == "warning"
    assert entry["code"] == GATE_LEVEL_CAVEAT_CODE
    assert entry["gate_model_types"] == ["d_dff", "d_genlut"]
    assert entry["analog_element"] == "R1"
    assert "not_scanned" not in entry
    message = entry["message"]
    # The engine observation stays attributed to its source.
    for phrase in ("#8340", "single reporter", "ngspice-47", "unconfirmed"):
        assert phrase in message
    assert "grades are unchanged" in message
    assert "bug" not in message.lower()


def test_gate_cards_pulled_in_by_include_are_scanned(tmp_path):
    _netlist(tmp_path, DIGITAL, name="gates.spice")
    path = _netlist(tmp_path, '.include "gates.spice"\nM1 q q 0 0 nmos\n')
    entry = gate_level_caveat(
        {"netlist_source": "gate-level"}, str(path), "ngspice", str(tmp_path)
    )
    assert entry is not None
    assert entry["analog_element"] == "M1"


def test_analog_element_in_included_file_names_the_file(tmp_path):
    _netlist(tmp_path, "Rload q 0 10k\n", name="load.spice")
    path = _netlist(tmp_path, DIGITAL + '.include "load.spice"\n')
    entry = gate_level_caveat(
        {"netlist_source": "gate-level"}, str(path), "ngspice", str(tmp_path)
    )
    assert entry is not None
    assert entry["analog_element"] == "Rload"
    assert entry["analog_element_file"].endswith("load.spice")


def test_include_of_a_purely_digital_file_stays_silent(tmp_path):
    _netlist(tmp_path, DIGITAL, name="gates.spice")
    path = _netlist(tmp_path, '.include "gates.spice"\nVclk clk 0 PULSE(0 1 0)\n')
    assert (
        gate_level_caveat(
            {"netlist_source": "gate-level"}, str(path), "ngspice", str(tmp_path)
        )
        is None
    )


def test_unreadable_netlist_is_silent(tmp_path):
    request = {"netlist_source": "gate-level"}
    assert gate_level_caveat(request, str(tmp_path / "nope"), "ngspice", None) is None


# --------------------------------------------------------------------------- #
# Report wiring: present in the report, grading and exit code unchanged
# --------------------------------------------------------------------------- #


def _request(tmp_path: Path, deck: str, **extra) -> Path:
    _netlist(tmp_path, deck)
    path = tmp_path / "request.json"
    path.write_text(
        json.dumps(
            {
                "netlist": "body.spice",
                "analysis": {"kind": "tran", "args": "1p 1n"},
                "measurements": [
                    {
                        "name": "vq",
                        "spice": ".meas tran vq FIND v(q) AT=1n",
                        "limits": {"min": 0.5},
                    }
                ],
                **extra,
            }
        )
    )
    return path


def _codes(report: dict) -> list[str]:
    return [d.get("code") for d in report.get("diagnostics") or []]


def test_run_report_carries_caveat_without_changing_grade(tmp_path, monkeypatch):
    _stub_subprocess_run(monkeypatch, log_text="vq                  =  1.80000e+00\n")
    deck = DIGITAL + "Rload q 0 10k\n"
    declared = sim.run_sim(str(_request(tmp_path, deck, netlist_source="gate-level")))
    plain = sim.run_sim(str(_request(tmp_path, deck)))

    assert GATE_LEVEL_CAVEAT_CODE in _codes(declared)
    assert GATE_LEVEL_CAVEAT_CODE not in _codes(plain)
    assert declared["status"] == plain["status"] == "pass"
    assert [c["status"] for c in declared["corners"]] == [
        c["status"] for c in plain["corners"]
    ]
    assert declared["measurements"] == plain["measurements"]


def test_run_report_is_silent_for_purely_digital_control(tmp_path, monkeypatch):
    _stub_subprocess_run(monkeypatch, log_text="vq                  =  1.80000e+00\n")
    report = sim.run_sim(str(_request(tmp_path, DIGITAL, netlist_source="gate-level")))
    assert GATE_LEVEL_CAVEAT_CODE not in _codes(report)
    assert report["status"] == "pass"


def test_cli_exit_code_unchanged_and_caveat_in_json(tmp_path, monkeypatch, capsys):
    _stub_subprocess_run(monkeypatch, log_text="vq                  =  1.80000e+00\n")
    deck = DIGITAL + "Rload q 0 10k\n"

    plain_exit = main(["sim", str(_request(tmp_path, deck)), "--format", "json"])
    capsys.readouterr()
    request = _request(tmp_path, deck, netlist_source="gate-level")
    declared_exit = main(["sim", str(request), "--format", "json"])
    data = json.loads(capsys.readouterr().out)

    assert declared_exit == plain_exit == 0
    assert GATE_LEVEL_CAVEAT_CODE in _codes(data)


def test_dry_run_carries_caveat(tmp_path):
    deck = DIGITAL + "Rload q 0 10k\n"
    dry = sim.run_sim(
        str(_request(tmp_path, deck, netlist_source="gate-level")), dry_run=True
    )
    assert dry["status"] == "valid"
    assert GATE_LEVEL_CAVEAT_CODE in _codes(dry)
    plain = sim.run_sim(str(_request(tmp_path, deck)), dry_run=True)
    assert GATE_LEVEL_CAVEAT_CODE not in _codes(plain)


# --- SPICE scoping of .model cards (PR #8349 review) -----------------------

_SCOPE_CONTROL = """\
.model timed d_dff(clk_delay=50p)
.model to_digital adc_bridge(in_low=0.9 in_high=0.9)
Va a 0 PWL(0 0 1n 1.8)
Abound [a] [da] to_digital
Aff da dclk dset drst dq dqb timed
"""
_LOCAL_INVERTER = ".subckt unused i o\n.model timed d_inverter\n.ends\n"
_LOCAL_GAIN = ".subckt unused i o\n.model to_digital gain(gain=2)\n.ends\n"


@pytest.mark.parametrize("subckt_first", [False, True])
def test_local_model_in_unused_subckt_does_not_hide_top_level_gate(subckt_first):
    body = _SCOPE_CONTROL + "Rload out 0 100k\n"
    text = _LOCAL_INVERTER + body if subckt_first else body + _LOCAL_INVERTER
    found = scan_gate_level_deck({"n": (text, None)})
    assert found is not None and found["analog_element"] == "Rload"


@pytest.mark.parametrize("subckt_first", [False, True])
def test_local_model_in_unused_subckt_does_not_flip_top_level_bridge(subckt_first):
    text = (
        _LOCAL_GAIN + _SCOPE_CONTROL if subckt_first else _SCOPE_CONTROL + _LOCAL_GAIN
    )
    assert scan_gate_level_deck({"n": (text, None)}) is None


@pytest.mark.parametrize("top_first", [False, True])
def test_subckt_a_card_prefers_its_local_model(top_first):
    sub = ".subckt blk i o\n.model m adc_bridge\nAm [i] [o] m\n.ends\n"
    top = ".model ff d_dff\n.model m gain\nX1 a b blk\nVa a 0 DC 1\n"
    text = top + sub if top_first else sub + top
    assert scan_gate_level_deck({"n": (text, None)}) is None


def test_gate_model_only_in_unused_subckt_is_silent():
    text = ".subckt unused i o\n.model g d_genlut\n.ends\nR1 a 0 1k\n"
    assert scan_gate_level_deck({"n": (text, None)}) is None


def test_gate_model_in_reached_subckt_counts():
    text = ".subckt blk i o\n.model g d_genlut\n.ends\nX1 a b blk\nR1 a 0 1k\n"
    found = scan_gate_level_deck({"n": (text, None)})
    assert found is not None and found["gate_model_types"] == ["d_genlut"]
