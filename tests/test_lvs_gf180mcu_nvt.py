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


_MULTIFINGER_REF = (
    ".subckt TOP D G S\nXdut D G S VSUBS nfet_06v0_nvt w=20u l=1.8u nf=4\n.ends\n"
)


def _multifinger_layout(nat: bool) -> kdb.Layout:
    """Four nfet fingers (W=5um, L=1.8um, shared S/D) on one Comp strip, every
    gate under `Dualgate` (55/0) and -- when ``nat`` -- under a `NAT` (5/0)
    box drawn around the gates; S strapped on Metal1, D on Metal2 (#9394)."""
    layout = kdb.Layout()
    top = layout.create_cell("TOP")

    def d(layer, datatype, box):
        top.shapes(layout.layer(layer, datatype)).insert(box)

    def label(layer, datatype, text, x, y):
        top.shapes(layout.layer(layer, datatype)).insert(
            kdb.Text(text, kdb.Trans(x, y))
        )

    gate_w, pitch = 1800, 2380
    gates = [500 + index * pitch for index in range(4)]
    right = gates[-1] + gate_w + 500
    d(22, 0, kdb.Box(0, 0, right, 5000))  # Comp
    for gx in gates:
        d(30, 0, kdb.Box(gx, -300, gx + gate_w, 5400))  # Poly2
    d(30, 0, kdb.Box(gates[0], 5000, gates[-1] + gate_w, 5400))  # gate comb
    label(30, 10, "G", gates[0] + 900, 5200)
    pads = [250, 2590, 4970, 7350, right - 250]
    for index, cx in enumerate(pads):
        d(33, 0, kdb.Box(cx - 110, 2440, cx + 110, 2660))  # Contact
        d(34, 0, kdb.Box(cx - 290, 2000, cx + 290, 2800))  # Metal1
        if index % 2 == 0:  # source: Metal1 stub up to the S rail
            d(34, 0, kdb.Box(cx - 150, 2000, cx + 150, 6000))
        else:  # drain: Via1, then a Metal2 stub over the S rail to the D rail
            d(35, 0, kdb.Box(cx - 110, 2100, cx + 110, 2320))
            d(36, 0, kdb.Box(cx - 150, 2100, cx + 150, 6800))
    d(34, 0, kdb.Box(100, 5600, right - 100, 6000))  # S rail
    label(34, 10, "S", 300, 5800)
    d(36, 0, kdb.Box(100, 6400, right - 100, 6800))  # D rail
    label(36, 10, "D", 300, 6600)
    d(55, 0, kdb.Box(-500, -500, right + 500, 7300))  # Dualgate
    if nat:
        d(5, 0, kdb.Box(300, 500, gates[-1] + gate_w + 200, 5500))  # NAT
    return layout


def _multifinger_lvs(tmp_path, *, nat, options):
    gds = _write_gds(_multifinger_layout(nat), tmp_path / "nvt4.gds")
    ref = tmp_path / "ref.spice"
    ref.write_text(_MULTIFINGER_REF)
    request = {
        "layout": {"file": gds, "deck": "gf180mcu", "top": "TOP"},
        "reference": {
            "netlist": str(ref),
            "top": "TOP",
            "form": "subckt-call",
            "deck": "gf180mcu",
        },
        "options": options,
    }
    return run_lvs(json.dumps(request))


@pytest.mark.parametrize("compare_mos_flavour", [False, True])
def test_multifinger_native_device_matches_folded_native_reference(
    tmp_path, compare_mos_flavour
):
    """Issue #9394: a NAT + Dualgate multi-finger NMOS (nf=4) is tagged native
    on every finger, so with `compare_mos_flavour` it compares as
    `nfet__06v0_nvt` against an `nf=4` `nfet_06v0_nvt` reference and matches
    after `combine_devices` folds the fingers."""
    report = _multifinger_lvs(
        tmp_path,
        nat=True,
        options={"combine_devices": True, "compare_mos_flavour": compare_mos_flavour},
    )
    assert report["status"] == "match", report["mismatches"]
    if compare_mos_flavour:
        # The layout side's class, as the body check names it: one folded
        # native device, not four plain `nfet` fingers.
        assert report["body_verification"]["device_classes"] == ["nfet__06v0_nvt"]
        assert report["body_verification"]["device_count"] == 1
    else:
        assert report["body_verification"]["device_classes"] == ["nfet"]


def test_multifinger_dualgate_only_device_is_06v0_on_every_finger(tmp_path):
    """Without `NAT` the same multi-finger layout is the `06v0` flavour on
    every finger: under `compare_mos_flavour` it no longer matches the native
    reference, which is the geometry the option requires."""
    report = _multifinger_lvs(
        tmp_path,
        nat=False,
        options={"combine_devices": True, "compare_mos_flavour": True},
    )
    assert report["status"] == "mismatch"
    layout_classes = {
        m["device"]["class"]
        for m in report["mismatches"]
        if m["severity"] == "error"
        and m["category"] == "device.unmatched"
        and (m.get("device") or {}).get("layout") is not None
    }
    assert layout_classes == {"nfet__06v0"}
