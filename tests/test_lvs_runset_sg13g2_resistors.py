"""Issue #11513: the IHP metal resistor cards of the reference-source census
reader, deck-free.

The PDK's own ``res_devices/res_metal1`` and ``res_topmetal1`` controls
spell one two-terminal resistor three ways -- a ``$[model]`` wrapper before
a positional value, a standalone backslash before the parameters, and a
standalone slash -- and the pinned runsets' ``CustomReader`` reads all three
as the model between the first two nets. The census reader behind
``device_census.reference_source`` did not: it read the first as a
three-terminal ``RES3`` and the second as a class named ``\\``, so ``klt
signoff`` refused the matching report as ``runset_unrecognised_device``.
The reader's poly behaviour, moved with it into
:mod:`klayout_tools.lvs_runset_sg13g2_resistors`, is in
``tests/test_lvs_runset_sg13g2_passives.py``; the same controls through the
pinned runsets are in ``tests/test_lvs_runset_parallel_unit_cards.py``."""

from __future__ import annotations

import klayout.db as kdb
import pytest

from klayout_tools import lvs_runset_census
from klayout_tools.lvs_runset_reference import reference_spice_reader
from klayout_tools.lvs_runset_sg13g2_resistors import (
    canonical_res_model,
    is_metal_resistor_model,
    metal_resistor_card,
)

_DECKS = ["sg13g2.lvs", "sg13cmos5l.lvs"]

#: The PDK's own control (``res_devices/netlist/<model>.cdl``): one card
#: per spelling, as ``(instance, net A, net B, card)``.
_CONTROLS = {
    "res_metal1": [
        ("Rm1", "net1", "net2", "Rm1 net1 net2 $[res_metal1] 22m l=1u w=5u"),
        ("Rm2", "net3", "net4", "Rm2 net3 net4 res_metal1 \\ l=1.5u w =5u"),
        ("Rm3", "net5", "net6", "Rm3 net5 net6 res_metal1 / length =1u width=6u"),
    ],
    "res_topmetal1": [
        ("Rm1", "net1", "net2", "Rm1 net1 net2 $[res_topmetal1] 3.6m l=1u w=5u"),
        ("Rm2", "net3", "net4", "Rm2 net3 net4 res_topmetal1 \\ l=1.5u w =5u"),
        ("Rm3", "net5", "net6", "Rm3 net5 net6 res_topmetal1 / length =1u width=6u"),
    ],
}


def _read(tmp_path, cards, deck_name, card_names=True):
    path = tmp_path / "reference.cdl"
    path.write_text(".subckt top\n" + "\n".join(cards) + "\n.ends top\n")
    deck = tmp_path / deck_name
    deck.write_text("# runset\n")
    netlist = kdb.Netlist()
    netlist.read(str(path), reference_spice_reader(str(deck), card_names=card_names))
    return netlist, str(path), str(deck)


def _devices(netlist, top="TOP"):
    """Device name -> ``(class, [net per terminal])`` of circuit ``top``."""
    return {
        str(device.name): (
            device.device_class().name,
            [
                device.net_for_terminal(t.id()).name
                for t in device.device_class().terminal_definitions()
            ],
        )
        for device in netlist.circuit_by_name(top).each_device()
    }


@pytest.mark.parametrize("deck_name", _DECKS)
@pytest.mark.parametrize("model", sorted(_CONTROLS))
def test_each_shipped_spelling_is_a_two_terminal_device_of_its_model(
    tmp_path, deck_name, model
):
    """Every card of the control reads as the runset reads it: one resistor
    of the metal model between its own two nets, whatever separates the model
    from the parameters and wherever the value stands."""
    for name, net_a, net_b, card in _CONTROLS[model]:
        netlist, _, _ = _read(tmp_path, [card], deck_name, card_names=False)
        assert _devices(netlist) == {
            name[1:].upper(): (model.upper(), [net_a.upper(), net_b.upper()])
        }


@pytest.mark.parametrize("deck_name", _DECKS)
@pytest.mark.parametrize("model", sorted(_CONTROLS))
def test_the_control_counts_three_cards_under_its_model(tmp_path, deck_name, model):
    netlist, path, deck = _read(
        tmp_path, [card for *_, card in _CONTROLS[model]], deck_name
    )
    assert _devices(netlist) == {
        name.upper(): (model.upper(), [a.upper(), b.upper()])
        for name, a, b, _ in _CONTROLS[model]
    }
    # The evidence ``klt signoff`` grades: one class, one count per card.
    assert lvs_runset_census._reference_source_census(path, deck) == {model.upper(): 3}
    assert lvs_runset_census._reference_source_census(
        path, deck, deck_vars={"no_parallel_res": "true"}
    ) == {model.upper(): 3}


