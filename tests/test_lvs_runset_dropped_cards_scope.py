"""Scope and card-order cases of the ``reference.ideal_passives`` ``"short"``
join (issue #11087): port names reused across ``.subckt``s, which is the norm
for the cells of one reference, and nodes a binding writes into the owning
circuit. The rest of the join is pinned by
``tests/test_lvs_runset_dropped_cards.py``.
"""

from __future__ import annotations

import pytest

import test_lvs_runset_dropped_cards as dc

tmp_path = dc.tmp_path

_EARLIER = (
    ".subckt INV in out vss\nM1 out in vss vss sg13_lv_nmos w=1u l=0.13u\n.ends\n"
)


@pytest.mark.parametrize("card", ["Rs n1 vss 5", "Rs vss n1 5"])
def test_a_port_survives_when_an_earlier_subckt_declares_its_name(tmp_path, card):
    owner = f".subckt BUF in out vss\n{card}\nX1 in n1 vss INV\n.ends\n"
    settled = dc._settle(_EARLIER + owner, {"BUF": {"Rs": dc.SHORT}}, tmp_path)
    assert settled.text == _EARLIER + owner.replace(card + "\n", "\n").replace(
        "X1 in n1 vss", "X1 in vss vss"
    )


def test_two_ports_are_refused_when_an_earlier_subckt_declares_both(tmp_path):
    error = dc._refused(
        ".subckt INV a b\n.ends\n.subckt BUF a b\nRs a b 5\n.ends\n",
        {"BUF": {"Rs": dc.SHORT}},
        tmp_path,
    )
    assert 'line 4, circuit BUF, Rs (R): drop "short" would join' in error


@pytest.mark.parametrize(
    "cards", [("Rs n1 sub 5", "R2 a sub 1k"), ("R2 a sub 1k", "Rs n1 sub 5")]
)
def test_a_join_renames_a_bound_substrate_wherever_the_card_sits(tmp_path, cards):
    source = ".subckt T a sub\n" + "\n".join(cards) + "\n.ends\n"
    entries = {"T": {"Rs": dc.SHORT, "R2": {**dc.RESISTOR, "substrate": "n1"}}}
    settled = dc._settle(source, entries, tmp_path)
    assert "R2 a sub sub rppd" in settled.text and "n1" not in settled.text
    assert settled.dropped[0]["details"]["joined"] is True
