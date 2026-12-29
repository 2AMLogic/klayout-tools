"""Folded (serpentine) resistor bodies: bend extraction and valuation (#9428).

KLayout's ``DeviceExtractorResistor`` values any body as a straight bar
(``L = area / W``). For a deck class carrying a bend model (``bend_kappa``;
the sg13g2 and sg13cmos5l poly resistors) a body with corners is instead
measured per IHP-Open-PDK v0.3.0's own LVS runset and valued through the
PDK's closed form, so a PCell-convention serpentine matches its schematic
card. The bend term's width offset differs per deck, following the compact
model at each deck's PDK pin (issue #11970). These tests pin the measurements,
the model value, the unchanged straight body, the no-bend-model disclosure,
and the ``klt lvs`` compare.
"""

from __future__ import annotations

import json
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.extract import run_extract
from klayout_tools.lvs import run_lvs

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_DBU_UM = 0.001

#: The IHP poly-resistor coefficients, transcribed from `decks/sg13g2.py`
#: and `decks/sg13cmos5l.py` (identical: cmos5l's symbols are symlinks to
#: sg13g2's) -- literals, so deck drift names itself here.
_RESISTORS = {
    # flavour: (sheet_rho_ohm_sq, end_term_ohm_um, width_offset_um, kappa)
    "rsil": (7.0, 9.0, 0.01, 1.85),
    "rppd": (260.0, 70.0, 0.006, 1.85),
    "rhigh": (1360.0, 160.0, -0.04, 1.85),
}

#: The flavour-selecting layers drawn over the body (`EXTBlock` plus the
#: implants / salicide block / `Res` marker), shared by both decks.
_FLAVOUR_LAYERS = {
    "rsil": ((111, 0), (24, 0)),
    "rppd": ((111, 0), (14, 0), (28, 0)),
    "rhigh": ((111, 0), (14, 0), (7, 0), (28, 0)),
}

#: Each deck's Metal1 pin-label layer.
_PIN_LABEL = {"sg13g2": (8, 25), "sg13cmos5l": (8, 2)}

_DECKS = ("sg13g2", "sg13cmos5l")

#: What the compact model's ``weff`` adds to the drawn ``w`` in the bend term
#: at the typical corner (issue #11970). sg13g2's v0.3.0 model adds the
#: width offset; sg13cmos5l's later model adds nothing.
_BEND_OFFSET_UM = {
    "sg13g2": {flavour: values[2] for flavour, values in _RESISTORS.items()},
    "sg13cmos5l": dict.fromkeys(_RESISTORS, 0.0),
}

#: The issue's two reproducer bodies, in the PCell's own construction: every
#: run ``run_l`` long over the same span, each bend a ``(2w + ps) x w`` box
#: beyond it. ``(flavour, w, ps, run_l, runs, bends, vendor l)``.
_FOLDED_BODIES = (
    ("rhigh", 1.0, 0.54, 41.535, 32, 31, 42.535),
    ("rppd", 2.0, 0.4, 9.65, 6, 5, 11.65),
)


def _db(um: float) -> int:
    return round(um / _DBU_UM)


def _region(*boxes: kdb.Box) -> kdb.Region:
    region = kdb.Region()
    for box in boxes:
        region.insert(box)
    return region


def _serpentine(w: float, ps: float, run_l: float, runs: int) -> kdb.Region:
    """The PCell-convention body: ``runs`` equal runs joined by alternating
    links above / below the span. With even ``runs`` both free ends are at
    the top (the first link hangs below run 0)."""
    body = kdb.Region()
    width, gap, length = _db(w), _db(ps), _db(run_l)
    for index in range(runs):
        x = index * (width + gap)
        body.insert(kdb.Box(x, 0, x + width, length))
        if index < runs - 1:
            if index % 2 == 0:
                body.insert(kdb.Box(x, -width, x + 2 * width + gap, 0))
            else:
                body.insert(kdb.Box(x, length, x + 2 * width + gap, length + width))
    return body


