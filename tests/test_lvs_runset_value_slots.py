"""Issue #12562: the value slot of converted ``R``/``C`` cards per runset, and
the reader ``klt lvs`` re-reads a sky130 reference with.

Hermetic: the cards are checked as text, the reader on the pip ``klayout.db``
API, and the report through the fake-klayout rig of
``test_lvs_klayout_runset``. The real ``sky130.lvs`` and ``gf180mcu.lvs`` runs
are in ``tests/test_lvs_runset_value_slots_pdk.py``.
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

import lvs_tmp_repo
import test_lvs_klayout_runset as base
from klayout_tools import lvs_runset_census, runset_launch
from klayout_tools.lvs import _unresolved_reference_subckt_calls, run_lvs
from klayout_tools.lvs_runset_reference import (
    _unresolved_reference_calls,
    convert_reference,
    reference_spice_reader,
)
from klayout_tools.lvs_runset_value_slots import (
    SKY130_SUPPLIED_VALUES,
    is_sky130_runset,
    sky130_spice_reader,
)

fake_klayout = base.fake_klayout  # pytest collects the fixture by module-level name
_request = base._request
_unresolved = base._unresolved
tmp_path = lvs_tmp_repo.tmp_path  # pytest collects the fixture by module-level name

GENERIC = "sky130_fd_pr__res_generic_po"
XHIGH = "sky130_fd_pr__res_xhigh_po_1p41"
MIM = "sky130_fd_pr__model__cap_mim"
SKY130_MAP = {
    GENERIC: {"kind": "resistor", "class": GENERIC},
    XHIGH: {"kind": "resistor", "class": XHIGH, "width_um": 1.41},
    "sky130_fd_pr__cap_mim_m3_1": {"kind": "capacitor", "class": MIM},
}
SKY130_SOURCE = f"""\
.subckt T a b c d sub
XR1 a b {GENERIC} L=10.8 W=2
XR2 c d sub {XHIGH} L=10
XR3 c d 0 {XHIGH} L=10
R4 c d 0 {XHIGH} L=10u W=1.41u
XC1 a b sky130_fd_pr__cap_mim_m3_1 W=10 L=5
.ends
"""
IHP_SOURCE = """\
.subckt T a b sub
XR1 a b sub rppd w=0.5u l=2u m=1 b=0
XR2 a b sub rsil w=0.5u l=2u m=1 b=0
XC1 a b cap_cmim w=7u l=7u m=1
R9 a b 0 rppd w=0.5u l=2u
.ends
"""
#: deck file name -> (reference.deck, device_map, source, the staged cards).
#: Every row but ``sky130.lvs`` is what ``main`` wrote before this issue.
STAGED = {
    "sky130.lvs": (
        "sky130",
        SKY130_MAP,
        SKY130_SOURCE,
        [
            f"R1 a b {GENERIC} L=10.8U W=2U",
            f"R2 c d sub {XHIGH} L=10U W=1.41U",
            f"R3 c d 0 {XHIGH} L=10U W=1.41U",
            f"R4 c d 0 {XHIGH} L=10u W=1.41u",
            f"C1 b a {MIM} A=50P P=30U",
        ],
    ),
    "gf180mcu.lvs": (
        "gf180mcu",
        None,
        ".subckt T a b sub\n"
        "XR1 a b sub ppolyf_u r_width=1u r_length=10u\n"
        "XR2 a b 0 ppolyf_u r_width=1u r_length=10u\n"
        "XC1 a b cap_mim_2f0fF c_width=10u c_length=5u\n"
        ".ends\n",
        [
            "R1 a b sub 0 ppolyf_u L=10U W=1U",
            "R2 a b 0 0 ppolyf_u L=10U W=1U",
            "C1 a b cap_mim_2f0_m4m5_noshield A=50P P=30U",
        ],
    ),
    "pdk.lvs": (
        "sky130",
        SKY130_MAP,
        SKY130_SOURCE,
        [
            f"R1 a b 0 {GENERIC} L=10.8U W=2U",
            f"R2 c d sub 0 {XHIGH} L=10U W=1.41U",
            f"R3 c d 0 0 {XHIGH} L=10U W=1.41U",
            f"R4 c d 0 {XHIGH} L=10u W=1.41u",
            f"C1 b a {MIM} A=50P P=30U",
        ],
    ),
    "sg13g2.lvs": (
        "sg13g2",
        None,
        IHP_SOURCE,
        [
            "RXR1 a b sub rppd w=0.5u l=2u m=1 b=0",
            "RXR2 a b sub rsil w=0.5u l=2u m=1 b=0",
            "CXC1 a b cap_cmim w=7u l=7u m=1",
            "R9 a b 0 rppd w=0.5u l=2u",
        ],
    ),
    "sg13cmos5l.lvs": (
        "sg13cmos5l",
        None,
        IHP_SOURCE,
        [
            "RXR1 a b sub rppd w=0.5u l=2u m=1 b=0",
            "RXR2 a b sub rsil w=0.5u l=2u m=1 b=0",
            "CXC1 a b cap_cmim w=7u l=7u m=1",
            "R9 a b 0 rppd w=0.5u l=2u",
        ],
    ),
}


def _deck(tmp_path, name="sky130.lvs") -> str:
    deck = tmp_path / name
    deck.write_text("# runset\n")
    return str(deck)


def _staged(tmp_path, text: str, name="reference_converted.sp") -> str:
    path = tmp_path / name
    path.write_text(text)
    return str(path)


@pytest.mark.parametrize("deck_name", sorted(STAGED))
def test_staged_cards_per_runset(tmp_path, deck_name):
    deck, device_map, source, expected = STAGED[deck_name]
    (tmp_path / "ref.sp").write_text(source)
    reference = {
        "netlist": str(tmp_path / "ref.sp"),
        "form": "subckt-call",
        "deck": deck,
    }
    if device_map:
        reference["device_map"] = device_map
    request = {"layout": {"file": "l.gds"}, "reference": reference}
    staged = convert_reference(
        str(tmp_path / "ref.sp"), request, str(tmp_path), _deck(tmp_path, deck_name)
    )
    with open(staged) as handle:
        cards = [line for line in handle.read().splitlines() if line[:1] in "RC"]
    assert cards == expected


def test_only_the_sky130_runset_is_recognised_by_its_file_name():
    assert is_sky130_runset("/pdk/sky130A/libs.tech/klayout/lvs/sky130.lvs")
    for other in ("gf180mcu.lvs", "sg13g2.lvs", "sky130.lylvs", "my_sky130.lvs"):
        assert not is_sky130_runset(f"/pdk/{other}")


# --- The reader the census and the unresolved-call scan share -------------

#: What ``klt lvs`` stages for ``sky130.lvs``, plus a call nothing defines.
VALUELESS = f"""\
.subckt TOP a b c d sub
R1 a b {GENERIC} L=10.8U W=2U
R2 c d sub {XHIGH} L=10U W=1.41U
R3 c d 0 {XHIGH} L=10U W=1.41U
C1 b a {MIM} A=50P P=30U
XU9 a b no_such_block
.ends
"""


def _terminals(netlist) -> dict[str, tuple[str, list[str]]]:
    """Card name -> ``(class, [net per terminal])`` of the top circuit. The
    reader names a device by its card without the element letter, so the
    letter is put back to keep ``R1`` and ``C1`` apart."""
    (top,) = netlist.top_circuits()
    found = {}
    for device in top.each_device():
        device_class = device.device_class()
        letter = "C" if "CAP" in device_class.name else "R"
        found[letter + device.name] = (
            device_class.name,
            [
                device.net_for_terminal(terminal.id()).name
                for terminal in device_class.terminal_definitions()
            ],
        )
    return found


def test_sky130_reader_reads_the_staged_cards_as_the_runset_does(tmp_path):
    netlist = kdb.Netlist()
    netlist.read(_staged(tmp_path, VALUELESS), reference_spice_reader(_deck(tmp_path)))
    assert _terminals(netlist) == {
        "R1": (GENERIC.upper(), ["A", "B"]),
        "R2": (XHIGH.upper(), ["C", "D", "SUB"]),
        "R3": (XHIGH.upper(), ["C", "D", "0"]),
        "C1": (MIM.upper(), ["B", "A"]),
    }


def test_sky130_reader_takes_a_token_before_the_model_as_a_net(tmp_path):
    """The defect of issue #12562, seen through the runset's eyes: with the
    value supplied, the old card's ``0`` is a third net."""
    text = f".subckt TOP a b\nR1 a b 0 {GENERIC} L=10.8U W=2U\n.ends\n"
    netlist = kdb.Netlist()
    netlist.read(_staged(tmp_path, text), sky130_spice_reader())
    assert _terminals(netlist) == {"R1": (GENERIC.upper(), ["A", "B", "0"])}
    assert SKY130_SUPPLIED_VALUES == {"C": " C=2e-16", "R": " R=0", "L": " L=0"}


