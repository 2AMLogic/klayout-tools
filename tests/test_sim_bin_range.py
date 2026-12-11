"""Bin-range culprit selection and preflight warning (issue #4976)."""

from __future__ import annotations

from pathlib import Path

import pytest

from klayout_tools import sim, sim_bin_range, sim_model_bins

_REPO_ROOT = Path(__file__).parent.parent


def _preflight(path, lib=None):
    return sim_bin_range.preflight_with_bins(path, lib, sim._find_width_ceiling_culprit)


@pytest.mark.parametrize(
    ("params", "flagged"),
    [
        ("w=2u nf=64", False),
        ("w=128u nf=64", True),
        ("w=128u nf=1", True),
        ("w=50u nf=450", False),
        ("w=50u m=450", False),
        ("w=128u m=4", False),
        ("w={wp} nf=64", False),
        # Param keys are read case-insensitively (#9229): the uppercase
        # spellings select exactly like the lowercase ones above.
        ("W=128u NF=64", True),
        ("W=128u M=4", False),
    ],
)
def test_find_width_ceiling_culprit_keys_on_w_as_written(params, flagged):
    culprit = sim._find_width_ceiling_culprit(f"X1 d g s b nfet_06v0 {params}\n")
    assert (culprit is not None) is flagged


# --------------------------------------------------------------------------- #
# Bare-vs-suffixed unit rule (issue #5802): a bare (unsuffixed) w literal on
# an X subckt call is micrometres (the sky130 wrapper convention), while a
# bare literal on an M card keeps the SPICE metres reading. Suffixed
# literals are unchanged on both card kinds.
# --------------------------------------------------------------------------- #


def test_bare_w_on_x_subckt_call_reads_micrometres_no_warning():
    # The reporter's case: sky130's primitive-device wrappers take bare um
    # (W=13 means 13 um), which the metres reading inflated 1e6x.
    netlist_text = "XM1 d g s b sky130_fd_pr__nfet_01v8 W=13 L=0.5 nf=2\n"
    assert sim._find_width_ceiling_culprit(netlist_text) is None
    assert sim_model_bins.parse_geometry("13", bare_is_um=True).um == pytest.approx(
        13.0
    )


def test_bare_oversized_w_on_x_subckt_call_still_warns():
    # The advisory is preserved, not suppressed: 150 um is genuinely
    # at/above the ~100 um ceiling even under the um reading.
    culprit = sim._find_width_ceiling_culprit(
        "XM1 d g s b sky130_fd_pr__nfet_01v8 W=150 L=0.5\n"
    )
    assert culprit is not None
    inst_name, _, w_um, _ = culprit
    assert inst_name == "XM1"
    assert w_um == pytest.approx(150.0)


def test_bare_w_on_m_card_keeps_metres_reading():
    # A bare number on a primitive MOS card is metres by SPICE convention:
    # 1e-4 m == 100 um, still at the ceiling.
    culprit = sim._find_width_ceiling_culprit("M1 d g s b nfet_06v0 w=1e-4 l=0.6u\n")
    assert culprit is not None
    assert culprit[2] == pytest.approx(100.0)
    assert sim_model_bins.parse_geometry("1e-4").um == pytest.approx(100.0)


def test_bare_exponential_follows_card_kind():
    # Exponential notation without a suffix is still bare: on an X call it
    # is um as written (1e-3 um is below the ceiling), on an M card it is
    # metres (1e-3 m == 1000 um, flags).
    assert (
        sim._find_width_ceiling_culprit(
            "XM1 d g s b sky130_fd_pr__nfet_01v8 W=1e-3 L=0.5\n"
        )
        is None
    )
    culprit = sim._find_width_ceiling_culprit("M1 d g s b nfet_06v0 w=1e-3 l=0.6u\n")
    assert culprit is not None
    assert culprit[2] == pytest.approx(1000.0)


def test_suffixed_w_on_x_subckt_call_unchanged():
    # Regression guard on #4976/#1214: the suffixed path (every pre-#5802
    # test) keeps today's behaviour byte-for-byte on X instances.
    culprit = sim._find_width_ceiling_culprit("X5 d g s b nfet_06v0 w=128u l=0.6u\n")
    assert culprit is not None
    assert culprit[2] == pytest.approx(128.0)
    assert sim._find_width_ceiling_culprit("X5 d g s b nfet_06v0 w=2u l=0.6u\n") is None


def test_mixed_deck_picks_unit_per_line():
    # One M card (metres) and one X card (um) in the same deck each get
    # their own reading; both land at/above the ceiling and the worst
    # offender is reported at its true width.
    netlist_text = (
        "M1 d g s b nfet_06v0 w=1e-4 l=0.6u\n"
        "X2 d g s b sky130_fd_pr__nfet_01v8 w=150 l=0.15\n"
        "X3 d g s b sky130_fd_pr__nfet_01v8 w=10 l=0.15\n"
    )
    culprit = sim._find_width_ceiling_culprit(netlist_text)
    assert culprit is not None
    assert culprit[0] == "X2"
    assert culprit[2] == pytest.approx(150.0)


def test_shipped_sky130_examples_have_no_width_ceiling_culprit():
    # Reproduction fixtures from issue #5802: the repo's own examples write
    # bare-um widths on sky130 wrapper calls and must not trip the ~100 um
    # advisory (before #5802 they reported w_um of 2e6/1e7).
    for rel in (
        "sim-batch/ring_tb.spice",
        "sim-remote/ring_tb.spice",
        "design-pipeline/ota_5t.spice",
    ):
        netlist_text = (_REPO_ROOT / "examples" / rel).read_text(encoding="utf-8")
        assert sim._find_width_ceiling_culprit(netlist_text) is None, rel


