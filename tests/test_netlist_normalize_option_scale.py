"""A subckt-call reference's own ``.option scale`` directive (issue #9069).

A PDK library's SPICE writes SI-scaled sizes (``w=420000u``) and relies on
its ambient ``.option scale=1.0u``; ngspice multiplies every geometry value
by that scale, whatever its spelling. The converter honours the directive,
and never guesses one: without it a suffixed literal stays absolute SI.
"""

import json

import klayout.db as kdb
import pytest

from klayout_tools import _option_scale
from klayout_tools.lvs import run_lvs
from klayout_tools.netlist_normalize import (
    NormalizeError,
    convert_reference_netlist,
)

_NFET_CARD = (
    ".subckt top D G S B\nX0 D G S B sky130_fd_pr__nfet_01v8 {geometry}\n.ends top\n"
)
_LIBRARY_GEOMETRY = "w=420000u l=150000u"
_SCALED_NFET = "M0 D G S B nfet L=0.15U W=0.42U"
_UNSCALED_NFET = "M0 D G S B nfet L=150000U W=420000U"


def _converted(text, deck="sky130"):
    return convert_reference_netlist(text, deck=deck).text


def _nfet(geometry=_LIBRARY_GEOMETRY, scale=None):
    directive = "" if scale is None else f".option scale={scale}\n"
    return directive + _NFET_CARD.format(geometry=geometry)


def _compare(
    tmp_path, reference, layout=f".subckt top D G S B\n{_SCALED_NFET}\n.ends top\n"
):
    request = {"engine": "klayout", "options": {}}
    for side, text in (("layout", layout), ("reference", reference)):
        path = tmp_path / f"{side}.spice"
        path.write_text(text)
        request[side] = {"netlist": str(path), "top": "top"}
    request["reference"].update({"form": "subckt-call", "deck": "sky130"})
    path = tmp_path / "lvs.json"
    path.write_text(json.dumps(request))
    report = run_lvs(str(path))
    return report, [
        finding
        for finding in report["mismatches"]
        if finding["category"] == "device.implausible_dimensions"
    ]


# --------------------------------------------------------------------------- #
# Acceptance criterion 1: the library's own card reads in micrometres.
# --------------------------------------------------------------------------- #


def test_declared_scale_reads_a_library_suffixed_card_in_micrometres():
    assert _SCALED_NFET in _converted(_nfet(scale="1.0u"))


def test_run_lvs_library_card_matches_a_layout_nfet_with_the_directive(tmp_path):
    report, warnings = _compare(tmp_path, _nfet(scale="1.0u"))
    assert report["status"] == "match", report
    assert report["error_count"] == 0
    assert not warnings


# --------------------------------------------------------------------------- #
# The scale counts once: the sizes carry it, so the reader must not see it.
# KLayout 0.30.14 applies ``.option scale`` itself (0.30.13 skipped the card),
# which scaled every converted size a second time.
# --------------------------------------------------------------------------- #


def _cards(text):
    return [line for line in text.splitlines() if not line.startswith("*")]


@pytest.mark.parametrize(
    "directive, kept",
    [
        (".option scale=1u", None),
        (".options scale=1u", None),
        (".opt scale=1u", None),
        (".OPTION SCALE = 1U", None),
        (".option scale=1u $ microns", None),
        (".option scale=1u temp=27", ".option temp=27"),
        (".option x=1,scale=1u,scale=1u,y=2", ".option x=1,y=2"),
        (".option temp=27 scale=1u", ".option temp=27"),
        (".option temp=27, scale=1u, reltol=1e-3", ".option temp=27, reltol=1e-3"),
    ],
)
def test_the_applied_directive_is_dropped_and_its_companions_kept(directive, kept):
    cards = _cards(_converted(directive + "\n" + _nfet()))
    assert not any("scale" in card.lower() for card in cards)
    assert (kept in cards) if kept else not any(c.startswith(".opt") for c in cards)
    assert _SCALED_NFET in cards


def test_a_dropped_directive_leaves_a_comment_and_the_line_count():
    text = _nfet(scale="1u")
    out = _converted(text).splitlines()
    assert len(out) == len(text.splitlines())
    assert out[0].startswith("* ")


def test_a_directive_without_scale_is_untouched():
    text = ".option temp=27\n" + _NFET_CARD.format(geometry=_LIBRARY_GEOMETRY)
    assert ".option temp=27" in _converted(text).splitlines()


