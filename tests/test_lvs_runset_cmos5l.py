"""Issue #9437: ``sg13cmos5l.lvs`` takes the IHP native-card conversion
``sg13g2.lvs`` takes, and the lateral ``pnpMPA`` becomes a ``Q`` card.

The native-card path used to be keyed on the ``sg13g2.lvs`` file name alone,
although the sibling runset reads through the same ``custom_reader.lvs``:
under it an xschem MOS call landed under generic ``nfet``/``pfet``, a poly
resistor kept the positional ``0`` the reader misreads, and a ``pnpMPA`` call
vanished with no finding. Hermetic (stub runset files, the fake-klayout rig
of ``test_lvs_klayout_runset``); the pinned-runset coverage is in
``tests/test_lvs_runset_cmos5l_cards.py``."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import lvs_tmp_repo
import test_lvs_klayout_runset as base
import test_lvs_runset_reference as ref
from klayout_tools.lvs import rerun_lvs_report, run_lvs
from klayout_tools.lvs_runset_passthrough import passthrough_rerun_excludes
from klayout_tools.lvs_runset_reference import (
    convert_reference,
    is_sg13g2_runset,
)

fake_klayout = base.fake_klayout  # pytest collects the fixture by module-level name
_unresolved = base._unresolved
tmp_path = lvs_tmp_repo.tmp_path  # pytest collects the fixture by module-level name

_IHP_RUNSETS = ("sg13g2.lvs", "sg13cmos5l.lvs")

_PNP_CALL = "XQ1 c b e pnpMPA a={ 1u * 2u } p={ ( 1u + 2u ) * 2 } m=1"
_PNP_CARD = "QXQ1 c b e pnpMPA a=2e-12 p=6e-06 m=1"

_FAMILIES = [
    (
        "XM1 d g s b sg13_hv_pmos w=10u l=1u ng=1 m=1",
        "MXM1 d g s b sg13_hv_pmos w=10u l=1u ng=1 m=1",
    ),
    (
        "XM2 d g s b sg13_hv_nmos w=1u l=0.45u ng=2 m=3",
        "MXM2 d g s b sg13_hv_nmos w=1u l=0.45u ng=2 m=3",
    ),
    (
        "XR1 a b sub! rppd w=2u l=85.1u m=1 b=0",
        "RXR1 a b sub! rppd w=2u l=85.1u m=1 b=0",
    ),
    (_PNP_CALL, _PNP_CARD),
]


@pytest.mark.parametrize(
    ("runset", "expected"),
    [(name, True) for name in _IHP_RUNSETS]
    + [(name, False) for name in ("pdk.lvs", "sky130.lvs", "gf180mcu.lvs")],
)
def test_both_ihp_runsets_are_the_native_runset(tmp_path, runset, expected):
    assert is_sg13g2_runset(str(tmp_path / runset)) is expected


def _native_text(tmp_path, runset: str, text: str, **reference_options) -> str:
    """The converted reference under a stub ``runset`` (IHP native decks
    declare no ``DEVICE_LIST``)."""
    source = tmp_path / "ref.sp"
    source.write_text(text)
    deck = tmp_path / runset
    deck.write_text("# IHP native runset\n")
    request = {
        "reference": {"form": "subckt-call", "top": "SCHEM", **reference_options},
        "layout": {"top": "LAYOUT"},
    }
    return Path(
        convert_reference(str(source), request, str(tmp_path), str(deck))
    ).read_text()


@pytest.mark.parametrize("runset", _IHP_RUNSETS)
@pytest.mark.parametrize("deck", [None, "sg13g2", "sg13cmos5l"])
@pytest.mark.parametrize(
    ("call", "card"), _FAMILIES, ids=["mos_p", "mos_n", "rppd", "pnp"]
)
def test_calls_become_the_native_cards_under_either_runset(
    tmp_path, runset, deck, call, card
):
    converted = _native_text(
        tmp_path, runset, f".subckt SCHEM\n{call}\n.ends SCHEM\n", deck=deck
    ).splitlines()
    assert card in converted
    assert not [x for x in converted if x[:1] in "Xx"]
    assert "nfet" not in " ".join(converted) and "pfet" not in " ".join(converted)


@pytest.mark.parametrize("runset", _IHP_RUNSETS)
@pytest.mark.parametrize(
    ("call", "card"),
    [
        # The symbol's own ``lvs_format`` output (``ev7`` is ``%.7g``): plain
        # suffixed or exponent-form metres, ``m`` carried as written.
        (
            "XQ1 c b e pnpMPA a=2e-12 p=6e-06 m=1",
            "QXQ1 c b e pnpMPA a=2e-12 p=6e-06 m=1",
        ),
        ("XQ1 c b e pnpMPA a=2p p=6u", "QXQ1 c b e pnpMPA a=2e-12 p=6e-06 m=1"),
        (
            "XQ4 c b e pnpMPA a=40.2752p p=27.96u m=3",
            "QXQ4 c b e pnpMPA a=4.02752e-11 p=2.796e-05 m=3",
        ),
        # The symbol's template defaults (``w=0.7e-6 l=2.0e-6``), area and
        # perimeter derived as the reader derives them from ``w``/``l``.
        (
            "XQ2 c b e pnpMPA w=0.7e-6 l=2.0e-6 m=1",
            "QXQ2 c b e pnpMPA a=1.4e-12 p=5.4e-06 m=1",
        ),
        ("XQ3 c b e pnpMPA w=1u l=2u m=2", "QXQ3 c b e pnpMPA a=2e-12 p=6e-06 m=2"),
        # The simulation-form export: Tcl cannot evaluate SPICE suffixes, so
        # xschem keeps the symbol's brace expressions in the netlist.
        (_PNP_CALL, _PNP_CARD),
        (
            "XQ1 sub! PAD VDD pnpMPA a={ 1u * 2u } p={ ( 1u + 2u ) * 2 } m=1",
            "QXQ1 sub! PAD VDD pnpMPA a=2e-12 p=6e-06 m=1",
        ),
        (
            "XQ5 c b e pnpMPA a={we*le} p=2*(we+le) m=1 we=1u le=2u",
            "QXQ5 c b e pnpMPA a=2e-12 p=6e-06 m=1",
        ),
        (
            "XQ6 c b e pnpMPA\n+ PARAMS: a=2p p=6u m=1",
            "QXQ6 c b e pnpMPA a=2e-12 p=6e-06 m=1",
        ),
    ],
    ids=[
        "exponent",
        "suffix",
        "precision",
        "template_wl",
        "suffix_wl",
        "xschem_braces",
        "issue_reproducer",
        "sibling_params",
        "continued",
    ],
)
def test_pnpmpa_call_becomes_the_native_three_terminal_q_card(
    tmp_path, runset, call, card
):
    converted = _native_text(
        tmp_path, runset, f".subckt SCHEM\n{call}\n.ends SCHEM\n"
    ).splitlines()
    assert card in converted
    assert not [x for x in converted if x[:1] in "Xx"]


@pytest.mark.parametrize("runset", _IHP_RUNSETS)
@pytest.mark.parametrize(
    "call",
    [
        "XQ1 c b e s pnpMPA a=2p p=6u",  # four terminals: the PNP card has three
        "XQ1 c b pnpMPA a=2p p=6u",  # two terminals
        "XQ1 c b e pnpMPA a=2 p=6e-06",  # a bare literal is not assumed to be metres
        "XQ1 c b e pnpMPA a=2p p=6",  # ...nor the perimeter
        "XQ1 c b e pnpMPA a=2p",  # no perimeter, no w/l to derive it from
        "XQ1 c b e pnpMPA p=6u",  # no area
        "XQ1 c b e pnpMPA w=1u",  # w without l
        "XQ1 c b e pnpMPA l=2u",  # l without w
        "XQ1 c b e pnpMPA w=1 l=2u",  # bare w
        "XQ1 c b e pnpMPA a={wa*la} p=6u",  # an identifier the call does not define
        "XQ1 c b e pnpMPA a={1u/0} p=6u",  # division by zero
        "XQ1 c b e pnpMPA a={sqrt(2p)} p=6u",  # a function call
    ],
)
def test_unconvertible_pnpmpa_call_stays_a_call(tmp_path, runset, call):
    # Left exactly as written, for the unresolved-call scan to name (#7836's
    # "not guessed at" rule): the reader would otherwise pair it with zero
    # geometry, and a lost call is at least a finding.
    assert (
        call
        in _native_text(
            tmp_path, runset, f".subckt SCHEM\n{call}\n.ends SCHEM\n"
        ).splitlines()
    )


@pytest.mark.parametrize("runset", _IHP_RUNSETS)
def test_explicit_device_map_takes_precedence_over_the_pnp_card(tmp_path, runset):
    mapped = _native_text(
        tmp_path,
        runset,
        ".subckt SCHEM\nXQ1 c b e pnpMPA a=2p p=6u\n.ends SCHEM\n",
        device_map={"pnpMPA": {"kind": "bipolar", "class": "my_pnp"}},
    ).splitlines()
    elements = [line for line in mapped if not line.startswith(".")]
    assert "Q1 c b e my_pnp" in elements  # the generic binding's card, as for an npn
    assert not any("pnpMPA" in line for line in elements)


@pytest.mark.parametrize("runset", _IHP_RUNSETS)
def test_pnp_call_to_a_defined_child_circuit_keeps_its_hierarchy(tmp_path, runset):
    # A child circuit the reference *defines* under the primitive's name is
    # real hierarchy, not a device call, as for the SG13G2 bipolar (#7836).
    defined = _native_text(
        tmp_path,
        runset,
        ".subckt SCHEM\nXQ9 a b c pnpMPA a=2p p=6u\n.ends SCHEM\n"
        ".subckt pnpMPA a b c\n.ends pnpMPA\n",
    ).splitlines()
    assert "XQ9 a b c pnpMPA a=2p p=6u" in defined


def _native_request(tmp_path, runset: str, spice: str, **reference):
    request = ref._mim_request(tmp_path, form="subckt-call", **reference)
    (tmp_path / "ref.sp").write_text(spice)
    request["deck_file"] = str(tmp_path / runset)
    (tmp_path / runset).write_text("# IHP native runset\n")
    return request


def test_cmos5l_declared_class_does_not_exempt_a_lost_call(tmp_path, fake_klayout):
    # The runset's reader converts no ``X`` card. The fixture layout declares
    # ``NMOS`` and only it: under the old exemption both callees were let off
    # -- a class named on the layout side alone proved nothing about a
    # reference card, and the ``pnpMPA`` vanished with no finding.
    request = _native_request(
        tmp_path,
        "sg13cmos5l.lvs",
        ".subckt TOP\nXQ1 c b a d NMOS Nx=1\nXQ2 c b a d pnpMPA a=2 p=6e-06\n.ends\n",
    )
    report = run_lvs(json.dumps(request))
    found = _unresolved(report)
    assert sorted(
        (m["instance"]["reference"], m["subcircuit"]["reference"]) for m in found
    ) == [("Q1", "NMOS"), ("Q2", "PNPMPA")]
    assert all(m["severity"] == "error" for m in found)
    assert report["status"] == "mismatch"


def test_cmos5l_lost_pnp_call_stays_visible_beside_a_converted_one(
    tmp_path, fake_klayout
):
    request = _native_request(
        tmp_path,
        "sg13cmos5l.lvs",
        ".subckt TOP\nM1 c b a d NMOS L=0.2u W=0.4u\n"
        f"{_PNP_CALL}\nXlost c b a d pnpMPA a=2 p=6e-06\n.ends\n",
    )
    report, seen = ref._capture_reference(request)
    assert _PNP_CARD in seen["text"]
    assert [m["instance"]["reference"].upper() for m in _unresolved(report)] == ["LOST"]


@pytest.mark.parametrize("runset", _IHP_RUNSETS)
def test_reference_conversion_says_the_native_card_path_ran(
    tmp_path, fake_klayout, runset
):
    report = run_lvs(json.dumps(_native_request(tmp_path, runset, base.SPICE_ONE)))
    assert report["reference_conversion"] == {
        "form": "subckt-call",
        "deck": None,
        "device_map": None,
        "passthrough_callees": [],
        "passthrough_cards": 0,
        "native_cards": True,
    }


def test_reference_conversion_says_the_native_card_path_did_not_run(
    tmp_path, fake_klayout
):
    # A runset whose reader is not the IHP one takes the generic conversion.
    request = ref._mim_request(tmp_path, form="subckt-call", deck="sky130")
    (tmp_path / "ref.sp").write_text(base.SPICE_ONE)
    echo = run_lvs(json.dumps(request))["reference_conversion"]
    assert echo["native_cards"] is False
    assert echo["deck"] == "sky130"


def test_report_committed_without_the_native_card_flag_replays_without_drift(
    tmp_path, fake_klayout
):
    request = _native_request(
        tmp_path,
        "sg13cmos5l.lvs",
        ".subckt TOP\nM1 c b a d NMOS L=0.2u W=0.4u\n"
        f"{_PNP_CALL}\nXlost c b a d pnpMPA a=2 p=6e-06\n.ends\n",
    )
    report = run_lvs(json.dumps(request))
    assert report["reference_conversion"]["native_cards"] is True
    committed = json.loads(json.dumps(report))
    del committed["reference_conversion"]["native_cards"]
    assert ("reference_conversion", "native_cards") in passthrough_rerun_excludes(
        committed
    )
    path = tmp_path / "report.json"
    path.write_text(json.dumps(committed))
    result = rerun_lvs_report(str(path))
    assert result["status"] == "match", result
    assert not result.get("drift"), result
