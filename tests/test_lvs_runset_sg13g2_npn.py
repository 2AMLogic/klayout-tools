"""Issue #11558: an IHP NPN call is written ``nx=<Nx> m=<m>``, the form the
pinned ``sg13g2.lvs`` reader and its extractor agree on, not the xschem
symbol's ``lvs_format`` (``m=@Nx``).

The pinned ``custom_bjt_extractor.lvs`` sets ``Nx`` to a device's emitter
count and ``m`` to ``1``, and ``CustomBJT4`` compares both. Written the
symbol's way, a card read ``Nx=1, m=<count>`` and a multi-emitter device
never paired, and the call's own ``m`` was dropped. Split from
``tests/test_lvs_runset_reference.py`` and
``tests/test_lvs_runset_sg13g2_cards.py`` (file-size ratchet), whose rigs it
reuses: the card cases are hermetic; the multi-emitter ones run the pinned
runset on the PDK's own ``bjt_devices/npn_adv`` unit control, which carries
``Nx`` 2 to 10 over all three NPN models, and skip without the standalone
``klayout`` binary or the pinned IHP install.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

import lvs_tmp_repo
import test_lvs_klayout_runset as base
import test_lvs_runset_reference as hermetic
import test_lvs_runset_sg13g2_cards as sg

fake_klayout = base.fake_klayout  # pytest collects the fixture by module-level name
tmp_path = lvs_tmp_repo.tmp_path  # pytest collects the fixture by module-level name
pdk_lvs = sg.pdk_lvs  # likewise: the pinned ihp-sg13g2 install, or a skip

_pinned = pytest.mark.skipif(
    shutil.which("klayout") is None, reason="klayout binary absent"
)

#: ``(model, the card's fixed ``le``/``we``, the call's ``El`` if it has one)``.
_MODELS = (
    ("npn13G2", "le=900n we=70n", ""),
    ("npn13G2l", "le=1u we=70n", " El=1"),
    ("npn13G2v", "le=2u we=120n", " El=2"),
)

#: What the call states -> what the card writes: neither, ``Nx > 1``, ``m > 1``
#: and both together, each as itself.
_FORMS = (
    ("", "nx=1 m=1"),
    (" Nx=8", "nx=8 m=1"),
    (" m=4", "nx=1 m=4"),
    (" Nx=8 m=4", "nx=8 m=4"),
)

_CARDS = [
    pytest.param(
        f"XQ1 c b e s {model}{el}{given}",
        f"QXQ1 c b e s {model} {geometry} {written}",
        id=f"{model}-{written.replace(' ', '-')}",
    )
    for model, geometry, el in _MODELS
    for given, written in _FORMS
]


@pytest.mark.parametrize("deck", [None, "sg13g2"])
@pytest.mark.parametrize(("call", "card"), _CARDS)
def test_npn_call_states_nx_and_m_as_the_call_gives_them(tmp_path, call, card, deck):
    # Before #11558 the card was the symbols' ``lvs_format``, ``m=<Nx>`` and no
    # ``nx``: ``Nx=8`` read as ``m=8`` and every ``m=4`` form read ``m=1``.
    converted = hermetic._sg13g2_text(tmp_path, hermetic._schem(call), deck=deck)
    assert card in converted.splitlines()
    assert not [x for x in converted.splitlines() if x[:1] in "Xx" and "npn" in x]


#: Two multi-emitter controls of ``bjt_devices/npn_adv``, verbatim from its CDL.
_Q5 = "Q5 C5 B5 E5 sub! npn13G2  le=900.0n we=70.00n  Nx=8 m=1"
_Q9 = "Q9 C9 B9 E9 sub! npn13G2v le=1.0u we=120.00n Nx=2 m=2"


def _multi_emitter_control(pdk_lvs: Path, tmp_path: Path) -> tuple[str, str]:
    """The PDK's ``bjt_devices/npn_adv`` layout and CDL: six multi-emitter
    devices (``Nx`` 2 to 10, ``m=1``) over all three NPN models, two
    single-emitter parallel ones (``Nx=1``, ``m=2``/``4``) and two of both."""
    if not (
        pdk_lvs / "testing/testcases/unit/bjt_devices/layout/npn_adv.gds"
    ).is_file():
        pytest.skip("ihp-sg13g2 install lacks the bjt_devices/npn_adv unit control")
    return sg._unit_control(pdk_lvs, tmp_path, "bjt_devices", "npn_adv")


def _device_findings(report: dict) -> list[dict]:
    return [
        m
        for m in report["mismatches"]
        if m["category"] in ("device.unmatched", "device.property")
    ]


@_pinned
def test_multi_emitter_calls_agree_with_their_native_q_control(pdk_lvs, tmp_path):
    gds, cdl = _multi_emitter_control(pdk_lvs, tmp_path)
    native = sg._lvs(pdk_lvs, tmp_path, gds, cdl)
    assert native["counts"]["devices"] == {"layout": 10, "reference": 10, "matched": 10}
    calls = sg._as_calls(cdl)
    assert "XQ5 C5 B5 E5 sub! npn13G2 Nx=8 m=1" in calls.splitlines()
    assert "XQ9 C9 B9 E9 sub! npn13G2v Nx=2 El=1 m=2" in calls.splitlines()
    # The extractor sets ``Nx`` to the emitter count and ``m`` to 1. Written
    # the symbols' way (``m=<Nx>``, no ``nx``) each of the ten had the two
    # swapped or the control's ``m`` lost, and none paired.
    report = sg._lvs(pdk_lvs, tmp_path, gds, calls, form="subckt-call")
    assert report["device_census"]["reference"] == native["device_census"]["reference"]
    assert report["counts"] == native["counts"]
    assert report["category_counts"] == native["category_counts"]
    assert not _device_findings(report)
    assert not sg._unresolved(report)


@_pinned
def test_multi_emitter_call_pairs_with_its_layout_device(pdk_lvs, tmp_path):
    # The symbol's simulation form, ``Nx=8`` and no ``m``: one card swapped,
    # the other nine native. It read ``Nx=1, m=8`` before #11558 and the
    # device had no counterpart.
    gds, cdl = _multi_emitter_control(pdk_lvs, tmp_path)
    swapped = cdl.replace(_Q5, "XQ5 C5 B5 E5 sub! npn13G2 Nx=8")
    assert swapped != cdl
    report = sg._lvs(pdk_lvs, tmp_path, gds, swapped, form="subckt-call")
    assert report["counts"]["devices"] == {"layout": 10, "reference": 10, "matched": 10}
    assert not _device_findings(report)


@_pinned
@pytest.mark.parametrize(
    ("native", "card", "reference_device"),
    [
        (_Q5, "XQ5 C5 B5 E5 sub! npn13G2 Nx=3", "XQ5"),
        (_Q5, "Q5 C5 B5 E5 sub! npn13G2 le=900n we=70n m=8", "5"),
        (_Q9, "XQ9 C9 B9 E9 sub! npn13G2v Nx=2 El=1", "XQ9"),
    ],
    ids=["wrong_nx", "symbols_lvs_format", "dropped_m"],
)
def test_a_wrong_nx_or_m_on_a_multi_emitter_card_reads_as_a_mismatch(
    pdk_lvs, tmp_path, native, card, reference_device
):
    # ``Nx`` (the emitter count) and ``m`` are both compared. A card that
    # states the wrong ``Nx``, the pinned symbol's own ``lvs_format`` for this
    # device (it reads ``Nx=1, m=8``), or one that leaves the control's
    # ``m=2`` to its default pairs with nothing, while the nine native
    # siblings still do.
    gds, cdl = _multi_emitter_control(pdk_lvs, tmp_path)
    swapped = cdl.replace(native, card)
    assert swapped != cdl
    report = sg._lvs(pdk_lvs, tmp_path, gds, swapped, form="subckt-call")
    assert report["counts"]["devices"] == {"layout": 10, "reference": 10, "matched": 9}
    found = _device_findings(report)
    assert [(m["category"], m["side"]) for m in found] == [
        ("device.unmatched", "layout"),
        ("device.unmatched", "reference"),
    ]
    assert found[1]["device"]["reference"] == reference_device
    assert report["status"] == "mismatch"