def _model_leff(
    deck: str, flavour: str, w: float, run_l: float, bends: int, ps: float
) -> float:
    """The closed form of ``resistors_mod.lib`` at ``deck``'s PDK pin."""
    kappa = _RESISTORS[flavour][3]
    weff = w + _BEND_OFFSET_UM[deck][flavour]
    return (bends + 1) * run_l + (2.0 / kappa * weff + ps) * bends


def _model_r_ohm(
    deck: str, flavour: str, w: float, run_l: float, bends: int, ps: float
) -> float:
    rho, end_term, width_offset, _ = _RESISTORS[flavour]
    leff = _model_leff(deck, flavour, w, run_l, bends, ps)
    return rho * leff / (w + width_offset) + end_term / w


def _write_poly_resistors(
    path: Path,
    deck: str,
    bodies: list[tuple[str, kdb.Region, kdb.Region]],
) -> str:
    """``bodies`` is ``(flavour, polyres body, GatPoly heads)`` per device,
    each with its flavour layers, a contact and a Metal1 pad per head and
    ``R<n>A``/``R<n>B`` pin labels."""
    layout = kdb.Layout()
    layout.dbu = _DBU_UM
    top = layout.create_cell("TOP")

    def draw(layer: tuple[int, int], shape: kdb.Shape) -> None:
        top.shapes(layout.layer(*layer)).insert(shape)

    for index, (flavour, body, heads) in enumerate(bodies, start=1):
        draw((128, 0), body)
        draw((5, 0), heads)
        cover = kdb.Region(body.bbox().enlarged(200, 200))
        for layer in _FLAVOUR_LAYERS[flavour]:
            draw(layer, cover)
        pads = sorted(heads.each(), key=lambda polygon: polygon.bbox().left)
        for suffix, pad in zip(("A", "B"), pads, strict=True):
            box = pad.bbox()
            center = box.center()
            cont = kdb.Box(
                center.x - 100, center.y - 100, center.x + 100, center.y + 100
            )
            draw((6, 0), cont)
            draw(
                (8, 0), kdb.Box(box.left - 200, cont.bottom, box.right + 200, cont.top)
            )
            top.shapes(layout.layer(*_PIN_LABEL[deck])).insert(
                kdb.Text(f"R{index}{suffix}", kdb.Trans(box.left - 100, center.y))
            )
    layout.write(str(path))
    return str(path)


def _write_folded(path: Path, deck: str, flavour: str, body_spec: tuple) -> str:
    _, w, ps, run_l, runs, _bends, _vendor_l = body_spec
    length, head = _db(run_l), _db(0.5)
    width = _db(w)
    heads = kdb.Region()
    for x in (0, (runs - 1) * (width + _db(ps))):
        heads.insert(kdb.Box(x, length, x + width, length + head))
    return _write_poly_resistors(
        path, deck, [(flavour, _serpentine(w, ps, run_l, runs), heads)]
    )


def _extract(path: str, deck: str, tmp_path: Path, name: str) -> dict:
    return run_extract(path, deck, output=str(tmp_path / f"{name}.spice"))