@pytest.mark.parametrize(
    "layout_nfet, expected",
    [("L=0.15u W=0.42u", "match"), ("L=0.30u W=0.84u", "mismatch")],
)
def test_mixed_reference_scales_plain_and_converted_mos(
    tmp_path, layout_nfet, expected
):
    reference = (
        ".option scale=0.5\n.subckt top D G S B\n"
        "M0 D G S B nfet L=0.30u W=0.84u\n"
        "X1 S G D B sky130_fd_pr__pfet_01v8 L=0.36u W=1.30u\n.ends top\n"
    )
    layout = (
        f".subckt top D G S B\nM0 D G S B nfet {layout_nfet}\n"
        "M1 S G D B pfet L=0.18u W=0.65u\n.ends top\n"
    )
    report, _ = _compare(tmp_path, reference, layout)
    assert report["status"] == expected


def test_plain_device_parameters_survive_conversion(tmp_path):
    source = (
        ".option scale=0.5 defw=2u\n.subckt top d g s b\n"
        "M0 d g s b nfet L=0.30u AS=4p AD=8p PS=6u PD=2u\n"
        "R1 d s 20 res L=2u A=8p P=12u M=2 W={2 * L} * drawn resistor\n"
        "C2 g b 2p cap A=4p P=2u\n"
        "D3 d b diode A=2 * 2p P=2u ; junction geometry\n"
        "Q4 d g s npn AE=4p PE=2u AB=8p PB=4u AC=12p PC=6u NE=3\n"
        "L5 s b 10n\n.ends top\n"
    )

    def parameters(text):
        path = tmp_path / "devices.spice"
        path.write_text(text)
        netlist = kdb.Netlist()
        netlist.read(str(path), kdb.NetlistSpiceReader())
        return {
            (device.name, param.name): device.parameter(param.name)
            for device in netlist.circuit_by_name("TOP").each_device()
            for param in device.device_class().parameter_definitions()
        }

    before = parameters(source)
    assert before["0", "W"] == pytest.approx(1.0)
    assert before["1", "W"] == pytest.approx(4.0)
    assert before["2", "A"] == pytest.approx(1.0)
    assert parameters(_converted(source)) == pytest.approx(before)


def test_run_lvs_directive_inside_the_subcircuit_counts_once(tmp_path):
    reference = (
        ".subckt top D G S B\n"
        ".option scale=1u\n"
        "X0 D G S B sky130_fd_pr__nfet_01v8 w=420000u l=150000u\n"
        ".ends top\n"
    )
    report, warnings = _compare(tmp_path, reference)
    assert report["status"] == "match", report
    assert not warnings


# --------------------------------------------------------------------------- #
# Acceptance criterion 2: no directive, nothing changes.
# --------------------------------------------------------------------------- #


def test_without_the_directive_a_suffixed_literal_is_still_absolute_si():
    assert _UNSCALED_NFET in _converted(_nfet())


@pytest.mark.parametrize(
    "geometry", ["w=0.42u l=0.15u", "w=4.2e-7 l=1.5e-7", "w=0.42 l=0.15"]
)
def test_without_the_directive_the_unambiguous_spellings_are_unchanged(geometry):
    assert _SCALED_NFET in _converted(_nfet(geometry=geometry))


def test_run_lvs_library_card_without_the_directive_still_mismatches(tmp_path):
    report, _warnings = _compare(tmp_path, _nfet())
    assert report["status"] == "mismatch"


def test_run_lvs_micrometre_card_still_matches(tmp_path):
    report, warnings = _compare(tmp_path, _nfet(geometry="w=0.42u l=0.15u"))
    assert report["status"] == "match", report
    assert not warnings


# --------------------------------------------------------------------------- #
# Acceptance criterion 3: with the directive every spelling scales by s,
# whatever the deck.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "geometry",
    ["w=420000u l=150000u", "w=0.42 l=0.15", "w=420000e-6 l=150000e-6"],
)
def test_declared_scale_applies_to_suffixed_bare_and_exponent_literals(geometry):
    assert _SCALED_NFET in _converted(_nfet(geometry=geometry, scale="1u"))


def test_exponent_literal_without_the_directive_is_unscaled():
    text = _nfet(geometry="w=420000e-6 l=150000e-6")
    assert _UNSCALED_NFET in _converted(text)


def test_declared_scale_resolves_a_bare_literal_without_a_deck():
    with pytest.raises(NormalizeError, match=r"ambiguous.*\.option scale=<s>"):
        _converted(_nfet(geometry="w=0.42 l=0.15"), deck=None)
    scaled = _nfet(geometry="w=0.42 l=0.15", scale="1u")
    assert _SCALED_NFET in _converted(scaled, deck=None)


