"""Issue #9753: a reference that states one multiplied device as parallel unit
cards, through ``klt lvs --engine klayout-runset`` on the **pinned** IHP
``ihp-sg13g2`` runset and graded by ``klt signoff``'s source-class accounting.

The runset simplifies its reference by default, folding N parallel unit cards
into one device with a summed ``m``. The report's
``device_census.reference_source`` is read from the unsimplified source, so it
used to sit above ``device_census.reference`` by exactly the folded cards and
signoff refused a ``match`` as ``runset_unrecognised_device``. The control is
the PDK's own ``cap_devices/cap_cmim`` testcase (69 capacitors); the variant
spells its one ``m=2`` card as two ``m=1`` cards.

Issue #11149 adds the cards the deck merges at *any* size: two ``ptap1`` ties
of different height and two NMOS of different ``W``, drawn here because no
PDK testcase puts either pair in parallel. Everything skips cleanly when
the standalone ``klayout`` binary, the IHP install or the pinned runset is
absent -- the hermetic coverage of the census is in
``tests/test_lvs_runset_census.py``.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.lvs import run_lvs
from klayout_tools.signoff_runset import PINNED_RUNSETS, unrecognised_device_gaps

pytestmark = pytest.mark.skipif(
    shutil.which("klayout") is None, reason="klayout binary absent"
)

_IHP_HASH = next(h for h, e in PINNED_RUNSETS.items() if e.get("pdk") == "ihp-sg13g2")
_UNRESOLVED = "reference.unresolved_subckt_call"
_ONE_CARD = "C1 PLUS2 MINUS2 cap_cmim w=6.99u l=6.99u m=2"
_TWO_CARDS = (
    "C1a PLUS2 MINUS2 cap_cmim w=6.99u l=6.99u m=1\n"
    "C1b PLUS2 MINUS2 cap_cmim w=6.99u l=6.99u m=1"
)


@pytest.fixture(scope="module")
def pdk_lvs() -> Path:
    from klayout_tools import pdk
    from klayout_tools._provenance import sha256_file

    try:
        root = Path(pdk.find_pdk(variant="ihp-sg13g2")["assets"]["klayout"])
    except Exception:  # any resolution failure means "absent"
        pytest.skip("no ihp-sg13g2 PDK install")
    lvs = root / "tech" / "lvs"
    deck = lvs / "sg13g2.lvs"
    if not deck.is_file():
        pytest.skip("ihp-sg13g2 install lacks the sg13g2.lvs runset")
    if sha256_file(str(deck)) != _IHP_HASH.removeprefix("sha256:"):
        pytest.skip(f"installed sg13g2.lvs does not hash to the pin ({_IHP_HASH})")
    unit = lvs / "testing/testcases/unit/cap_devices"
    if not (unit / "layout/cap_cmim.gds").is_file():
        pytest.skip("ihp-sg13g2 install lacks the cap_devices/cap_cmim control")
    return lvs


def _control(pdk_lvs: Path) -> tuple[str, str]:
    """The control's layout path and CDL text, top ``cap_cmim`` on both."""
    unit = pdk_lvs / "testing/testcases/unit/cap_devices"
    cdl = (unit / "netlist/cap_cmim.cdl").read_text()
    assert _ONE_CARD in cdl, "the PDK control no longer states C1 as one m=2 card"
    return str(unit / "layout/cap_cmim.gds"), cdl


def _lvs(
    pdk_lvs: Path,
    tmp_path: Path,
    gds: str,
    spice: str,
    top: str = "cap_cmim",
    **deck_vars: str,
) -> dict:
    ref = tmp_path / f"ref_{abs(hash((spice, tuple(sorted(deck_vars.items())))))}.cdl"
    ref.write_text(spice)
    return run_lvs(
        json.dumps(
            {
                "engine": "klayout-runset",
                "deck_file": str(pdk_lvs / "sg13g2.lvs"),
                # The testcase layout carries no labels, so its 138 pins are
                # unmatched by construction; that is not what is under test.
                "deck_vars": {"ignore_top_ports_mismatch": "true", **deck_vars},
                "layout": {"file": gds, "top": top},
                "reference": {"netlist": str(ref), "top": top},
            }
        )
    )


