"""Issue #11559, live: on the pinned IHP ``sg13g2.lvs`` reader a MIM
capacitor's drawn multiplicity is a compared property and its ``mim_top`` /
``mim_btm`` terminals do not swap. In a block holding both a bank of parallel
units and a reversed plate, stating only ``top`` leaves ``device.property`` on
the bank and stating only ``m`` leaves ``device.connectivity`` on the reversed
card. The layouts are purpose-built:
the PDK's own ``cap_devices/cap_cmim`` control carries no pin labels, so its
isolated units are interchangeable and a reversed card pairs with another one.
``sg13g2.lvs`` only: ``sg13cmos5l.lvs`` reads the same class but its
``cmos5l_forbidden_check.lvs`` refuses the MIM, Vmim and Metal5 layers before
the compare, so no ``cap_cmim`` layout exists under it. Skips cleanly without
the standalone ``klayout`` binary or a pinned deck, like
``tests/test_lvs_runset_cmos5l_cards.py`` (whose pin helper this reuses).
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.lvs import rerun_lvs_report, run_lvs
from test_lvs_runset_cmos5l_cards import _pinned_runset

pytestmark = pytest.mark.skipif(
    shutil.which("klayout") is None, reason="klayout binary absent"
)

UNIT = {"model": "cap_cmim", "w": "2u", "l": "2u"}
BANK = {**UNIT, "m": 16}
DRAWN = {**UNIT, "top": "C"}
BLOCK = ".subckt top A B C\nC1 A B 100p m=1\nC2 B C 1p m=1\n.ends\n"
_PITCH = 6.0


def _layout(tmp_path: Path, banks: list[tuple[int, str]]) -> str:
    """``TOP`` with, per ``(units, top net)``, that many 2 µm ``cap_cmim``
    units -- MIM over Metal5 under TopMetal1 through a ViaMIM, the layers
    ``cap_derivations.lvs`` and ``cap_connections.lvs`` read -- side by side
    under one labelled TopMetal1 strip. Every bottom plate sits on the one
    Metal5 strip labelled ``B``, so a bank's units are in parallel."""
    ly = kdb.Layout()
    ly.dbu = 0.001
    metal5, mim, topmetal1, viamim = (
        ly.layer(*number) for number in ((67, 0), (36, 0), (126, 0), (129, 0))
    )
    top = ly.create_cell("TOP")
    x = 0.0
    for units, net in banks:
        top.shapes(topmetal1).insert(
            kdb.DBox(x + 0.5, 0.5, x + _PITCH * (units - 1) + 2.5, 2.5)
        )
        top.shapes(ly.layer(126, 25)).insert(
            kdb.Text(net, kdb.Trans(int((x + 1.5) * 1000), 1500))
        )
        for _ in range(units):
            plate = kdb.DBox(x + 0.5, 0.5, x + 2.5, 2.5)
            for layer in (mim, viamim):
                top.shapes(layer).insert(plate)
            x += _PITCH
        x += _PITCH
    top.shapes(metal5).insert(kdb.DBox(0, 0, x, 3))
    top.shapes(ly.layer(67, 25)).insert(kdb.Text("B", kdb.Trans(250, 250)))
    gds = str(tmp_path / "block.gds")
    ly.write(gds)
    return gds


def _lvs(runset: Path, tmp_path: Path, gds: str, spice: str, **reference):
    ref = tmp_path / "ref.sp"
    ref.write_text(spice)
    report = run_lvs(
        json.dumps(
            {
                "engine": "klayout-runset",
                "deck_file": str(runset),
                "layout": {"file": gds, "top": "TOP"},
                "reference": {"netlist": str(ref), "top": "top", **reference},
            }
        )
    )
    return report, ref


def _categories(report: dict) -> set[str]:
    return {m["category"] for m in report["mismatches"]}


@pytest.fixture(scope="module")
def runset() -> Path:
    return _pinned_runset("ihp-sg13g2")