# --------------------------------------------------------------------------- #
# Extraction
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("deck", _DECKS)
@pytest.mark.parametrize("body_spec", _FOLDED_BODIES)
def test_folded_poly_resistor_extracts_vendor_bends_and_model_value(
    tmp_path, deck, body_spec
):
    """A PCell-convention serpentine carries the vendor runset's ``l``/``b``/
    ``ps``, and its ``L``/``R`` are the PDK model's values -- not the
    straight-bar ``area / W``."""
    flavour, w, ps, run_l, _runs, bends, vendor_l = body_spec
    report = _extract(
        _write_folded(tmp_path / "folded.gds", deck, flavour, body_spec),
        deck,
        tmp_path,
        "folded",
    )
    assert report["deck"] == deck
    assert report["device_counts"] == {flavour: 1}
    (device,) = report["devices"]
    params = device["params"]
    assert params["b"] == bends
    assert params["ps_um"] == pytest.approx(ps)
    assert params["run_l_um"] == pytest.approx(vendor_l)
    assert params["w_um"] == pytest.approx(w)
    # `l_um` is reported rounded to the JSON contract's six decimals.
    assert params["l_um"] == pytest.approx(
        _model_leff(deck, flavour, w, vendor_l, bends, ps), abs=1e-6
    )
    assert params["r_ohm"] == pytest.approx(
        _model_r_ohm(deck, flavour, w, vendor_l, bends, ps), rel=1e-9
    )
    assert report["resistor_bend_approximations"] == []


@pytest.mark.parametrize("deck", _DECKS)
def test_straight_poly_resistor_is_unchanged(tmp_path, deck):
    """A straight body of a bend-model class reports exactly the keys it did
    before -- no ``b``/``ps_um``/``run_l_um`` -- with the drawn ``L`` and the
    two-term ``R``, also when a folded body of the same class sits beside it."""
    straight_body = _region(kdb.Box(0, 0, _db(1.0), _db(6.0)))
    straight_heads = _region(
        kdb.Box(0, _db(6.0), _db(1.0), _db(6.5)), kdb.Box(0, -_db(0.5), _db(1.0), 0)
    )
    folded_body = _serpentine(2.0, 0.4, 9.65, 6).moved(20000, 0)
    folded_heads = _region(
        kdb.Box(20000, _db(9.65), 22000, _db(10.15)),
        kdb.Box(20000 + _db(12.0), _db(9.65), 20000 + _db(14.0), _db(10.15)),
    )
    path = _write_poly_resistors(
        tmp_path / "mixed.gds",
        deck,
        [("rppd", straight_body, straight_heads), ("rppd", folded_body, folded_heads)],
    )
    report = _extract(path, deck, tmp_path, "mixed")
    assert report["device_counts"] == {"rppd": 2}
    straight, folded_device = sorted(
        report["devices"], key=lambda device: device["params"]["area_um2"]
    )
    assert set(straight["params"]) == {
        "r_ohm",
        "l_um",
        "w_um",
        "area_um2",
        "perimeter_um",
    }
    assert straight["params"]["l_um"] == pytest.approx(6.0)
    assert straight["params"]["r_ohm"] == pytest.approx(
        _model_r_ohm(deck, "rppd", 1.0, 6.0, 0, 0.0), rel=1e-9
    )
    assert folded_device["params"]["b"] == 5
    assert report["resistor_bend_approximations"] == []


def test_folded_resistor_without_bend_model_is_disclosed(tmp_path):
    """A folded body of a class carrying no bend model keeps the straight-bar
    ``L = area / W``, reports no bend keys, and is listed in
    ``resistor_bend_approximations``."""
    layout = kdb.Layout()
    layout.dbu = _DBU_UM
    top = layout.create_cell("TOP")
    body = _serpentine(1.0, 0.54, 5.0, 6)
    heads = kdb.Region()
    for x in (0, 5 * _db(1.54)):
        heads.insert(kdb.Box(x, _db(5.0), x + _db(1.0), _db(5.5)))
    top.shapes(layout.layer(8, 0)).insert(body + heads)
    top.shapes(layout.layer(8, 29)).insert(body)
    for name, x in (("RA", 0), ("RB", 5 * _db(1.54))):
        top.shapes(layout.layer(8, 25)).insert(kdb.Text(name, kdb.Trans(x, _db(5.25))))
    path = str(tmp_path / "metal1.gds")
    layout.write(path)

    report = run_extract(path, "sg13g2", output=str(tmp_path / "metal1.spice"))

    assert report["device_counts"] == {"res_metal1": 1}
    params = report["devices"][0]["params"]
    assert not {"b", "ps_um", "run_l_um"} & set(params)
    assert params["l_um"] == pytest.approx(params["area_um2"] / params["w_um"])
    assert report["resistor_bend_approximations"] == [
        {"device": "$1", "class": "res_metal1", "bends": 5}
    ]