def test_parallel_unit_cards_account_for_the_multiplied_device(pdk_lvs, tmp_path):
    gds, cdl = _control(pdk_lvs)
    shipped = _lvs(pdk_lvs, tmp_path, gds, cdl)
    split = _lvs(pdk_lvs, tmp_path, gds, cdl.replace(_ONE_CARD, _TWO_CARDS))

    for report in (shipped, split):
        census = report["device_census"]
        assert report["status"] == "match"
        assert census["layout"] == {"cap_cmim": 69}
        assert census["reference"] == {"CAP_CMIM": 69}
        # 70 cards before the fix for ``split``: the runset folded two of them.
        assert census["reference_source"] == {"CAP_CMIM": 69}
        assert unrecognised_device_gaps(report) == []


def test_unfolded_reference_keeps_one_count_per_card(pdk_lvs, tmp_path):
    """With ``no_simplify`` the runset leaves the unit cards separate, so the
    source accounting must not fold them either."""
    gds, cdl = _control(pdk_lvs)
    report = _lvs(
        pdk_lvs,
        tmp_path,
        gds,
        cdl.replace(_ONE_CARD, _TWO_CARDS),
        no_simplify="true",
    )
    census = report["device_census"]
    assert census["reference"] == {"CAP_CMIM": 70}
    assert census["reference_source"] == {"CAP_CMIM": 70}


def test_a_lost_card_is_still_named_beside_folded_unit_cards(pdk_lvs, tmp_path):
    """Folding must not hide a call the runset cannot convert: the one call
    below stays a call, so ``reference.unresolved_subckt_call`` names it and
    the verdict is a mismatch, whatever the folded census says."""
    gds, cdl = _control(pdk_lvs)
    lost = cdl.replace(_ONE_CARD, _TWO_CARDS).replace(
        ".ENDS", "XQ9 PLUS2 MINUS2 PLUS2 MINUS2 npn13G2v Nx=1\n.ENDS", 1
    )
    assert "XQ9" in lost
    report = _lvs(pdk_lvs, tmp_path, gds, lost)
    found = [m for m in report["mismatches"] if m["category"] == _UNRESOLVED]
    assert [m["instance"]["reference"] for m in found] == ["Q9"]
    assert report["status"] == "mismatch"
    assert report["device_census"]["reference_source"] == {"CAP_CMIM": 69}
    assert re.search(r"(?i)npn13G2v", found[0]["subcircuit"]["reference"])


_TAPS = "RPTAP1 a sub! ptap1 w=0.78u l=0.78u\nRPTAP2 a sub! ptap1 w=0.78u l=1.6u\n"
_MOS = (
    "M1 d g s sub! sg13_lv_nmos w=1u l=0.13u\nM2 s g d sub! sg13_lv_nmos w=2u l=0.13u\n"
)


