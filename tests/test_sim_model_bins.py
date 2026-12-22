"""Library bin-card parsing and bin-aware preflight (issue #5138)."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from klayout_tools import sim, sim_bin_range, sim_model_bins


def _preflight(path, lib=None):
    return sim_bin_range.preflight_with_bins(path, lib, sim._find_width_ceiling_culprit)


LIB = """\
.model nfet_03v3.0 nmos (
+ lmin=2.8e-07 lmax=1e-05 wmin=2.2e-07 wmax=2e-05 )
.model nfet_03v3.1 nmos (
+ lmin=2.8e-07 lmax=1e-05 wmin=2e-05 wmax=5e-05 )
.model plain nmos ( level=1 )
"""


def _lib(tmp_path, text=LIB):
    path = tmp_path / "m.lib"
    path.write_text(text)
    return str(path)


def test_parse_bins_binned_unbinned_and_continuation(tmp_path):
    bins = sim_model_bins.parse_bins(_lib(tmp_path))
    assert len(bins["nfet_03v3"]) == 2
    assert "plain" not in bins


def test_parse_bins_follows_include_and_survives_missing(tmp_path):
    (tmp_path / "inner.lib").write_text(LIB)
    top = tmp_path / "top.lib"
    top.write_text(".include inner.lib\n.include nope.lib\n")
    assert "nfet_03v3" in sim_model_bins.parse_bins(str(top))
    assert sim_model_bins.parse_bins(str(tmp_path / "absent")) == {}
    assert sim_model_bins.parse_bins(None) == {}


def test_malformed_card_is_ignored(tmp_path):
    lib = _lib(tmp_path, ".model x.0 nmos ( lmin=oops wmin=1u )\n")
    assert sim_model_bins.parse_bins(lib) == {}


def test_find_miss_below_100u_and_m_gt_1(tmp_path):
    bins = sim_model_bins.parse_bins(_lib(tmp_path))
    ok = "X1 d g s b nfet_03v3 w=10u l=1u\n"
    assert sim_model_bins.find_miss(ok, bins) is None
    low = "X2 d g s b nfet_03v3 w=80u l=1u m=4 nf=2\n"
    miss = sim_model_bins.find_miss(low, bins)
    assert miss is not None
    assert miss["instance"] == "X2"
    assert miss["nearest_bin"]["wmax_um"] == 50.0
    assert sim_model_bins.find_miss("X3 d g s b nfet_03v3 w={wp} l=1u\n", bins) is None


# --------------------------------------------------------------------------- #
# One card reader for the bin lookup and the culprit finder (issue #9229).
# --------------------------------------------------------------------------- #


def test_bare_um_on_an_x_card_is_in_bin_not_ten_million_um(tmp_path):
    # The #5802 card shape (examples/design-pipeline/ota_5t.spice writes
    # `W=8` bare on a sky130 wrapper call): micrometres, so well inside the
    # 20 um bin -- before #9229 this read as 10 m and warned `w_um=1e+07`.
    bins = sim_model_bins.parse_bins(_lib(tmp_path))
    card = "XM1 d g s b nfet_03v3 W=10 L=0.5 nf=2\n"
    assert sim_model_bins.find_miss(card, bins) is None
    netlist = tmp_path / "n.spice"
    netlist.write_text(card)
    assert _preflight(str(netlist), _lib(tmp_path)) is None


def test_bare_literal_on_an_m_card_stays_metres(tmp_path):
    # The control: on a primitive M card a bare number is SPICE metres, so
    # the same literals really do fall outside every bin.
    bins = sim_model_bins.parse_bins(_lib(tmp_path))
    miss = sim_model_bins.find_miss("M1 d g s b nfet_03v3 W=10 L=0.5\n", bins)
    assert miss is not None
    assert miss["instance"] == "M1"
    assert miss["w_um"] == pytest.approx(1e7)
    assert miss["l_um"] == pytest.approx(5e5)


def test_bare_um_on_an_x_card_still_misses_a_genuinely_out_of_bin_width(tmp_path):
    # The advisory is preserved, not suppressed: 80 um is above wmax=50 um
    # under the micrometre reading, and is reported as 80, not 8e7.
    bins = sim_model_bins.parse_bins(_lib(tmp_path))
    miss = sim_model_bins.find_miss("XM1 d g s b nfet_03v3 W=80 L=0.5\n", bins)
    assert miss is not None
    assert miss["w_um"] == 80.0
    assert miss["l_um"] == 0.5
    assert miss["nearest_bin"]["wmax_um"] == 50.0


def test_find_miss_ignores_a_width_inside_an_inline_comment(tmp_path):
    bins = sim_model_bins.parse_bins(_lib(tmp_path))
    for marker in ("$", ";"):
        card = f"X4 d g s b nfet_03v3 w=10u l=0.5u {marker} was w=80u\n"
        assert sim_model_bins.find_miss(card, bins) is None, marker
        real = f"X4 d g s b nfet_03v3 w=80u l=0.5u {marker} was w=10u\n"
        miss = sim_model_bins.find_miss(real, bins)
        assert miss is not None, marker
        assert miss["w_um"] == pytest.approx(80.0)


def test_find_miss_reads_a_continued_card_whole(tmp_path):
    bins = sim_model_bins.parse_bins(_lib(tmp_path))
    for first in ("X3 d g s b nfet_03v3 l=0.5u", "X3 d g s b nfet_03v3 l=0.5u $ note"):
        miss = sim_model_bins.find_miss(f"{first}\n+ w=80u\n", bins)
        assert miss is not None, first
        assert miss["instance"] == "X3"
        assert miss["w_um"] == pytest.approx(80.0)


def test_find_miss_skips_a_braced_literal_like_the_culprit_finder(tmp_path):
    # `{...}` is an expression to both scanners (#9229): `w={80u}` used to be
    # evaluated here (it would miss the 50 um bin) but skipped by the culprit
    # finder; skipping is the advisory-safe reading for both.
    bins = sim_model_bins.parse_bins(_lib(tmp_path))
    assert sim_model_bins.find_miss("X3 d g s b nfet_03v3 w={80u} l=1u\n", bins) is None
    assert (
        sim._find_width_ceiling_culprit("X3 d g s b nfet_06v0 w={180u} l=1u\n") is None
    )


def test_iter_mos_cards_reads_m_and_x_cards_with_lowercased_params():
    text = (
        "* X0 d g s b ignored_comment_card w=1u\n"
        ".model plain nmos ( level=1 )\n"
        "R1 a b 1k\n"
        "M1 d g s b NFET_03V3 W=1u L=0.5u\n"
        "X2 d g s b nfet_03v3 w=2u $ w=3u\n"
        "+ L=0.5u m=2\n"
    )
    cards = list(sim_model_bins.iter_mos_cards(text))
    assert [(c.instance, c.model) for c in cards] == [
        ("M1", "NFET_03V3"),
        ("X2", "nfet_03v3"),
    ]
    assert cards[0].params == {"w": "1u", "l": "0.5u"}
    assert cards[1].params == {"w": "2u", "l": "0.5u", "m": "2"}


def test_iter_mos_cards_later_spelling_of_a_param_wins():
    (card,) = sim_model_bins.iter_mos_cards("X1 d g s b nfet_03v3 w=1u W=2u\n")
    assert card.params == {"w": "2u"}
    assert card.geometry("w").um == pytest.approx(2.0)
    assert card.geometry("l") is None


@pytest.mark.parametrize(
    ("raw", "bare_is_um", "metres", "um"),
    [
        ("13", True, 13 * 1e-6, 13.0),
        ("13", False, 13.0, 13 * 1e6),
        ("1e-4", False, 1e-4, 1e-4 * 1e6),
        ("50u", True, 50 * 1e-6, 50 * 1e-6 * 1e6),
        ("'0.5u'", False, 0.5 * 1e-6, 0.5 * 1e-6 * 1e6),
        # Each unit is read off the literal, not converted from the other:
        # these two shift by an ulp under a metres -> um -> metres round trip.
        ("591u", False, 591 * 1e-6, 591 * 1e-6 * 1e6),
        ("225.382u", False, 225.382 * 1e-6, 225.382 * 1e-6 * 1e6),
    ],
)
def test_parse_geometry_reads_each_unit_off_the_literal(raw, bare_is_um, metres, um):
    geometry = sim_model_bins.parse_geometry(raw, bare_is_um=bare_is_um)
    assert geometry is not None
    assert geometry.m == metres
    assert geometry.um == um


@pytest.mark.parametrize("raw", ["{wp}", "{10u}", "wp", "", "1u2"])
def test_parse_geometry_rejects_non_literals(raw):
    assert sim_model_bins.parse_geometry(raw) is None


def test_preflight_names_instance_and_nearest_bin(tmp_path):
    netlist = tmp_path / "n.spice"
    netlist.write_text(
        "X1 d g s b nfet_03v3 w=10u l=1u\nXC d g s b nfet_03v3 w=80u l=1u m=2\n"
    )
    diag = _preflight(str(netlist), _lib(tmp_path))
    assert diag is not None
    assert diag["code"] == "model_bin_range_preflight"
    assert diag["instance"] == "XC"
    assert diag["nearest_bin"]["wmin_um"] == 20.0
    assert "nearest bin" in diag["message"]


def test_preflight_falls_back_to_heuristic_without_bins(tmp_path):
    netlist = tmp_path / "n.spice"
    netlist.write_text("X1 d g s b other_model w=128u l=1u\n")
    for lib in (_lib(tmp_path), None):
        with patch("builtins.open", wraps=open) as opened:
            diag = _preflight(str(netlist), lib)
        assert diag is not None
        assert diag["instance"] == "X1"
        assert "nearest_bin" not in diag
        assert sum(call.args[0] == str(netlist) for call in opened.call_args_list) == 1


@pytest.mark.parametrize("failing_check", ["parse_bins", "find_miss"])
def test_preflight_reuses_netlist_after_bin_error(tmp_path, failing_check):
    netlist = tmp_path / "n.spice"
    netlist.write_text("X1 d g s b nfet_03v3 w=128u l=1u\n")
    lib = _lib(tmp_path)
    with (
        patch.object(sim_model_bins, failing_check, side_effect=ValueError),
        patch("builtins.open", wraps=open) as opened,
    ):
        diag = _preflight(str(netlist), lib)

    assert diag is not None
    assert diag["instance"] == "X1"
    assert diag["w_um"] == 128.0
    assert "nearest_bin" not in diag
    assert sum(call.args[0] == str(netlist) for call in opened.call_args_list) == 1