def test_unresolved_call_is_reported_beside_valueless_sky130_cards(tmp_path):
    path, deck = _staged(tmp_path, VALUELESS), _deck(tmp_path)
    found = _unresolved_reference_calls(
        path, "TOP", {}, deck, _unresolved_reference_subckt_calls
    )
    assert [
        (m["instance"]["reference"], m["subcircuit"]["reference"]) for m in found
    ] == [("U9", "NO_SUCH_BLOCK")]
    assert json.dumps(found)  # JSON contract: a plain, serialisable finding list


def test_source_census_counts_valueless_sky130_cards(tmp_path):
    path, deck = _staged(tmp_path, VALUELESS), _deck(tmp_path)
    assert lvs_runset_census._reference_source_census(path, deck) == {
        MIM.upper(): 1,
        GENERIC.upper(): 1,
        XHIGH.upper(): 2,
    }


@pytest.mark.parametrize("native_first", [False, True])
def test_a_native_grounded_bulk_card_reads_beside_a_converted_one(
    tmp_path, native_first
):
    cards = [
        f"R1 a b sub {XHIGH} L=10U W=1.41U",
        f"R2 c d 0 {XHIGH} L=10u W=1.41u",
    ]
    if native_first:
        cards.reverse()
    text = ".subckt TOP a b c d sub\n" + "\n".join(cards) + "\n.ends\n"
    path, deck = _staged(tmp_path, text), _deck(tmp_path)
    assert lvs_runset_census._reference_source_census(path, deck) == {XHIGH.upper(): 2}