@pytest.mark.parametrize("deck_name", _DECKS)
def test_a_value_before_the_model_and_a_bare_dollar_prefix_read_the_same(
    tmp_path, deck_name
):
    netlist, path, deck = _read(
        tmp_path,
        [
            "Rm4 net7 net8 20k res_metal1 w=1u l=1u",
            "Rm5 net9 net10 $res_metal1 33k l=1u w=1u",
            "Rm6 net11 net12 RES_TOPMETAL1 m=2 l=1u w=1u",
        ],
        deck_name,
    )
    assert _devices(netlist) == {
        "RM4": ("RES_METAL1", ["NET7", "NET8"]),
        "RM5": ("RES_METAL1", ["NET9", "NET10"]),
        "RM6": ("RES_TOPMETAL1", ["NET11", "NET12"]),
    }
    assert lvs_runset_census._reference_source_census(path, deck) == {
        "RES_METAL1": 2,
        "RES_TOPMETAL1": 1,
    }


@pytest.mark.parametrize("deck_name", _DECKS)
@pytest.mark.parametrize(
    ("first", "second", "third"),
    [
        # Parameters before the model: the nets are not the two fields
        # immediately before it.
        ("l=1u w=5u res_metal1", "l=1.5u w=5u res_metal1", "l=1u w=6u res_metal1"),
        # The runset's documented ``R=`` spellings, on either side.
        (
            "res_metal1 l=1u w=5u R=20k",
            "22m res_metal1 l=1.5u R=20k",
            "R=20k $[res_metal1] l=1u w=6u",
        ),
    ],
    ids=["params_first", "r_param"],
)
def test_model_last_and_r_parameter_cards_keep_their_nets(
    tmp_path, deck_name, first, second, third
):
    netlist, path, deck = _read(
        tmp_path,
        [f"Rm1 net1 net2 {first}", f"Rm2 net3 net4 {second}", f"Rm3 n5 n6 {third}"],
        deck_name,
    )
    assert _devices(netlist) == {
        "RM1": ("RES_METAL1", ["NET1", "NET2"]),
        "RM2": ("RES_METAL1", ["NET3", "NET4"]),
        "RM3": ("RES_METAL1", ["N5", "N6"]),
    }
    assert lvs_runset_census._reference_source_census(path, deck) == {"RES_METAL1": 3}


@pytest.mark.parametrize("deck_name", _DECKS)
def test_a_positional_expression_does_not_displace_the_metal_model(tmp_path, deck_name):
    netlist, path, deck = _read(
        tmp_path,
        [
            ".param rv=22m",
            "Rm1 net1 net2 22m res_metal1 l=1u w=5u",
            "Rm2 net3 net4 res_metal1 R={rv * 2} l=1.5u w=5u",
            "Rm3 net5 net6 res_metal1 {rv} l=1u w=6u",
        ],
        deck_name,
    )
    assert _devices(netlist) == {
        "RM1": ("RES_METAL1", ["NET1", "NET2"]),
        "RM2": ("RES_METAL1", ["NET3", "NET4"]),
        "RM3": ("RES_METAL1", ["NET5", "NET6"]),
    }
    circuit = netlist.circuit_by_name("TOP")
    assert circuit.device_by_name("RM2").parameter("R") == pytest.approx(0.044)
    assert circuit.device_by_name("RM3").parameter("R") == 0.0
    assert lvs_runset_census._reference_source_census(path, deck) == {"RES_METAL1": 3}


def test_a_metal_resistor_beside_valued_poly_resistors_keeps_both_readings(tmp_path):
    """The shipped ``rhigh`` form and a metal card in one file: the poly
    card keeps its substrate and resistance, the metal card its two nets."""
    netlist, path, deck = _read(
        tmp_path,
        [
            "RR1 net8 net9 3.1583k $SUB=sub $rhigh w=0.5e-6 l=0.96e-6 b=0",
            "Rp1 net1 net2 260 $SUB=sub $[rppd] m=1 l=0.5u w=0.5u",
            "Rs1 net3 net4 sub rsil m=1 l=0.5u w=0.5u R=3.1583k",
            "Rm1 net5 net6 $[res_metal1] 22m l=1u w=5u",
            "Rm2 net7 net10 res_topmetal1 \\ l=1.5u w =5u",
        ],
        "sg13g2.lvs",
    )
    devices = _devices(netlist)
    assert devices["RR1"] == ("RHIGH", ["NET8", "NET9", "SUB"])
    assert devices["RP1"] == ("RPPD", ["NET1", "NET2", "SUB"])
    assert devices["RS1"] == ("RSIL", ["NET3", "NET4", "SUB"])
    assert devices["RM1"] == ("RES_METAL1", ["NET5", "NET6"])
    assert devices["RM2"] == ("RES_TOPMETAL1", ["NET7", "NET10"])
    assert netlist.circuit_by_name("TOP").device_by_name("RR1").parameter("R") == 3158.3
    assert lvs_runset_census._reference_source_census(path, deck) == {
        "RES_METAL1": 1,
        "RES_TOPMETAL1": 1,
        "RHIGH": 1,
        "RPPD": 1,
        "RSIL": 1,
    }


