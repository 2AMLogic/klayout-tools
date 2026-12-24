"""Geometry and disclosure of the sky130 metal-resistor ``R`` card ``klt
extract --pdk`` writes (issue #10429): ``L=``/``W=`` in bare micrometres, the
unit the PDK's own ``.option scale=1.0u`` expects; read back by ``klt lvs``
as the bar a unit-suffixed card describes; and named in ``warnings[]`` as a
nominal value process corners cannot move."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from klayout_tools import _spice_number as spice_number
from klayout_tools.extract import run_extract
from klayout_tools.extract_detect_block import _fixed_nominal_resistor_note
from klayout_tools.netlist_plain_r_cards import deck_resistor_model_classes
from klayout_tools.pdk_models import GEOMETRY_STYLE_BARE_UM
from klayout_tools.pdk_resistor_models import primitive_resistor_bindings
from test_extract import (
    _make_pdk_install,
    _make_poly_resistor_layout,
    _make_sky130_metal_resistor_layout,
)
from test_extract_sky130_diode_binding import (
    _NEEDS_VENDOR_DECK,
    _REAL_SKY130,
    _run_ngspice,
)
from test_pdk_resistor_models import _extract_with_pdk, _lvs, _read

MODEL = "sky130_fd_pr__res_generic_m1"
METAL_CARD = f"R$1 RA RB 0.72 {MODEL} L=6 W=1"
POLY_CARD = "X$1 RA RB sky130_fd_pr__res_generic_po l=6 w=1"
SKY130 = {"resistor_model_classes": deck_resistor_model_classes("sky130")}
BAR_6X1_UM = {"l": 6e-6, "w": 1e-6}


def _extract(tmp_path, layout, stem: str, pdk_root: str | None = None) -> dict:
    gds = tmp_path / f"{stem}.gds"
    layout.write(str(gds))
    pdk = {"pdk_variant": "sky130A", "pdk_root": pdk_root} if pdk_root else {}
    return run_extract(
        str(gds), "sky130", output=str(tmp_path / f"{stem}.spice"), **pdk
    )


def _card(report: dict) -> str:
    lines = Path(report["netlist_path"]).read_text().splitlines()
    (card,) = [line for line in lines if line[:1] in ("R", "X")]
    return card


def _dims_under_scale(card: str, scale: float) -> dict[str, float]:
    """``{l, w}`` in metres as a deck declaring ``.option scale=<scale>``
    reads ``card``: ngspice multiplies every instance length by the scale
    after parsing the literal, unit suffix or not."""
    dims = {}
    for token in card.split():
        key, sep, raw = token.partition("=")
        if sep and key.lower() in ("l", "w"):
            dims[key.lower()] = spice_number.parse(raw) * scale
    return dims


def _three_cards(tmp_path) -> tuple[str, str, str]:
    """The bound metal card, the bound poly call and the unbound metal card
    of the same drawn 6 um x 1 um bar."""
    root = _make_pdk_install(tmp_path, "sky130A")
    metal = _make_sky130_metal_resistor_layout(68)
    return (
        _card(_extract(tmp_path, metal, "metal", root)),
        _card(_extract(tmp_path, _make_poly_resistor_layout("sky130"), "poly", root)),
        _card(_extract(tmp_path, metal, "unbound")),
    )


# --------------------------------------------------------------------------- #
# The writer: bare micrometres under the PDK model, the suffix everywhere else
# --------------------------------------------------------------------------- #


def test_the_binding_carries_its_family_geometry_style():
    for binding in primitive_resistor_bindings("sky130", "sky130A").values():
        assert binding.geometry_style == GEOMETRY_STYLE_BARE_UM


def test_bound_metal_card_and_poly_call_name_one_bar_under_scale_1u(tmp_path):
    metal, poly, unbound = _three_cards(tmp_path)
    assert metal == METAL_CARD
    assert poly == POLY_CARD
    assert _dims_under_scale(metal, 1e-6) == _dims_under_scale(poly, 1e-6)
    assert _dims_under_scale(metal, 1e-6) == pytest.approx(BAR_6X1_UM)
    # An unbound card names no PDK model, so no library sets a scale for it:
    # it keeps the absolute, unit-suffixed spelling.
    assert unbound == "R$1 RA RB 0.72 res_generic_m1 L=6U W=1U"
    assert _dims_under_scale(unbound, 1.0) == pytest.approx(BAR_6X1_UM)


@_NEEDS_VENDOR_DECK
def test_the_vendor_deck_sees_one_bar_on_the_metal_card_and_the_poly_call(tmp_path):
    """Measured, not derived: under the real `sky130.lib.spice` `hh` section
    (whose `all.spice` sets `.option scale=1.0u`) ngspice reports the same
    instance length and width for the emitted metal `R` card and for the
    resistor inside the emitted poly `X` call. The pre-#10429 spelling of
    the same card is the counter-assertion: its `L=6U W=1U` reach the model
    a million times too small.

    The same run backs the `warnings[]` note. At the model's `tnom` (30 C)
    the bar draws the current of the extracted 0.72 ohm although `hh` is a
    slow-resistor corner (the model alone would give 0.884 ohm), and at
    125 C the model's temperature coefficients have raised it."""
    assert _REAL_SKY130 is not None
    metal, poly, unbound = _three_cards(tmp_path)
    legacy = " ".join(unbound.split()[3:]).replace("res_generic_m1", MODEL)
    deck = tmp_path / "bar.spice"
    deck.write_text(
        f'.lib "{_REAL_SKY130[2]}" hh\n'
        "V1 t 0 dc 1.0\n"
        f"Rm t 0 {' '.join(metal.split()[3:])}\n"
        f"Rlegacy t 0 {legacy}\n"
        f"Xp t 0 {' '.join(poly.split()[3:])}\n"
        ".control\n"
        "option temp=30\nop\n"
        "let r_tnom = 1/@rm[i]\n"
        "print @rm[l] @rm[w] @rlegacy[l] @rlegacy[w]\n"
        "print @r.xp.r0[l] @r.xp.r0[w] r_tnom\n"
        "option temp=125\nop\n"
        "let r_hot = 1/@rm[i]\n"
        "print r_hot\n"
        ".endc\n.end\n"
    )
    output = _run_ngspice(deck)

    def measured(vector: str) -> float:
        match = re.search(rf"{re.escape(vector)}\s*=\s*(\S+)", output)
        assert match is not None, (vector, output[-2000:])
        return float(match.group(1))

    for device in ("rm", "r.xp.r0"):
        assert measured(f"@{device}[l]") == pytest.approx(6e-6), device
        assert measured(f"@{device}[w]") == pytest.approx(1e-6), device
    assert measured("@rlegacy[l]") == pytest.approx(6e-12)
    assert measured("@rlegacy[w]") == pytest.approx(1e-12)
    assert measured("r_tnom") == pytest.approx(0.72, rel=1e-4)
    assert measured("r_hot") > 1.1 * measured("r_tnom")