@pytest.mark.parametrize(
    "deck, card",
    [
        ("gf180mcu", "XM1 d g s b nfet_03v3 l=0.15 w=0.42\n"),
        ("gf180mcu", "XM1 d g s b nfet_03v3 l=150000u w=420000u\n"),
        ("sg13g2", "XM1 d g s b sg13_lv_nmos l=0.15 w=0.42\n"),
        ("sg13g2", "XM1 d g s b sg13_lv_nmos l=150000u w=420000u\n"),
    ],
)
def test_declared_scale_is_deck_independent(deck, card):
    text = ".option scale=1e-6\n.subckt top d g s b\n" + card + ".ends top\n"
    assert "M1 d g s b nfet L=0.15U W=0.42U" in _converted(text, deck=deck)


def test_bare_literal_under_a_unit_suffix_deck_without_the_directive_is_si():
    text = ".subckt top d g s b\nXM1 d g s b nfet_03v3 l=0.15 w=0.42\n.ends top\n"
    assert "L=150000U W=420000U" in _converted(text, deck="gf180mcu")


@pytest.mark.parametrize(
    "scale, expected",
    [
        ("1u", _SCALED_NFET),
        ("1.0u", _SCALED_NFET),
        ("1e-6", _SCALED_NFET),
        ("1U", _SCALED_NFET),
        ("1000n", _SCALED_NFET),
        ("1m", "M0 D G S B nfet L=150U W=420U"),
    ],
)
def test_scale_value_is_a_spice_number(scale, expected):
    assert expected in _converted(_nfet(scale=scale))


# --------------------------------------------------------------------------- #
# Acceptance criterion 4: area-style cards scale by s^2 / s.
# --------------------------------------------------------------------------- #


def test_diode_area_and_perimeter_scale_by_the_square_and_the_scale():
    card = (
        ".subckt top A C\n"
        "XD1 A C sky130_fd_pr__diode_pd2nw_05v5 area=100 perim=1000\n"
        ".ends top\n"
    )
    scaled = _converted(".option scale=10u\n" + card)
    assert "D1 A C diode_pd2nw_05v5 A=10000P P=10000U" in scaled
    assert "D1 A C diode_pd2nw_05v5 A=100P P=1000U" in _converted(card)


def test_declared_scale_resolves_a_bare_diode_area_without_a_deck():
    card = (
        ".subckt top A C\n"
        "XD1 A C sky130_fd_pr__diode_pd2nw_05v5 area={area} perim={perim}\n"
        ".ends top\n"
    )
    bare = card.format(area=1, perim=4)
    with pytest.raises(NormalizeError, match="ambiguous"):
        _converted(bare, deck=None)
    assert "D1 A C diode_pd2nw_05v5 A=1P P=4U" in _converted(
        ".option scale=1u\n" + bare, deck=None
    )


def test_diode_exponent_literals_scale_too():
    card = (
        ".subckt top A C\n"
        "XD1 A C sky130_fd_pr__diode_pd2nw_05v5 area=1e0 perim=4e0\n"
        ".ends top\n"
    )
    assert "A=1000000000000P P=4000000U" in _converted(card)
    assert "A=1P P=4U" in _converted(".option scale=1u\n" + card)


def test_resistor_capacitor_and_plain_cards_take_the_declared_scale():
    # Metre-sized suffixed literals: micrometres only under the directive.
    text = (
        ".option scale=1u\n"
        ".subckt top a b\n"
        "XR1 a b sky130_fd_pr__res_generic_po l=2e6u w=1e6u\n"
        "XC1 a b sky130_fd_pr__cap_mim_m3_1 w=1e6u l=1e6u\n"
        "R2 a b res_xhigh_po l=2e6u w=1e6u\n"
        "C2 a b sky130_fd_pr__cap_mim_m3_1 w=1e6u l=1e6u\n"
        ".ends top\n"
    )
    out = _converted(text)
    assert "R1 a b 0 res_generic_po L=2U W=1U" in out
    assert "C1 a b 0 sky130_fd_pr__model__cap_mim A=1P P=4U" in out
    assert "R2 a b 0 res_xhigh_po L=2U W=1U" in out
    assert "C2 a b 0 sky130_fd_pr__model__cap_mim A=1P P=4U" in out


# --------------------------------------------------------------------------- #
# Where and how the directive is written.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "directive",
    [
        ".option scale=1u",
        ".options scale=1u",
        ".opt scale=1u",
        ".OPTION SCALE=1U",
        ".option scale = 1u",
        ".option scale=1u temp=27",
        ".option temp=27 scale=1u",
        ".option temp=27, scale=1u",
        ".option scale=1u $ microns",
        ".option scale=1u ; microns",
    ],
)
def test_directive_spellings_and_companions(directive):
    card = _NFET_CARD.format(geometry=_LIBRARY_GEOMETRY)
    assert _SCALED_NFET in _converted(directive + "\n" + card)