def test_valueless_bulk_capacitor_and_inductor_cards_are_counted(tmp_path):
    vpp = "sky130_fd_pr__cap_vpp_11p5x11p7_m1m2m3m4_shieldl1m5"
    text = f".subckt TOP a b sub\nC1 a b sub {vpp}\nL1 a b sky130_fd_pr__ind\n.ends\n"
    path, deck = _staged(tmp_path, text), _deck(tmp_path)
    assert lvs_runset_census._reference_source_census(path, deck) == {
        vpp.upper(): 1,
        "SKY130_FD_PR__IND": 1,
    }


def test_a_four_net_card_fails_closed_as_the_runsets_reader_refuses_it(tmp_path):
    """KLayout 0.30.12's stock parse refuses four nets before the model even
    with the value supplied, so the runset cannot read the card either."""
    vpp = "sky130_fd_pr__cap_vpp_11p5x11p7_m1m2m3m4_shieldl1m5"
    path = _staged(tmp_path, f".subckt TOP a b c d\nC1 a b c d {vpp}\n.ends\n")
    deck = _deck(tmp_path)
    with pytest.raises(RuntimeError, match="find a value"):
        kdb.Netlist().read(path, reference_spice_reader(deck))
    assert lvs_runset_census._reference_source_census(path, deck) is None