# --------------------------------------------------------------------------- #
# The reader: a bare literal under the PDK model is micrometres
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "geometry",
    [
        "L=6 W=1",  # the writer's spelling
        "L=6U W=1U",  # a hand-written, unit-suffixed card
        "l = 6 w = 1",
        "W=1 L=6",
        "L=6U W=1U ; L=9 W=2",
        "L=6 W=1 ; drawn L=6U W=1U",
        "L=6 W=1; L=9U",
        "L=6e-6 W=1e-6",  # an exponent is absolute SI, like a suffix
        "L=6*1e-6 W=1 / 1e6",
        "L=2 * 3 l = 6 W=1",  # only the last assignment sets the units
        "L=9 l = 6 * 1e-6 W=1",
        "L=6 >= 5 ? 6U : 7U W=1",  # a spaced comparison is part of the value
        "L=6 W=1 != 2 ? 1U : 2U",
        "L=6 W=1 l={l*1e-06} w={w*1e-06}",  # a consumed `.option scale=1u`
    ],
)
def test_model_card_recovers_the_bar_from_every_spelling(tmp_path, geometry):
    [(name, _, params)] = _read(
        tmp_path, f"R$1 RA RB 0.72 {MODEL} {geometry}", **SKY130
    )
    assert name == "RES_GENERIC_M1"
    assert params[:3] == pytest.approx([0.72, 6.0, 1.0])  # R, L (um), W (um)


@pytest.mark.parametrize(
    ("length", "width"), [("6", "1"), ("1000.02", "0.14"), ("0.33", "0.17")]
)
def test_bare_literal_reads_as_exactly_its_suffixed_spelling(tmp_path, length, width):
    # A parameter compare of the two spellings must not see a rounding step.
    bare, suffixed = _read(
        tmp_path,
        f"R1 RA RB 1 {MODEL} L={length} W={width}\n"
        f"R2 RA RB 1 {MODEL} L={length}U W={width}U\n",
        **SKY130,
    )
    assert bare[2] == suffixed[2]


def test_a_card_stating_only_its_width_reads_it_in_micrometres(tmp_path):
    [(_, _, params)] = _read(tmp_path, f"R1 RA RB 0.72 {MODEL} W=1", **SKY130)
    assert params[2] == 1.0