# --------------------------------------------------------------------------- #
# One card reader for the culprit finder and the bin lookup (issue #9229): an
# inline comment is prose, and a ``+`` continuation belongs to its card. With
# no model library at all -- the heuristic path every `klt sim` request takes
# -- the preflight warning and the post-hoc message both go through the
# culprit finder, so each is pinned through its public entry point.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("marker", ["$", ";"])
def test_width_in_an_inline_comment_is_not_the_devices_width(tmp_path, marker):
    # A 10 um device whose comment merely mentions w=180u: no false warning,
    # and no false "likely cause" after a modelname abort.
    netlist = tmp_path / "n.spice"
    netlist.write_text(f"X4 d g s b nfet_06v0 w=10u l=0.5u {marker} was w=180u\n")
    assert sim._find_width_ceiling_culprit(netlist.read_text()) is None
    assert _preflight(str(netlist)) is None
    assert sim._diagnose_modelname_error(str(netlist)) is None


@pytest.mark.parametrize("marker", ["$", ";"])
def test_inline_comment_does_not_hide_the_real_width(marker):
    culprit = sim._find_width_ceiling_culprit(
        f"X4 d g s b nfet_06v0 w=180u l=0.5u {marker} was w=10u\n"
    )
    assert culprit is not None
    assert culprit[0] == "X4"
    assert culprit[2] == pytest.approx(180.0)


def test_plus_continued_width_is_read_with_its_card(tmp_path):
    # The genuine 180 um device written across a continuation used to be
    # invisible here while the bin lookup (which folds) already saw it.
    netlist = tmp_path / "n.spice"
    netlist.write_text("X3 d g s b nfet_06v0 l=0.5u\n+ w=180u\n")
    culprit = sim._find_width_ceiling_culprit(netlist.read_text())
    assert culprit is not None
    assert culprit[0] == "X3"
    assert culprit[2] == pytest.approx(180.0)
    diag = _preflight(str(netlist))
    assert diag is not None
    assert diag["instance"] == "X3"
    assert diag["w_um"] == pytest.approx(180.0)
    post_hoc = sim._diagnose_modelname_error(str(netlist))
    assert post_hoc is not None
    assert "'X3'" in post_hoc


def test_comment_on_a_cards_first_line_does_not_swallow_its_continuation():
    # The comment ends with its physical line: `+ w=180u` is still the card's.
    culprit = sim._find_width_ceiling_culprit(
        "X3 d g s b nfet_06v0 l=0.5u $ note\n+ w=180u\n"
    )
    assert culprit is not None
    assert culprit[2] == pytest.approx(180.0)


def test_continued_m_count_still_exempts_the_card():
    # The `m=` exemption (#1214) sees the folded card, not just its first line.
    netlist_text = "X3 d g s b nfet_06v0 w=180u\n+ l=0.5u m=4\n"
    assert sim._find_width_ceiling_culprit(netlist_text) is None


def test_width_ceiling_preflight_diagnostic(tmp_path):
    netlist = tmp_path / "n.spice"
    netlist.write_text("X1 d g s b nfet_06v0 w=128u l=0.6u nf=64\n")
    diag = _preflight(str(netlist))
    assert diag is not None
    assert diag["severity"] == "warning"
    assert diag["code"] == "model_bin_range_preflight"
    assert diag["instance"] == "X1"
    netlist.write_text("X1 d g s b nfet_06v0 w=2u l=0.6u nf=64\n")
    assert _preflight(str(netlist)) is None
    assert _preflight(str(tmp_path / "no.spice")) is None


def test_width_ceiling_99_um_warns_in_neither_preflight_nor_diagnosis(tmp_path):
    netlist = tmp_path / "n.spice"
    netlist.write_text("X1 d g s b nfet_06v0 w=99 l=0.6u\n")
    assert _preflight(str(netlist)) is None
    assert sim._diagnose_modelname_error(str(netlist)) is None


def test_width_ceiling_100_um_warns_with_the_selecting_threshold(tmp_path):
    netlist = tmp_path / "n.spice"
    netlist.write_text("X1 d g s b nfet_06v0 w=100 l=0.6u\n")
    diag = _preflight(str(netlist))
    assert diag is not None
    assert diag["code"] == "model_bin_range_preflight"
    assert diag["instance"] == "X1"
    assert diag["w_um"] == 100.0
    assert "~100 um" in diag["message"]
    post_hoc = sim._diagnose_modelname_error(str(netlist))
    assert post_hoc is not None
    assert "'X1'" in post_hoc
    assert "w=100u" in post_hoc
    assert "~100 um" in post_hoc


def test_selection_and_both_messages_follow_the_shared_threshold(monkeypatch, tmp_path):
    monkeypatch.setattr(sim_bin_range, "MODEL_WIDTH_CEILING_UM", 50.0)
    netlist_text = (
        "X1 d g s b nfet_06v0 w=60 l=0.6u\nX2 d g s b nfet_06v0 w=40 l=0.6u\n"
    )
    culprit = sim._find_width_ceiling_culprit(netlist_text)
    assert culprit is not None
    assert culprit[:2] == ("X1", "nfet_06v0")
    netlist = tmp_path / "n.spice"
    netlist.write_text(netlist_text)
    diag = _preflight(str(netlist))
    assert diag is not None
    assert diag["instance"] == "X1"
    assert "~50 um" in diag["message"]
    post_hoc = sim._diagnose_modelname_error(str(netlist))
    assert post_hoc is not None
    assert "'X1'" in post_hoc
    assert "~50 um" in post_hoc