def _parallel_pairs_gds(path: Path) -> str:
    """Two ``ptap1`` ties of different height strapped on Metal1, and two NMOS
    of equal ``L`` and different ``W`` in parallel (the second mirrored)."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("top")

    def box(layer, x0, y0, x1, y1):
        top.shapes(layout.layer(layer, 0)).insert(kdb.DBox(x0, y0, x1, y1))

    def text(layer, datatype, string, x, y):
        shapes = top.shapes(layout.layer(layer, datatype))
        shapes.insert(kdb.DText(string, x, y))

    def contact(x, y):
        box(6, x - 0.08, y - 0.08, x + 0.08, y + 0.08)

    for x, height in ((0.0, 0.78), (3.0, 1.6)):
        box(1, x, 0, x + 0.78, height)  # Activ
        box(14, x - 0.03, -0.03, x + 0.81, height + 0.03)  # pSD
        box(40, x, 0, x + 0.78, height)  # Substrate
        text(63, 0, "sub!", x + 0.39, 0.1)
        contact(x + 0.39, 0.39)
        box(8, x + 0.14, 0.14, x + 0.64, 0.64)
    box(8, 0.14, 0.14, 3.64, 0.64)
    text(8, 25, "a", 2.0, 0.39)

    for x, width, source_at in ((10.0, 1.0, 0.2), (12.0, 2.0, 0.8)):
        box(1, x, 0, x + 1.0, width)
        box(5, x + 0.435, -0.3, x + 0.565, 2.75)  # GatPoly
        box(5, x + 0.35, 2.45, x + 0.65, 2.75)
        contact(x + 0.5, 2.6)
        for cx in (x + 0.2, x + 0.8):
            contact(cx, 0.45)
            box(8, cx - 0.13, 0.3, cx + 0.13, 0.6)
        box(8, x + source_at - 0.13, -1.2, x + source_at + 0.13, 0.6)
    for name, x0, y0, x1, y1 in (
        ("g", 10.35, 2.45, 12.65, 2.75),
        ("d", 10.67, 0.3, 12.33, 0.6),
        ("s", 10.07, -1.2, 12.93, -0.9),
    ):
        box(8, x0, y0, x1, y1)
        text(8, 25, name, 11.5, (y0 + y1) / 2)

    layout.write(str(path))
    return str(path)


@pytest.mark.parametrize(
    ("deck_vars", "taps", "mos"),
    [
        ({}, 1, 1),
        # Taps stay separate without parallel resistor reduction; MOS do not.
        ({"no_parallel_res": "true"}, 2, 1),
        ({"no_simplify": "true"}, 2, 2),
        ({"no_simplify": "true", "combine_devices": "true"}, 1, 1),
    ],
)
def test_taps_and_mos_of_different_size_account_for_one_device(
    pdk_lvs, tmp_path, deck_vars, taps, mos
):
    gds = _parallel_pairs_gds(tmp_path / "top.gds")
    spice = f".SUBCKT top a g d s sub!\n{_TAPS}{_MOS}.ENDS\n"

    report = _lvs(pdk_lvs, tmp_path, gds, spice, top="top", **deck_vars)

    census = report["device_census"]
    assert report["status"] == "match"
    assert census["reference"] == {"PTAP1": taps, "sg13_lv_nmos": mos}
    assert census["reference_source"] == {"PTAP1": taps, "SG13_LV_NMOS": mos}
    assert unrecognised_device_gaps(report) == []


def test_explicit_zero_rfmode_matches_omitted_mode(pdk_lvs, tmp_path):
    gds = _parallel_pairs_gds(tmp_path / "top.gds")
    mos = _MOS.replace("w=2u l=0.13u", "w=2u l=0.13u rfmode=0.0")
    spice = f".SUBCKT top a g d s sub!\n{_TAPS}{mos}.ENDS\n"

    report = _lvs(pdk_lvs, tmp_path, gds, spice, top="top")

    assert report["status"] == "match"
    assert report["device_census"]["reference"]["sg13_lv_nmos"] == 1
    assert report["device_census"]["reference_source"]["SG13_LV_NMOS"] == 1
    assert unrecognised_device_gaps(report) == []


def test_taps_with_reversed_nets_are_not_combined(pdk_lvs, tmp_path):
    """``TIE`` to ``TIE`` only: the runset keeps a reversed pair apart, so the
    source census must too."""
    gds = _parallel_pairs_gds(tmp_path / "top.gds")
    taps = _TAPS.replace("RPTAP2 a sub!", "RPTAP2 sub! a")
    spice = f".SUBCKT top a g d s sub!\n{taps}{_MOS}.ENDS\n"

    report = _lvs(pdk_lvs, tmp_path, gds, spice, top="top")

    assert report["status"] == "mismatch"
    assert report["device_census"]["reference"]["PTAP1"] == 2
    assert report["device_census"]["reference_source"]["PTAP1"] == 2