def test_layout_without_folded_resistors_has_no_disclosure(tmp_path):
    straight = _region(kdb.Box(0, 0, _db(1.0), _db(6.0)))
    heads = _region(
        kdb.Box(0, _db(6.0), _db(1.0), _db(6.5)), kdb.Box(0, -_db(0.5), _db(1.0), 0)
    )
    path = _write_poly_resistors(
        tmp_path / "straight.gds", "sg13g2", [("rhigh", straight, heads)]
    )
    report = _extract(path, "sg13g2", tmp_path, "straight")
    assert report["device_counts"] == {"rhigh": 1}
    assert report["devices"][0]["params"]["l_um"] == pytest.approx(6.0)
    assert report["resistor_bend_approximations"] == []


# --------------------------------------------------------------------------- #
# LVS
# --------------------------------------------------------------------------- #


def _lvs(
    gds: str,
    deck: str,
    card: str,
    tmp_path: Path,
    device_bulk: bool = True,
    **options,
) -> dict:
    """``klt lvs`` of ``gds`` against a one-device ``rhigh`` card; the
    ``device_bulk`` entry (for a 2-terminal ``R`` card) is omitted for a
    3-terminal ``X`` card."""
    reference = tmp_path / "ref.spice"
    reference.write_text(f".SUBCKT TOP R1A R1B SUB\n{card}\n.ENDS TOP\n")
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "layout": {"file": gds, "deck": deck},
                "reference": {
                    "netlist": str(reference),
                    "top": "TOP",
                    "deck": deck,
                    **({"device_bulk": {"rhigh": "SUB"}} if device_bulk else {}),
                },
                "options": options,
            }
        )
    )
    return run_lvs(str(request))


def _property_findings(report: dict) -> dict[str, tuple]:
    return {
        entry["property"]["name"]: (
            entry["property"]["layout"],
            entry["property"]["reference"],
        )
        for entry in report["mismatches"]
        if entry["category"] == "device.property"
    }


_RHIGH = _FOLDED_BODIES[0]


def _rhigh_card(deck: str) -> str:
    r_ohm = _model_r_ohm(deck, "rhigh", 1.0, 42.535, 31, 0.54)
    leff = _model_leff(deck, "rhigh", 1.0, 42.535, 31, 0.54)
    return f"R1 R1A R1B {r_ohm:.12g} rhigh L={leff:.12g}U W=1U"


@pytest.mark.parametrize("deck", _DECKS)
def test_folded_body_lvs_matches_its_schematic_card(tmp_path, deck):
    """The schematic card carrying the model value pairs with the folded
    layout body on ``R``/``L``/``W`` -- no ``device.property`` error."""
    gds = _write_folded(tmp_path / "folded.gds", deck, "rhigh", _RHIGH)
    report = _lvs(
        gds,
        deck,
        _rhigh_card(deck),
        tmp_path,
        compare_parameters={"rhigh": ["R", "L", "W"]},
    )
    assert report["status"] == "match"
    assert report["counts"]["devices"] == {"layout": 1, "reference": 1, "matched": 1}
    assert not [m for m in report["mismatches"] if m["severity"] == "error"]