def test_unevaluated_geometry_reports_the_parameter_and_model(tmp_path):
    with pytest.raises(RuntimeError, match=rf"could not evaluate W on {MODEL.upper()}"):
        _read(tmp_path, f"{METAL_CARD} * note", **SKY130)


@pytest.mark.parametrize("node", ['"RA;1"', "'RA;1'", '"RA $ 1"'])
def test_comment_markers_in_quoted_node_names_preserve_geometry(tmp_path, node):
    card = f"R1 {node} RB 0.72 {MODEL} L=6 W=1; L=9U W=2U"
    [(_, _, params)] = _read(tmp_path, card, **SKY130)
    assert params[:3] == [0.72, 6.0, 1.0]


@pytest.mark.parametrize(
    ("geometry", "dimensions"),
    [("L={6} W='1'", [6e6, 1e6]), ("L=6 W={L}", [6.0, 6e6])],
)
def test_quoted_and_braced_geometry_use_evaluated_si_values(
    tmp_path, geometry, dimensions
):
    [(_, _, params)] = _read(tmp_path, f"R1 a b 0.72 {MODEL} {geometry}", **SKY130)
    assert params[1:3] == dimensions


@pytest.mark.parametrize("scale", ["1u", "1"])
def test_model_card_geometry_under_declared_scale(tmp_path, scale):
    # KLayout applies 1u. An explicit 1 exposes the same scale as its default,
    # so the model's bare-micrometre convention applies.
    text = f".option scale={scale}\n.subckt RES RA RB\n{METAL_CARD}\n.ends\n"
    [(_, _, params)] = _read(tmp_path, text, **SKY130)
    assert params[:3] == pytest.approx([0.72, 6.0, 1.0])


def test_bare_geometry_stays_si_metres_off_the_pdk_model(tmp_path):
    # The bare class token is the unbound card's: no library, no scale.
    [(name, _, params)] = _read(
        tmp_path, "R$1 RA RB 0.72 res_generic_m1 L=6 W=1", **SKY130
    )
    assert (name, params[1:3]) == ("RES_GENERIC_M1", [6e6, 1e6])
    # Without a deck nothing says which library the model belongs to.
    [(name, _, params)] = _read(tmp_path, f"R$1 RA RB 0.72 {MODEL} L=6 W=1")
    assert (name, params[1:3]) == (MODEL.upper(), [6e6, 1e6])


# --------------------------------------------------------------------------- #
# `klt lvs`: the emitted card against an independently written reference
# --------------------------------------------------------------------------- #

R_L_W = {"compare_parameters": {"res_generic_m1": ["R", "L", "W"]}}


def _reference(tmp_path, card: str, header: str = "") -> tuple[str, str]:
    text = f"{header}.subckt RES RA RB\n{card}\n.ends\n"
    path = tmp_path / "ref.spice"
    path.write_text(text)
    return str(path), text


@pytest.mark.parametrize("model", [MODEL, "res_generic_m1"])
def test_lvs_matches_the_emitted_card_against_a_suffixed_reference(tmp_path, model):
    layout = _extract_with_pdk(
        tmp_path, 68, "layout", _make_pdk_install(tmp_path, "sky130A")
    )
    emitted = Path(layout).read_text()
    assert METAL_CARD in emitted
    reference, written = _reference(tmp_path, f"R1 RA RB 0.72 {model} W=1U L=6U")
    # Each side is read on its own: the same 0.72 ohm, 6 um x 1 um bar.
    for text in (emitted, written):
        [(name, _, params)] = _read(tmp_path, text, **SKY130)
        assert (name, params[:3]) == ("RES_GENERIC_M1", [0.72, 6.0, 1.0])

    report = _lvs(tmp_path, layout, reference, R_L_W)
    assert report["status"] == "match", report
    assert report["counts"]["devices"] == {"layout": 1, "reference": 1, "matched": 1}


@pytest.mark.parametrize("geometry", ["W=2U L=6U", "W=1U L=7U", "W=1e6U L=6e6U"])
def test_lvs_still_tells_a_different_bar_from_the_emitted_card(tmp_path, geometry):
    # The last case is what the bare card would mean read as SI metres.
    layout = _extract_with_pdk(
        tmp_path, 68, "layout", _make_pdk_install(tmp_path, "sky130A")
    )
    reference, _ = _reference(tmp_path, f"R1 RA RB 0.72 {MODEL} {geometry}")
    assert _lvs(tmp_path, layout, reference, R_L_W)["status"] != "match"


