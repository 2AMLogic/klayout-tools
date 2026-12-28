"""A device-less hard macro on the FinFET gate-level route withholds the
derived ``power_connectivity`` verdict (issue #11263).

End to end through ``run_lvs`` on ``test_asap7_finfet``'s synthetic nFET
(no PDK): a ``MACRO`` the pin-order file declares as a ``.SUBCKT`` with pins
and no devices, nothing drawn for it in the GDS, and the route's default
``options.flatten_reference`` deleting its instance -- so the compare
matches whichever net ``.VDD`` names, or none, while no field said the
macro's pins were never looked at. The derivation's own rules are pinned in
``test_lvs_finfet_gate_power.py``.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools.lvs import run_lvs
from test_asap7_finfet import _CELL_CDL, _draw_device, _write
from test_lvs_finfet_gate_power import FINFET_STUB

MACRO = ".SUBCKT MACRO VDD A\n.ENDS\n"
MACRO_INSTANCE = " MACRO m0 (.VDD({vdd}), .A(G));\n"


def _lvs_with_library(
    tmp_path,
    library: str,
    instances: str,
    *,
    flatten: bool = True,
    options: dict | None = None,
) -> dict:
    """``run_lvs`` on the synthetic nFET plus whatever ``library`` declares,
    instantiated by ``instances`` (Verilog). ``options.supply_nets: ["S"]``
    stands in for a rail, because the fixture has no VDD/VSS labels."""
    layout = _write(_draw_device(polarity="n", fins=3), tmp_path)
    cdl = tmp_path / "lib.cdl"
    cdl.write_text(_CELL_CDL.format(n=3) + library)
    ref = tmp_path / "ref.v"
    ref.write_text(
        "module TOP (S, G, D);\n input S, G; output D;\n"
        " MYN u0 (.G(G), .D(D), .S(S));\n" + instances + "endmodule\n"
    )
    request = {
        "layout": {"file": layout, "deck": "asap7", "top": "TOP"},
        "reference": {
            "netlist": str(ref),
            "top": "TOP",
            "form": "gate-level-verilog",
            "pin_order_files": [str(cdl)],
        },
        "options": {
            "supply_nets": ["S"],
            "flatten_reference": flatten,
            **(options or {}),
        },
    }
    return run_lvs(json.dumps(request))


@pytest.mark.parametrize("vdd", ["S", "D", "floating_x"])
def test_lvs_device_less_macro_withholds_the_verdict_whatever_net_its_pin_names(
    tmp_path, vdd
):
    report = _lvs_with_library(tmp_path, MACRO, MACRO_INSTANCE.format(vdd=vdd))

    assert report["status"] == "match"
    power = report["power_connectivity"]
    assert power["status"] == "unchecked"
    assert "MACRO (VDD, A)" in power["reason"]
    assert "none of their pins took part" in power["reason"]
    # The stub's claim -- every library cell expanded to a CDL body -- is
    # not made for a cell that has none.
    assert "each library cell was expanded" not in power["reason"]
    assert "derived from the expanded-cell compare" not in power["reason"]


def test_lvs_without_a_device_less_cell_still_derives_match(tmp_path):
    report = _lvs_with_library(tmp_path, "", "")

    assert report["status"] == "match"
    assert report["power_connectivity"]["status"] == "match"


def test_lvs_rail_only_filler_still_derives_match(tmp_path):
    # The filler shape: no devices, and nothing but rail pins, so there is
    # no pin a device would have to verify.
    report = _lvs_with_library(
        tmp_path, ".SUBCKT FILL VDD VSS\n.ENDS\n", " FILL f0 (.VDD(S), .VSS(S));\n"
    )

    assert report["status"] == "match"
    assert report["power_connectivity"]["status"] == "match"
    assert "expanded-cell compare" in report["power_connectivity"]["reason"]


def test_lvs_failed_compare_keeps_the_stub_with_a_macro(tmp_path):
    # Unflattened, the reference keeps the macro the layout lacks: mismatch.
    report = _lvs_with_library(
        tmp_path, MACRO, MACRO_INSTANCE.format(vdd="S"), flatten=False
    )

    assert report["status"] == "mismatch"
    assert report["power_connectivity"] == FINFET_STUB


def test_lvs_opt_out_keeps_the_stub_with_a_macro(tmp_path):
    report = _lvs_with_library(
        tmp_path,
        MACRO,
        MACRO_INSTANCE.format(vdd="S"),
        options={"power_connectivity": False},
    )

    assert report["status"] == "match"
    assert report["power_connectivity"] == FINFET_STUB