def test_a_card_nothing_can_read_still_fails_closed(tmp_path):
    # One net and no model: no supplied value makes this a device.
    path = _staged(tmp_path, ".subckt TOP a\nR1 a\nXU9 a a no_such_block\n.ends\n")
    deck = _deck(tmp_path)
    assert lvs_runset_census._reference_source_census(path, deck) is None
    assert (
        _unresolved_reference_calls(
            path, "TOP", {}, deck, _unresolved_reference_subckt_calls
        )
        == []
    )


def test_other_runsets_keep_the_plain_reader(tmp_path):
    path = _staged(tmp_path, VALUELESS)
    for name in ("gf180mcu.lvs", "pdk.lvs"):
        deck = _deck(tmp_path, name)
        with pytest.raises(RuntimeError, match="find a value"):
            kdb.Netlist().read(path, reference_spice_reader(deck))
        assert lvs_runset_census._reference_source_census(path, deck) is None


# --- The report ------------------------------------------------------------


def _sky130_report(tmp_path, fake_klayout, cards: str):
    request = json.loads(_request(tmp_path, 1))
    request["deck_file"] = _deck(tmp_path)
    (tmp_path / "ref.sp").write_text(
        f".subckt TOP\nM1 c b a d NMOS L=0.2u W=0.4u\n{cards}.ends\n"
    )
    request["reference"].update(
        form="subckt-call", deck="sky130", device_map=SKY130_MAP
    )
    # The fake runset reads the staged file as the real one's reader does.
    fake_klayout["netlist_options"]["reference_reader"] = sky130_spice_reader()
    seen = {}
    real = runset_launch.run_runset

    def spy(**kw):
        with open(kw["reference"]) as handle:
            seen["text"] = handle.read()
        return real(**kw)

    runset_launch.run_runset = spy
    try:
        report = run_lvs(json.dumps(request))
    finally:
        runset_launch.run_runset = real
    return report, seen["text"].splitlines()


@pytest.mark.parametrize(
    ("call", "card", "device_class"),
    [
        (
            f"XR1 a b {GENERIC} L=10.8 W=2",
            f"R1 a b {GENERIC} L=10.8U W=2U",
            GENERIC,
        ),
        (
            "XC1 a b sky130_fd_pr__cap_mim_m3_1 W=10 L=5",
            f"C1 b a {MIM} A=50P P=30U",
            MIM,
        ),
    ],
    ids=["generic-po-resistor", "mim-capacitor"],
)
def test_report_keeps_the_unresolved_call_and_the_source_census(
    tmp_path, fake_klayout, call, card, device_class
):
    report, staged = _sky130_report(
        tmp_path, fake_klayout, f"{call}\nXU9 a b no_such_block\n"
    )
    assert card in staged
    found = _unresolved(report)
    assert [m["subcircuit"]["reference"] for m in found] == ["NO_SUCH_BLOCK"]
    assert report["status"] == "mismatch"
    census = report["device_census"]
    assert census["reference_source"] == {"NMOS": 1, device_class.upper(): 1}
    assert census["reference_source_subcircuits"] == {}


def test_report_source_census_counts_each_converted_class(tmp_path, fake_klayout):
    report, staged = _sky130_report(
        tmp_path,
        fake_klayout,
        f"XR1 a b {GENERIC} L=10.8 W=2\n"
        f"XR2 a b d {XHIGH} L=10\n"
        f"XR3 a b 0 {XHIGH} L=10\n"
        "XC1 a b sky130_fd_pr__cap_mim_m3_1 W=10 L=5\n",
    )
    assert f"R3 a b 0 {XHIGH} L=10U W=1.41U" in staged
    assert not _unresolved(report)
    assert report["device_census"]["reference_source"] == {
        "NMOS": 1,
        MIM.upper(): 1,
        GENERIC.upper(): 1,
        XHIGH.upper(): 2,
    }
