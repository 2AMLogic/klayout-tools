"""`adapt_extracted_netlist` reads an ``M`` card's ``+`` lines (#11203).

Before the fix only a card's first physical line was checked, so ``NF=2`` on a
continuation passed and doubled the current, and a card KLayout's writer had
wrapped was refused.
"""

from __future__ import annotations

from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools import asap7_bsimcmg

_CARD = "M1 d g s b nmos_rvt L=0.02U W=0.081U NFIN=3"
_ADAPTED = "N1 d g s b nmos_rvt L=0.02U NFIN=3"


@pytest.mark.parametrize("name", ["NF", "FINGERS", "AS", "AD", "PS", "PD"])
def test_refused_parameter_on_a_continuation_line_names_the_card(name):
    with pytest.raises(ValueError, match=f"carries {name}=.*M1 d g s b"):
        asap7_bsimcmg.adapt_extracted_netlist(f"{_CARD}\n+ {name}=2\n")


@pytest.mark.parametrize(
    "between",
    [
        "* note",
        "  * indented note",
        "",
        "$ note",
        "$glued",
        "# note",
        "// note",
        "; note",
    ],
)
def test_comment_and_blank_lines_do_not_end_a_card(between):
    text = f"{_CARD}\n{between}\n+ NF=2\n"
    with pytest.raises(ValueError, match="carries NF="):
        asap7_bsimcmg.adapt_extracted_netlist(text)


def test_comment_lines_inside_a_wrapped_card_follow_the_n_line():
    text = (
        "M1 d g s b\n* first\n\n  + nmos_rvt L=0.02U\n* second\n+NFIN=3\n"
        "* trailing\n.ENDS\n"
    )
    assert asap7_bsimcmg.adapt_extracted_netlist(text) == (
        f"{_ADAPTED}\n* first\n\n* second\n* trailing\n.ENDS\n"
    )


@pytest.mark.parametrize(
    "text",
    [
        "M1 d g s b nmos_rvt ; first\n+ L=0.02U NFIN=3 ; last",
        "M1 d g s b nmos_rvt L=0.02U NFIN=3\n+ $ NF=2 is commented out",
        "m1 d g s b\n+ nmos_rvt L=0.02U NFIN=3",
    ],
)
def test_inline_comments_on_a_wrapped_card_are_not_parameters(text):
    assert asap7_bsimcmg.adapt_extracted_netlist(text) == _ADAPTED


def _klayout_wrapped(card: str, path: Path) -> str:
    """``card`` as KLayout's SPICE writer emits it."""

    class _Delegate(kdb.NetlistSpiceWriterDelegate):
        def write_header(self) -> None:
            self.emit_line(card)

    delegate = _Delegate()
    kdb.Netlist().write(str(path), kdb.NetlistSpiceWriter(delegate))
    return path.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "nets",
    [
        # Only NFIN= wraps.
        ["drain_net_a", "gate_net_bb", "source_netc", "bulk_net_dd"],
        # Nodes wrap too.
        [f"a_rather_long_{t}_net_name" for t in "dgsb"],
        # Nothing fits beside the name, so it stands alone on the first line.
        ["d" * 90, "g" * 90, "\\$13", "VDD$1"],
    ],
)
def test_card_wrapped_by_klayout_adapts_like_its_single_line_form(tmp_path, nets):
    card = f"M$1 {' '.join(nets)} nmos_rvt L=0.02U W=0.081U NFIN=3"
    wrapped = _klayout_wrapped(card, tmp_path / "wrapped.spice")
    assert "\n+ " in wrapped
    assert asap7_bsimcmg.adapt_extracted_netlist(wrapped) == (
        asap7_bsimcmg.adapt_extracted_netlist(card + "\n")
    )


def test_lines_outside_a_wrapped_m_card_are_unchanged():
    head = "* header\n\n.SUBCKT X d g\n+ s b\nR1 d s 1k\n* note\n+ m=2\n"
    tail = "  * after\nX1 d g s b\n+ child NF=2\n.ENDS\n"
    out = asap7_bsimcmg.adapt_extracted_netlist(f"{head}{_CARD}\n{tail}")
    assert out == f"{head}{_ADAPTED}\n{tail}"


def test_wrapped_card_at_end_of_text_without_a_newline():
    text = "M1 d g s b nmos_rvt L=0.02U W=0.081U\n  + NFIN=3"
    assert asap7_bsimcmg.adapt_extracted_netlist(text) == _ADAPTED


@pytest.mark.parametrize("text", ["", "* only a comment\n\n; and another\n"])
def test_text_with_no_cards_passes_through(text):
    assert asap7_bsimcmg.adapt_extracted_netlist(text) == text
