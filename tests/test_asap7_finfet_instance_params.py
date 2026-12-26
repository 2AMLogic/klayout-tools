"""`adapt_extracted_netlist` keeps the instance parameters it does not use (#11182).

A hand-written ``M1 d g s b nfet L=20n NFIN=2 m=4`` used to adapt to an ``N``
card without ``m=4``, so ``klt sim`` passed with the numbers of one device.

Split out of ``tests/test_asap7_finfet.py`` (at its ratchet ceiling) like the
``PARAMS:`` marker pins next door. No toolchain or PDK is needed.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import asap7_bsimcmg, sim


@pytest.mark.parametrize("multiplier", ["m=4", "M=4"])
def test_multiplier_is_kept_on_the_n_card(multiplier):
    card = f"M1 d g s b nfet L=20n NFIN=2 {multiplier}\n"
    assert asap7_bsimcmg.adapt_extracted_netlist(card) == (
        f"N1 d g s b nfet L=20n NFIN=2 {multiplier}\n"
    )


def test_every_unconsumed_parameter_is_kept_and_only_w_and_marker_are_dropped():
    card = "M1 d g s b nfet PARAMS: m=4 L=20n w=81n NFIN=2 foo=3\n"
    assert asap7_bsimcmg.adapt_extracted_netlist(card) == (
        "N1 d g s b nfet m=4 L=20n NFIN=2 foo=3\n"
    )


def test_extracted_card_adapts_to_the_same_bytes_as_before():
    """``finfet_card`` writes only ``L``, ``W`` and ``NFIN``."""
    card = "M$1 \\$11 A Y VDD$1 nmos_rvt L=0.02U W=0.081U NFIN=3\n"
    assert asap7_bsimcmg.adapt_extracted_netlist(card) == (
        "N_1 _11 A Y VDD_1 nmos_rvt L=0.02U NFIN=3\n"
    )


def test_klt_sim_adapt_simulates_a_netlist_that_keeps_the_multiplier(tmp_path):
    (tmp_path / "n.spice").write_text("Mn1 d g s b nmos_rvt L=20n NFIN=2 m=4\n")
    request = {
        "netlist": "n.spice",
        "analysis": {"kind": "op"},
        "adapt": {"kind": "asap7_bsimcmg"},
    }
    path = tmp_path / "req.json"
    path.write_text(json.dumps(request))
    report = sim.run_sim(str(path), dry_run=True, backend="local")
    assert Path(report["netlist"]).read_text() == (
        "Nn1 d g s b nmos_rvt L=20n NFIN=2 m=4\n"
    )