@pytest.mark.parametrize(
    "text",
    [
        # After the first device card.
        ".subckt top D G S B\n"
        "X0 D G S B sky130_fd_pr__nfet_01v8 w=420000u l=150000u\n"
        ".option scale=1u\n"
        ".ends top\n",
        # A commented-out directive is inert; the real one inside the
        # subcircuit counts.
        "* .option scale=1m\n"
        ".subckt top D G S B\n"
        ".option scale=1u\n"
        "X0 D G S B sky130_fd_pr__nfet_01v8 w=420000u l=150000u\n"
        ".ends top\n",
    ],
)
def test_directive_position_is_irrelevant_and_comments_are_inert(text):
    assert _SCALED_NFET in _converted(text)


def test_an_option_line_without_scale_is_inert():
    text = ".option temp=27\n" + _NFET_CARD.format(geometry=_LIBRARY_GEOMETRY)
    assert _UNSCALED_NFET in _converted(text)


@pytest.mark.parametrize(
    "param, expected",
    [
        (".param w=420000u\n", _SCALED_NFET),
        (".param w=0.42\n", _SCALED_NFET),
    ],
)
def test_an_expression_is_resolved_then_scaled(param, expected):
    text = (
        ".option scale=1u\n" + param + ".subckt top D G S B\n"
        "X0 D G S B sky130_fd_pr__nfet_01v8 w={w} l=150000u\n"
        ".ends top\n"
    )
    assert expected in _converted(text)


@pytest.mark.parametrize("separator", [" ", ", ", "\n+ ", "\n.option "])
def test_equal_assignments_preserve_other_options(separator):
    directive = f".option temp=27 scale=1u{separator}scale=1e-6"
    result = _cards(_converted(directive + "\n" + _nfet()))
    assert ".option temp=27" in result
    assert _SCALED_NFET in result
    assert all("scale=" not in line.lower() for line in result)


def test_repeated_equal_declarations_are_one_scale():
    text = _nfet(scale="1u").replace(".ends top", ".option scale=1.0e-6\n.ends top")
    assert _SCALED_NFET in _converted(text)


# --------------------------------------------------------------------------- #
# Loud, never a guess.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("scale", ["{s}", "0", "-1u", "abc"])
def test_an_unusable_scale_is_refused(scale):
    with pytest.raises(NormalizeError, match=r"\.option scale="):
        _converted(_nfet(scale=scale))


@pytest.mark.parametrize(
    "separator", ["\n.option ", " ", ", ", "\n+ ", " ; first value\n+ "]
)
def test_conflicting_scales_are_refused(separator):
    text = f".option scale=1u{separator}scale=1m\n" + _nfet()
    with pytest.raises(NormalizeError, match="conflicting.*1u.*1m"):
        _converted(text)


@pytest.mark.parametrize("separator", [" ", "\n+ "])
def test_all_scale_assignments_must_be_valid(separator):
    with pytest.raises(NormalizeError, match="positive SPICE number"):
        _converted(f".option scale=1u{separator}scale=oops\n" + _nfet())


def test_the_directive_does_not_leak_into_a_later_conversion():
    assert _SCALED_NFET in _converted(_nfet(scale="1u"))
    assert _UNSCALED_NFET in _converted(_nfet())
    with pytest.raises(NormalizeError, match="ambiguous"):
        _converted(_nfet(geometry="w=0.42 l=0.15"), deck=None)


def test_a_conversion_takes_the_bound_netlist_scale_unless_it_declares_its_own():
    """Issue #9542: a netlist split over ``.include`` files is one netlist, so
    the caller converting each file binds the scale the whole closure
    declared. A file that declares its own keeps that one, and the bound
    scale ends with the block."""
    with _option_scale.netlist_scale(1e-6):
        assert _SCALED_NFET in _converted(_nfet())
        out = _converted(_nfet(scale="1u")).splitlines()
    assert out[0].startswith("* ")
    assert _SCALED_NFET in out
    assert _UNSCALED_NFET in _converted(_nfet())


# --------------------------------------------------------------------------- #
# Acceptance criterion 5: an unresolved mis-scale is loud, per device.
# --------------------------------------------------------------------------- #


def test_run_lvs_warns_per_device_and_names_the_missing_directive(tmp_path):
    card = "X0 D G S B sky130_fd_pr__nfet_01v8 w=420000u l=150000u"
    reference = _nfet().replace(card, card + "\n" + card.replace("X0", "X1"))
    report, warnings = _compare(tmp_path, reference)
    assert report["status"] == "mismatch"
    # KLayout names a plain-element device without its element letter.
    assert [finding["device"]["reference"] for finding in warnings] == ["0", "1"]
    for finding in warnings:
        assert finding["severity"] == "warning"
        assert finding["side"] == "reference"
        assert finding["details"] == {
            "circuit": "TOP",
            "dimensions_um": {"W": 420000.0, "L": 150000.0},
        }
        assert ".option scale" in finding["description"]