def test_bank_of_parallel_units_needs_the_drawn_multiplicity(tmp_path, runset):
    """The issue's first minimal case: 16 units in parallel between ``A``
    (top) and ``B`` against ``C1 A B 100p m=1``."""
    gds = _layout(tmp_path, [(16, "A")])
    spice = ".subckt top A B\nC1 A B 100p m=1\n.ends\n"
    without, _ = _lvs(
        runset, tmp_path, gds, spice, ideal_passives={"top": {"C1": UNIT}}
    )
    assert without["status"] == "mismatch"
    assert without["device_census"]["layout"] == {"cap_cmim": 1}
    with_m, _ = _lvs(runset, tmp_path, gds, spice, ideal_passives={"top": {"C1": BANK}})
    assert with_m["status"] == "match"


def test_reversed_card_needs_the_plate_order(tmp_path, runset):
    """The issue's second minimal case: one unit with ``A`` on top against
    ``C2 B A 1p m=1``. A card already in drawn order is left as is."""
    gds = _layout(tmp_path, [(1, "A")])
    reversed_card = ".subckt top A B\nC2 B A 1p m=1\n.ends\n"
    without, _ = _lvs(
        runset, tmp_path, gds, reversed_card, ideal_passives={"top": {"C2": UNIT}}
    )
    assert without["status"] == "mismatch"
    # The runset's own port check is the error; the crossed pairing it is
    # about is disclosed since #11984 (the reversed card is an exchanged pair).
    by_severity = {
        severity: {
            m["category"] for m in without["mismatches"] if m["severity"] == severity
        }
        for severity in ("error", "warning")
    }
    assert by_severity == {
        "error": {"port.name_mismatch"},
        "warning": {"topology.top_level_pins_crossed"},
    }
    drawn = {"top": {"C2": {**UNIT, "top": "A"}}}
    with_top, _ = _lvs(runset, tmp_path, gds, reversed_card, ideal_passives=drawn)
    assert with_top["status"] == "match"
    in_order, _ = _lvs(
        runset,
        tmp_path,
        gds,
        ".subckt top A B\nC2 A B 1p m=1\n.ends\n",
        ideal_passives=drawn,
    )
    assert in_order["status"] == "match"


def test_block_reads_property_and_connectivity_until_both_keys(tmp_path, runset):
    """The report's block in miniature: a bank of 16 units (``C1``) and one
    unit whose card is reversed (``C2``). With neither key nothing pairs; each
    single missing key leaves its reported finding; both match, and
    ``--check --rerun`` replays them without drift."""
    gds = _layout(tmp_path, [(16, "A"), (1, "C")])
    findings = {}
    for name, bank, unit in (
        ("none", UNIT, UNIT),
        ("m_only", BANK, UNIT),
        ("top_only", UNIT, DRAWN),
    ):
        report, _ = _lvs(
            runset,
            tmp_path,
            gds,
            BLOCK,
            ideal_passives={"top": {"C1": bank, "C2": unit}},
        )
        assert report["status"] == "mismatch"
        findings[name] = _categories(report)
    # The unpaired C2 leaves the top pins A and C crossed in the pairing,
    # which #11984's disclosure names beside the unmatched devices and nets.
    assert findings["none"] == {
        "device.unmatched",
        "net.unmatched",
        "topology.top_level_pins_crossed",
    }
    assert "device.connectivity" in findings["m_only"]
    assert "device.property" not in findings["m_only"]
    assert "device.property" in findings["top_only"]
    assert "device.connectivity" not in findings["top_only"]

    policy = {"top": {"C1": BANK, "C2": DRAWN}}
    both, ref = _lvs(runset, tmp_path, gds, BLOCK, ideal_passives=policy)
    assert both["status"] == "match"
    assert both["mismatches"] == []
    assert both["reference_conversion"]["ideal_passives"] == policy
    committed = tmp_path / "report.json"
    committed.write_text(json.dumps(both))
    replay = rerun_lvs_report(str(committed), layout_path=gds, reference_path=str(ref))
    assert replay["status"] == "match", replay.get("drift")
    assert replay["fresh"]["reference_conversion"] == both["reference_conversion"]