@pytest.mark.parametrize("model", sorted(_CONTROLS))
def test_another_decks_reader_still_refuses_the_separator(tmp_path, model):
    """The rewrite is the SG13G2-family reader's alone: the plain reader of
    every other deck reads the backslash card as it always did."""
    with pytest.raises(RuntimeError, match="find a value"):
        _read(tmp_path, [_CONTROLS[model][1][3]], "gf180mcu.lvs", card_names=False)


@pytest.mark.parametrize(
    ("card", "rewritten"),
    [
        (
            "net1 net2 $[res_metal1] 22m l=1u w=5u",
            "net1 net2 22m MODEL=res_metal1 l=1u w=5u",
        ),
        (
            "net3 net4 res_metal1 \\ l=1.5u w =5u",
            "net3 net4 0 MODEL=res_metal1 l=1.5u w=5u",
        ),
        ("net5 net6 res_metal1 / length =1u", "net5 net6 0 MODEL=res_metal1 length=1u"),
        ("a b res_metal1 22 l=1u", "a b 22 MODEL=res_metal1 l=1u"),
        ("a b 20k res_metal1 w=1u", "a b 20k MODEL=res_metal1 w=1u"),
        ("a b $res_topmetal1 3.6m l=1u", "a b 3.6m MODEL=res_topmetal1 l=1u"),
        ("a b RES_METAL2 m=2", "a b 0 MODEL=res_metal2 m=2"),
        ("1 2 res_metal1 l=1u", "1 2 0 MODEL=res_metal1 l=1u"),
        # Every field before the model is carried on: parameters standing
        # there must not push the nets out of the card.
        ("a b l=1u w=5u res_metal1", "a b l=1u w=5u 0 MODEL=res_metal1"),
        ("a b l = 1u 22m res_metal1", "a b l=1u 22m MODEL=res_metal1"),
        # The value before the model wins over a numeric field after it, as
        # in the runset.
        ("a b 22m res_metal1 7 l=1u", "a b 22m MODEL=res_metal1 l=1u"),
        # ``R=`` is the resistance: no positional value beside it, which
        # KLayout would read as a third net.
        ("a b res_metal1 l=1u R=20k", "a b MODEL=res_metal1 l=1u R=20k"),
        ("a b 22m res_metal1 l=1u r = 5 m=2", "a b MODEL=res_metal1 l=1u r=5 m=2"),
        ("a b R=5 $[res_metal1] 22m", "a b R=5 MODEL=res_metal1"),
        ("a b res_metal1 {rv} l=1u", "a b 0 MODEL=res_metal1 {rv} l=1u"),
    ],
)
def test_metal_resistor_card_writes_an_explicit_model(card, rewritten):
    assert metal_resistor_card(card) == rewritten


@pytest.mark.parametrize(
    "card",
    [
        # A poly model comes first: the poly readers take the card.
        "a b sub $[rppd] w=1u",
        "a b 2.5k $SUB=sub $rhigh w=1u",
        "a b 0 rppd res_metal1",
        # Fewer than two fields before the model: no net is invented.
        "res_metal1 a b",
        "a res_metal1 l=1u",
        # No metal model at all.
        "a b 1k",
        "a b 1k m=2",
        "a b $[cap_cmim] 74.620f w=6.99u l=6.99u",
        "a b metal1 1k",
        "a b metal_resistor 1k",
    ],
)
def test_other_cards_are_left_as_written(card):
    assert metal_resistor_card(card) == card


def test_the_metal_families_are_the_runsets_prefix_rule():
    assert canonical_res_model("$[Res_Metal1]") == "res_metal1"
    assert canonical_res_model("$res_topmetal1 ") == "res_topmetal1"
    assert canonical_res_model("[rppd]") == "rppd"
    assert canonical_res_model("$cap_cmim") == "cap_cmim"
    assert is_metal_resistor_model("res_metal5")
    assert is_metal_resistor_model("res_topmetal2")
    assert not is_metal_resistor_model("rppd")
    assert not is_metal_resistor_model("tap")
    # The runset's rule is a prefix, not a list of the PDK's model names.
    assert is_metal_resistor_model("res_metallic")
