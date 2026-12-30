"""``klt extract --load-solve`` on every curated deck (issue #12099).

The decks register their routing layers under different names (FinFET decks
number metals and vias from 1), so each is pinned against the pair resistance
``--resistance-port`` reports for the same two places.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from klayout_tools.decks import get_extraction_deck
from klayout_tools.extract import run_extract

_LOAD_BOX = [8, 0, 9, 0.5]


def _stack(tmp_path, deck_name: str) -> str:
    """A 10 um first-metal rail, strapped to second metal near its right end."""
    deck = get_extraction_deck(deck_name)
    layout = kdb.Layout()
    layout.dbu = 0.00025
    top = layout.create_cell("RAIL")
    for layer in deck.metals[:2]:
        top.shapes(layout.layer(*layer)).insert(kdb.DBox(0, 0, 10, 0.5))
    cut = kdb.DBox(8.4, 0.2, 8.5, 0.3)
    top.shapes(layout.layer(*deck.vias[0])).insert(cut)
    label = kdb.DText("VSS", 1, 0.25)
    top.shapes(layout.layer(*deck.metal_labels[0])).insert(label)
    path = str(tmp_path / "rail.gds")
    layout.write(path)
    return path


def _solve(path: str, deck_name: str) -> dict:
    case = {
        "net": "VSS",
        "ports": [{"name": "pad", "layer": "metal0", "edge": "left"}],
        "loads": [
            {
                "name": "load",
                "layer": "metal0",
                "box": _LOAD_BOX,
                "current_into_net_a": 1.0,
            }
        ],
    }
    report = run_extract(
        path, deck_name, parasitics=True, load_solve=case, no_netlist=True
    )
    return report["load_solve"]


@pytest.mark.parametrize("deck_name", ["sky130", "gf180mcu", "sg13g2", "asap7"])
def test_load_solve_matches_the_port_pair_on_each_deck(tmp_path, deck_name):
    path = _stack(tmp_path, deck_name)
    measured = run_extract(
        path,
        deck_name,
        parasitics=True,
        resistance_graph=True,
        resistance_ports=[
            "name=pad,net=VSS,layer=metal0,edge=left",
            f"name=load,net=VSS,layer=metal0,box={':'.join(map(str, _LOAD_BOX))}",
        ],
        no_netlist=True,
    )
    (net,) = measured["parasitics"]["nets"]
    pair = net["resistance_graph"]["pair_resistance_ohm"][0][1]
    block = _solve(path, deck_name)

    assert block["status"] == "ok", block["diagnostics"]
    assert block["terminals"][0]["voltage_v"] == pytest.approx(pair, rel=1e-9)
    # The strap and its via are part of the network: more than the lone rail.
    assert block["edges"] > 4


def test_a_via_with_no_deck_resistance_is_unsupported_not_zero_volts(tmp_path):
    block = _solve(_stack(tmp_path, "sg13cmos5l"), "sg13cmos5l")

    assert block["status"] == "unsupported"
    assert [d["code"] for d in block["diagnostics"]] == ["via_resistance_unknown"]
    (load,) = block["terminals"]
    assert (load["status"], load["voltage_v"]) == ("not_solved", None)
    assert block["conservation"] is None