@pytest.mark.parametrize(
    ("deck", "tolerance"), [("sg13g2", 1e-3), ("sg13cmos5l", 1e-4)]
)
def test_issue_card_matches_within_the_reporters_rounding(tmp_path, deck, tolerance):
    """Issue #9428's own card (``L=1411.3U``, sized with the drawn ``w`` in
    the bend term) is 0.09 % off sg13g2's convention and 0.005 % off
    sg13cmos5l's, and matches under an opted-in ``parameter_tolerance``."""
    gds = _write_folded(tmp_path / "folded.gds", deck, "rhigh", _RHIGH)
    report = _lvs(
        gds,
        deck,
        "R1 R1A R1B 1999501.666667 rhigh L=1411.3U W=1U",
        tmp_path,
        compare_parameters={"rhigh": ["R", "L", "W"]},
        parameter_tolerance=tolerance,
    )
    assert report["status"] == "match"
    tolerated = {
        entry["property"]["name"]
        for entry in report["mismatches"]
        if entry["category"] == "device.parameter_tolerated"
    }
    assert tolerated == {"r", "l_um"}


def test_folded_body_no_longer_matches_the_straight_bar_card(tmp_path):
    """Negative control: a card restated at the old straight-bar values --
    the pre-#9428 workaround -- is now the mismatch, on ``l_um`` and ``r``."""
    gds = _write_folded(tmp_path / "folded.gds", "sg13g2", "rhigh", _RHIGH)
    report = _lvs(
        gds,
        "sg13g2",
        "R1 R1A R1B 1996441.66667 rhigh L=1407.86U W=1U",
        tmp_path,
        compare_parameters={"rhigh": ["R", "L", "W"]},
    )
    assert report["status"] == "mismatch"
    assert set(_property_findings(report)) >= {"l_um", "r"}


@pytest.mark.parametrize(
    ("card_suffix", "expected"),
    [
        ("", "match"),
        (" b=31 ps=0.54U", "match"),
        (" b=30 ps=0.54U", "bends"),
        (" b=31 ps=0.5U", "bend_space"),
    ],
)
def test_lvs_compares_bend_parameters_only_when_the_card_states_them(
    tmp_path, card_suffix, expected
):
    """``b``/``ps`` are compared when the card states them and only then."""
    gds = _write_folded(tmp_path / "folded.gds", "sg13g2", "rhigh", _RHIGH)
    report = _lvs(gds, "sg13g2", _rhigh_card("sg13g2") + card_suffix, tmp_path)
    findings = _property_findings(report)
    if expected == "match":
        assert report["status"] == "match"
        assert not findings
    else:
        assert report["status"] == "mismatch"
        assert expected in findings


def test_compare_parameters_scope_wins_over_stated_bend_parameters(tmp_path):
    gds = _write_folded(tmp_path / "folded.gds", "sg13g2", "rhigh", _RHIGH)
    report = _lvs(
        gds,
        "sg13g2",
        _rhigh_card("sg13g2") + " b=30 ps=0.54U",
        tmp_path,
        compare_parameters={"rhigh": ["R", "L", "W"]},
    )
    assert report["status"] == "match"


def test_x_card_bend_parameters_are_compared_too(tmp_path):
    """The ``X`` card form (issue #1157) carries ``b``/``ps`` the same way."""
    gds = _write_folded(tmp_path / "folded.gds", "sg13g2", "rhigh", _RHIGH)
    r_ohm = _model_r_ohm("sg13g2", "rhigh", 1.0, 42.535, 31, 0.54)
    leff = _model_leff("sg13g2", "rhigh", 1.0, 42.535, 31, 0.54)
    matching = _lvs(
        gds,
        "sg13g2",
        f"X$1 R1A R1B SUB rhigh r={r_ohm:.12g} L={leff:.12g}U W=1U b=31 ps=0.54U",
        tmp_path,
        device_bulk=False,
    )
    assert matching["status"] == "match"
    wrong = _lvs(
        gds,
        "sg13g2",
        f"X$1 R1A R1B SUB rhigh r={r_ohm:.12g} L={leff:.12g}U W=1U b=30 ps=0.54U",
        tmp_path,
        device_bulk=False,
    )
    assert wrong["status"] == "mismatch"
    assert "bends" in _property_findings(wrong)
