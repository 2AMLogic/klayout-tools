"""Element names the ``X``-card conversion emits (issue #11888).

An instance named ``X`` plus only the target's element letter (``XR``, ``XM``,
``XC``, ``XQ``, ``XD``) must not convert to a card starting with that bare
letter: KLayout's reader takes the first node for the name and drops the
terminal, so differently wired netlists could report ``match``.
"""

from __future__ import annotations

import json
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.lvs import run_lvs
from klayout_tools.netlist_normalize import convert_reference_netlist

_RES = "ppolyf_u_1k_6p0 r_width=4u r_length=4u"
_MOS = "nfet_03v3 W=1u L=0.4u"
_CAP = "cap_mim_2f0fF c_length=20u c_width=20u"

# letter, deck, the call after its nodes, nodes
_PREFIXES = [
    ("R", "gf180mcu", _RES, ["n1", "n2", "n3"]),
    ("M", "gf180mcu", _MOS, ["n1", "n2", "n3", "n4"]),
    ("C", "gf180mcu", _CAP, ["n1", "n2"]),
    ("Q", "sky130", "sky130_fd_pr__pnp_05v5_W0p68L0p68", ["n1", "n2", "n3"]),
    ("D", "sky130", "sky130_fd_pr__diode_pd2nw_05v5 area=1p pj=4u", ["n1", "n2"]),
]


def _read_devices(tmp_path: Path, text: str) -> list[tuple[str, set[str]]]:
    """``(name, connected nets)`` of each device KLayout reads from ``text``."""
    path = tmp_path / "converted.spice"
    path.write_text(text)
    netlist = kdb.Netlist()
    netlist.read(str(path), kdb.NetlistSpiceReader())
    devices = []
    for circuit in netlist.each_circuit():
        for device in circuit.each_device():
            nets = [
                device.net_for_terminal(terminal.id())
                for terminal in device.device_class().terminal_definitions()
            ]
            devices.append((device.name, {net.name.lower() for net in nets if net}))
    return devices


def _top(*cards: str) -> str:
    return "\n".join([".subckt TOP n1 n2 n3 n4", *cards, ".ends"]) + "\n"


@pytest.mark.parametrize("spelling", ["XU", "xl", "Xl", "xU"])
@pytest.mark.parametrize(
    ("letter", "deck", "call", "nodes"), _PREFIXES, ids=[p[0] for p in _PREFIXES]
)
def test_an_instance_named_by_the_element_letter_keeps_every_terminal(
    tmp_path, letter, deck, call, nodes, spelling
):
    # "U"/"l" in the spelling stand for the upper/lower-cased element letter.
    name = spelling[0] + (letter if spelling[1] == "U" else letter.lower())
    text = convert_reference_netlist(
        _top(f"{name} {' '.join(nodes)} {call}"), deck=deck
    ).text

    element, *rest = text.splitlines()[1].split()
    assert element[0].upper() == letter and len(element) > 1
    assert rest[: len(nodes)] == nodes
    ((read_name, nets),) = _read_devices(tmp_path, text)
    assert read_name.upper() == name.upper()
    assert nets == set(nodes)


def test_letter_only_name_stays_distinct_from_its_neighbours(tmp_path):
    names = ("XR", "XR0", "XR1", "XRR")
    cards = [f"{name} n1 n2 n3 {_RES}" for name in names]
    text = convert_reference_netlist(_top(*cards), deck="gf180mcu").text

    devices = _read_devices(tmp_path, text)
    assert len({name for name, _ in devices}) == 4
    assert [nets for _, nets in devices] == [{"n1", "n2", "n3"}] * 4


@pytest.mark.parametrize(
    ("name", "letter", "call", "nodes", "emitted"),
    [
        ("XM1", "M", _MOS, "d g s b", "M1"),
        ("X5", "M", _MOS, "d g s b", "M5"),
        ("XR1", "R", _RES, "a b c", "R1"),
        ("X5", "R", _RES, "a b c", "R5"),
        ("Xload", "C", _CAP, "a b", "Cload"),
    ],
)
def test_ordinary_names_keep_their_mapping(name, letter, call, nodes, emitted):
    text = convert_reference_netlist(f"{name} {nodes} {call}\n", deck="gf180mcu").text
    assert text.split()[0] == emitted


@pytest.mark.parametrize(
    ("kind", "name", "nodes"),
    [("inductor", "XL", "a b c"), ("varactor", "XC", "a b c d")],
)
def test_subckt_call_kinds_keep_their_x_card(kind, name, nodes):
    text = convert_reference_netlist(
        f"{name} {nodes} mydev\n",
        device_map={"mydev": {"kind": kind, "class": "MYCLASS"}},
    ).text
    assert text == f"{name} {nodes} MYCLASS\n"


def test_valueless_plain_c_card_named_cc_still_has_a_name():
    # The plain-card route (#4729) reuses the X-call conversion as ``XC``.
    text = convert_reference_netlist(f"CC a b {_CAP}\n", deck="gf180mcu").text
    assert text.split()[:3] == ["CXC", "a", "b"]


def _lvs(tmp_path: Path, layout_cards: list[str], reference_cards: list[str]) -> dict:
    request = {}
    for side, cards in (("layout", layout_cards), ("reference", reference_cards)):
        path = tmp_path / f"{side}.spice"
        path.write_text(
            "\n".join([".subckt TOP D G S OUT vsubs", *cards, ".ends"]) + "\n"
        )
        request[side] = {
            "netlist": str(path),
            "top": "TOP",
            "form": "subckt-call",
            "deck": "gf180mcu",
        }
    return run_lvs(json.dumps(request))


@pytest.mark.parametrize("name", ["XR", "xr", "XR0"])
def test_lvs_compares_the_first_resistor_terminal(tmp_path, name):
    mos = f"XM0 D G S vsubs {_MOS}"
    on_g = [mos, f"{name} G OUT vsubs {_RES}"]
    on_d = [mos, f"{name} D OUT vsubs {_RES}"]

    assert _lvs(tmp_path, on_g, on_d)["status"] == "mismatch"
    equal = _lvs(tmp_path, on_g, on_g)
    assert equal["status"] == "match", equal["mismatches"]


def test_lvs_reads_letter_only_mos_and_capacitor_names(tmp_path):
    cards = [f"XM D G S vsubs {_MOS}", f"XC G OUT {_CAP}"]
    report = _lvs(tmp_path, cards, cards)
    assert report["status"] == "match", report["mismatches"]
