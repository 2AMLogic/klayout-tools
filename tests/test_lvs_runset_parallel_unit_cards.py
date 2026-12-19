"""Issue #9753: a reference that states one multiplied device as parallel unit
cards, through ``klt lvs --engine klayout-runset`` on the **pinned** IHP
``ihp-sg13g2`` runset and graded by ``klt signoff``'s source-class accounting.

The runset simplifies its reference by default, folding N parallel unit cards
into one device with a summed ``m``. The report's
``device_census.reference_source`` is read from the unsimplified source, so it
used to sit above ``device_census.reference`` by exactly the folded cards and
signoff refused a ``match`` as ``runset_unrecognised_device``. The control is
the PDK's own ``cap_devices/cap_cmim`` testcase (69 capacitors); the variant
spells its one ``m=2`` card as two ``m=1`` cards. Everything skips cleanly when
the standalone ``klayout`` binary, the IHP install or the pinned runset is
absent -- the hermetic coverage of the census is in
``tests/test_lvs_runset_census.py``.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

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


def _lvs(pdk_lvs: Path, tmp_path: Path, gds: str, spice: str, **deck_vars: str) -> dict:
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
                "layout": {"file": gds, "top": "cap_cmim"},
                "reference": {"netlist": str(ref), "top": "cap_cmim"},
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
