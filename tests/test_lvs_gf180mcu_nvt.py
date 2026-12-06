"""gf180mcu native-Vt NMOS (`nfet_06v0_nvt`) in `subckt-call` LVS references
(issue #8334).

Before #8334 the reference reader rejected the model as "not a known device",
and a `device_map` workaround collapsed it onto the plain `nfet` class, so a
regular 6 V NFET compared equal to a native one. The flavour itself is only
compared under the opt-in `options.compare_mos_flavour` (#3650).
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

from klayout_tools.lvs import run_lvs
from klayout_tools.netlist_normalize import convert_reference_netlist
from test_extract import _draw_gf180mcu_nmos, _write_gds

_REF = ".subckt TOP D G S\nX1 D G S VSUBS {model} L=0.4u W=1u\n.ends\n"


def _mos_cards(text):
    return [line for line in text.splitlines() if line[:1] in ("M", "m")]


@pytest.mark.parametrize("deck", ["gf180mcu", None])
def test_subckt_call_accepts_native_model_without_device_map(deck):
    """Both the deck-scoped and the no-`deck` auto-resolve readers accept it."""
    kwargs = {"deck": deck} if deck else {}
    text = convert_reference_netlist(_REF.format(model="nfet_06v0_nvt"), **kwargs).text
    assert _mos_cards(text) == ["M1 D G S VSUBS nfet L=0.4U W=1U"]


def test_subckt_call_flavour_classes_give_native_its_own_class():
    text = convert_reference_netlist(
        _REF.format(model="nfet_06v0_nvt"), deck="gf180mcu", mos_flavour_classes=True
    ).text
    assert _mos_cards(text) == ["M1 D G S VSUBS nfet__06v0_nvt L=0.4U W=1U"]


def _lvs(tmp_path, *, nat, model, options=None):
    """One labelled gf180mcu NMOS under Dualgate (and NAT when ``nat``) against
    a single-device ``model`` subckt-call reference."""
    layout = kdb.Layout()
    top = layout.create_cell("TOP")
    _draw_gf180mcu_nmos(top, layout, 0, "S", drain_label="D")
    top.shapes(layout.layer(30, 10)).insert(kdb.Text("G", kdb.Trans(1500, 1200)))
    for marker in [(55, 0)] + ([(5, 0)] if nat else []):
        top.shapes(layout.layer(*marker)).insert(kdb.Box(-500, -500, 3500, 1500))
    gds = _write_gds(layout, tmp_path / "nmos.gds")
    ref = tmp_path / "ref.spice"
    ref.write_text(_REF.format(model=model))
    request = {
        "layout": {"file": gds, "deck": "gf180mcu", "top": "TOP"},
        "reference": {
            "netlist": str(ref),
            "top": "TOP",
            "form": "subckt-call",
            "deck": "gf180mcu",
        },
    }
    if options is not None:
        request["options"] = options
    return run_lvs(json.dumps(request))


def test_native_layout_matches_native_reference_by_default(tmp_path):
    report = _lvs(tmp_path, nat=True, model="nfet_06v0_nvt")
    assert report["status"] == "match", report


@pytest.mark.parametrize(
    ("nat", "model", "status"),
    [
        (True, "nfet_06v0_nvt", "match"),
        (False, "nfet_06v0", "match"),
        (False, "nfet_06v0_nvt", "mismatch"),
        (True, "nfet_06v0", "mismatch"),
    ],
)
def test_compare_mos_flavour_discriminates_native_implant(tmp_path, nat, model, status):
    """With `compare_mos_flavour: true` a regular 6 V NFET no longer compares
    equal to a native-Vt reference (and the reverse)."""
    report = _lvs(tmp_path, nat=nat, model=model, options={"compare_mos_flavour": True})
    assert report["status"] == status, report
    if status == "mismatch":
        assert any(m["category"] == "device.unmatched" for m in report["mismatches"])
