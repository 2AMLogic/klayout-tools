"""Real-PDK pins for a runset leg's ``body_bias`` (issue #11088).

Two single local ``klt pex --extract-only`` runs against IHP's own
``sg13cmos5l.lvs`` -- the same one-run, no-grid shape as the ``pnpMPA`` test
in ``tests/test_pex_runset.py`` -- one per outcome the DC-path rule has to
tell apart on a real runset. Both skip without the ``ihp-sg13cmos5l`` install
or the ``klayout`` binary; the made-up fixtures that pin the rule itself live
in ``tests/test_pex_runset_body_bias.py``.
"""

from __future__ import annotations

import os
import re
import shutil

import pytest

from klayout_tools.pex import run_pex
from klayout_tools.pex_runset import PexRunset

BIASED = {
    "status": "biased",
    "unbiased_device_count": 0,
    "unbiased_nets": [],
    "unbiased_pmos_body_nets": [],
}


def _ihp_inputs(asset, *layout):
    """``(runset, layout)`` under the ``ihp-sg13cmos5l`` install, or skip."""
    from klayout_tools import pdk

    try:
        found = pdk.find_pdk(variant="ihp-sg13cmos5l")["assets"]
    except Exception:  # any resolution failure means "absent"
        pytest.skip("no ihp-sg13cmos5l PDK install")
    deck = os.path.join(found["klayout"], "tech", "lvs", "sg13cmos5l.lvs")
    gds = os.path.join(found[asset], *layout)
    if not (os.path.isfile(deck) and os.path.isfile(gds)):
        pytest.skip("ihp-sg13cmos5l install lacks the LVS runset or the layout")
    return deck, gds


def _extract(tmp_path, deck, gds, *, top=None):
    return run_pex(
        gds,
        [],
        None,
        top=top,
        output=str(tmp_path / "leg.spice"),
        artifacts_dir=str(tmp_path / "art"),
        extract_only=True,
        runset=PexRunset(deck_file=deck),
    )


@pytest.mark.skipif(shutil.which("klayout") is None, reason="klayout binary absent")
def test_real_floating_wells_read_unbiased(tmp_path):
    """IHP's ``sg13_lv_pmos`` unit testcase: every device body sits on one of
    two nwells that no tap and no label reaches, so the runset leaves both
    anonymous -- the measurement issue #6559 could only report as
    ``not_assessed``."""
    deck, gds = _ihp_inputs(
        "klayout",
        "tech",
        "lvs",
        "testing",
        "testcases",
        "unit",
        "mos_devices",
        "layout",
        "sg13_lv_pmos.gds",
    )
    report = _extract(tmp_path, deck, gds)

    devices = report["extraction"]["device_counts"]["sg13_lv_pmos"]
    body = report["body_bias"]
    assert body["status"] == "unbiased"
    assert body["unbiased_device_count"] == devices
    # Several devices share each well, and both wells are anonymous.
    assert 0 < len(body["unbiased_nets"]) < devices
    assert all(re.fullmatch(r"\\\$\d+", net) for net in body["unbiased_nets"])
    assert "reason" not in body


@pytest.mark.skipif(shutil.which("klayout") is None, reason="klayout binary absent")
def test_real_tapped_inverter_reads_biased(tmp_path):
    """The standard-cell inverter: each tap is a plain n+/p+ diffusion the
    runset joins to its rail by connectivity (no ``ntap1``/``ptap1`` device is
    extracted), so every body sits on the labelled rail net."""
    deck, gds = _ihp_inputs(
        "libs_ref", "sg13cmos5l_stdcell", "gds", "sg13cmos5l_stdcell.gds"
    )
    report = _extract(tmp_path, deck, gds, top="sg13cmos5l_inv_1")

    assert report["extraction"]["device_counts"] == {
        "sg13_lv_nmos": 1,
        "sg13_lv_pmos": 1,
    }
    assert report["body_bias"] == BIASED
    cards = [
        line
        for line in (tmp_path / "leg.spice").read_text().splitlines()
        if line.startswith("X")
    ]
    assert sorted(card.split()[4] for card in cards) == ["VDD", "VSS"]