@pytest.mark.parametrize("form", ["plain-element", "subckt-call"])
@pytest.mark.parametrize(
    ("drawn", "geometry", "dimensions", "status"),
    [
        ("L=6 W=1", "L=6U W=1U ; L=6 W=1", [6.0, 1.0], "match"),
        ("L=6 W=1", "L=6e6U W=1e6U ; L=6 W=1", [6e6, 1e6], "mismatch"),
        ("L=6 W=1", "L=6 * 1e-6 W=1U", [6.0, 1.0], "match"),
        ("L=6 W=1", "L=6000000 * 1e-6 W=1U", [6e6, 1.0], "mismatch"),
        ("L=6 W=1", "L=5 + 1 W=1", [6e6, 1.0], "mismatch"),
        # A spaced comparison: `1 == 1` is 1 (metre), not a bare `1`.
        ("L=1 W=1", "L=1 == 1 W=1U", [1e6, 1.0], "mismatch"),
        ("L=6 W=1", "L=6 >= 5 ? 6U : 7U W=1U", [6.0, 1.0], "match"),
    ],
)
def test_lvs_compares_the_evaluated_resistor_dimensions(
    tmp_path, form, drawn, geometry, dimensions, status
):
    layout = tmp_path / "layout.spice"
    layout.write_text(f".subckt RES RA RB\nR$1 RA RB 0.72 {MODEL} {drawn}\n.ends\n")
    reference, written = _reference(tmp_path, f"R1 RA RB 0.72 {MODEL} {geometry}")
    [(_, _, params)] = _read(tmp_path, written, **SKY130)
    assert params[1:3] == dimensions
    report = _lvs(tmp_path, str(layout), reference, R_L_W, form=form)
    assert report["status"] == status
    categories = {m["category"] for m in report["mismatches"]}
    assert ("device.implausible_dimensions" in categories) == (status == "mismatch")


def test_lvs_matches_a_bare_reference_that_declares_the_scale(tmp_path):
    # `form: "subckt-call"` consumes the directive and bakes it into the card.
    layout = _extract_with_pdk(
        tmp_path, 68, "layout", _make_pdk_install(tmp_path, "sky130A")
    )
    reference, _ = _reference(
        tmp_path, f"R1 RA RB 0.72 {MODEL} W=1 L=6", ".option scale=1u\n"
    )
    report = _lvs(tmp_path, layout, reference, R_L_W, form="subckt-call")
    assert report["status"] == "match", report


# --------------------------------------------------------------------------- #
# `warnings[]`: the explicit value fixes the nominal resistance
# --------------------------------------------------------------------------- #


def _notes(report: dict) -> list[str]:
    return [w for w in report["warnings"] if "valued 'R' card" in w]


def test_bound_metal_extraction_discloses_the_fixed_nominal_value(tmp_path):
    report = _extract(
        tmp_path,
        _make_sky130_metal_resistor_layout(68),
        "metal",
        _make_pdk_install(tmp_path, "sky130A"),
    )
    (note,) = _notes(report)
    assert note.startswith("1 drawn resistor ('res_generic_m1') written as a")
    assert f"'{MODEL}'" in note
    assert "process corners" in note and "temperature coefficients" in note
    assert "docs/cli/extract.md" in note


def test_poly_only_and_unbound_extractions_carry_no_such_note(tmp_path):
    root = _make_pdk_install(tmp_path, "sky130A")
    poly = _extract(tmp_path, _make_poly_resistor_layout("sky130"), "poly", root)
    assert poly["device_counts"] == {"res_generic_po": 1}
    assert _notes(poly) == []
    unbound = _extract(tmp_path, _make_sky130_metal_resistor_layout(68), "unbound")
    assert unbound["device_counts"] == {"res_generic_m1": 1}
    assert _notes(unbound) == []


def test_the_note_is_one_aggregate_line_over_the_classes_extracted():
    bindings = primitive_resistor_bindings("sky130", "sky130A")
    counts = {"res_generic_m1": 2, "res_generic_m3": 1, "res_generic_po": 4}
    (note,) = _fixed_nominal_resistor_note(bindings, counts)
    assert note.startswith(
        "3 drawn resistors ('res_generic_m1', 'res_generic_m3') written as a"
    )
    assert "'sky130_fd_pr__res_generic_m1', 'sky130_fd_pr__res_generic_m3'" in note
    assert "res_generic_po" not in note and "res_generic_m2" not in note
    # nothing extracted under such a binding, or no `--pdk` at all
    assert _fixed_nominal_resistor_note(bindings, {"res_generic_po": 4}) == []
    assert _fixed_nominal_resistor_note(None, counts) == []
