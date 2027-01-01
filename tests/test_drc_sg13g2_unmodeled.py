"""sg13g2 `coverage.unmodeled_rules` regression pins (issues #3854, #9209,
#9224, #9998, #10705, #10737, #12495).

The curated deck discloses the foundry rule ids it does not transcribe, so a
`clean` verdict states its own limits: the pad and latch-up rules (#3854, and
#12495 for `LU.b`, which the main deck's latch-up table defines), the
BEOL rules (#9209) -- via-array spacing, via endcap enclosure, upper-metal
via enclosure, minimum metal area and wide-line spacing, none of which
`DrcRule` can express -- the Metal1 Cont endcap `M1.c1` (#9224, pinned in
detail by `test_drc_sg13g2_cont_endcap.py`), and the DRM rule families issue
#9998 named -- Passiv, seal ring, metal slits, antenna, ThickGateOxide, the
3.3 V gate lengths, net-aware well spacing, top-metal density and the
Activ/GatPoly/TopMetal fillers (streams that break one of them live in
`test_drc_sg13g2_unmodeled_families.py`), and the transistor rules of issues
#10705 and #10737 (streams in `test_drc_ihp_device_unmodeled.py`). Every issue #9998 id
is spelled independently in `helpers/sg13g2_unmodeled_ids.py` from the pinned
IHP-Open-PDK v0.3.0 runsets. The coverage regression moved here from
`test_drc.py` when the BEOL ids joined the list, that file being at its
file-size ratchet ceiling.
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

from helpers.sg13g2_unmodeled_ids import SG13G2_DRM_FAMILY_UNMODELED_IDS
from klayout_tools.cli import main
from klayout_tools.decks import get_unmodeled_rules
from klayout_tools.decks.history import deck_info, deck_rules
from klayout_tools.drc import run_drc

SG13G2_PAD_LATCHUP_UNMODELED_IDS = frozenset(
    (
        "LU.a",
        "LU.b",
        "LU.c",
        "LU.c1",
        "LU.d",
        "LU.d1",
        "Pad.a1",
        "Pad.aR",
        "Pad.bR",
        "Pad.d",
        "Pad.d1R",
        "Pad.dR",
        "Pad.gR",
        "Pad.jR",
        "Pad.kR",
    )
)

#: Every latch-up id the pinned IHP-Open-PDK v0.3.0 runsets emit, by the file
#: under `libs.tech/klayout/tech/drc/rule_decks/` that defines it (issue
#: #12495). The main deck's FEOL table holds `LU.b` alone; the other five
#: exist only in the "extra" runset.
SG13G2_NATIVE_LATCHUP_IDS = {
    "feol/7_2_latchup.drc": frozenset(("LU.b",)),
    "sg13g2_maximal.drc": frozenset(("LU.a", "LU.c", "LU.c1", "LU.d", "LU.d1")),
}

SG13G2_CONT_ENDCAP_UNMODELED_IDS = frozenset(("M1.c1",))

SG13G2_DEVICE_UNMODELED_IDS = frozenset(
    (
        "Act.c",
        "Cnt.f",
        "Cnt.j",
        "Gat.c",
        "Gat.f",
        "pSD.i",
        "pSD.i1",
        "pSD.j",
        "pSD.j1",
    )
)

#: Spelled out from the IHP-Open-PDK v0.3.0 runsets rather than generated, so
#: a typo in the registry cannot be mirrored here.
SG13G2_BEOL_UNMODELED_IDS = frozenset(
    (
        "V1.b1",
        "V2.b1",
        "V3.b1",
        "V4.b1",
        "V1.c1",
        "V2.c1",
        "V3.c1",
        "V4.c1",
        "M2.c",
        "M3.c",
        "M4.c",
        "M5.c",
        "M2.c1",
        "M3.c1",
        "M4.c1",
        "M5.c1",
        "M1.d",
        "M2.d",
        "M3.d",
        "M4.d",
        "M5.d",
        "M1.e",
        "M2.e",
        "M3.e",
        "M4.e",
        "M5.e",
        "M1.f",
        "M2.f",
        "M3.f",
        "M4.f",
        "M5.f",
    )
)

#: The complete disclosure: every id `klt drc --deck sg13g2` must name.
SG13G2_UNMODELED_IDS = (
    SG13G2_PAD_LATCHUP_UNMODELED_IDS
    | SG13G2_BEOL_UNMODELED_IDS
    | SG13G2_CONT_ENDCAP_UNMODELED_IDS
    | SG13G2_DEVICE_UNMODELED_IDS
    | SG13G2_DRM_FAMILY_UNMODELED_IDS
)

#: Metal1 8/0 and Metal2 10/0 plates with a 5 x 5 Via1 (19/0) array on a
#: 0.45 um pitch in both directions. Both gaps are 0.26 um, and `V1.b1`
#: requires at least 0.29 um in one direction.
_VIA_ARRAY = [
    (8, 0, 0.0, 0.0, 6.0, 6.0),
    (10, 0, 0.0, 0.0, 6.0, 6.0),
    *[
        (19, 0, x, y, x + 0.19, y + 0.19)
        for i in range(5)
        for j in range(5)
        for x, y in ((1.0 + 0.45 * i, 1.0 + 0.45 * j),)
    ],
]
#: Two Metal2 10 x 3 um rectangles 0.23 um apart: under `M2.e`'s 0.24 um.
_WIDE_LINES = [
    (10, 0, 0.0, 0.0, 10.0, 3.0),
    (10, 0, 0.0, 3.23, 10.0, 6.23),
]
#: A Via1 flush with one Metal2 edge violates the 0.005 um `M2.c` margin.
#: The `M2.c1` endcap rule appears in every report as deck-wide coverage
#: metadata.
_FLUSH_VIA = [
    (8, 0, 0.0, 0.0, 4.0, 4.0),
    (10, 0, 1.0, 0.0, 3.0, 3.0),
    (19, 0, 1.9, 2.81, 2.09, 3.0),
]


def _layout(rects: list[tuple[int, int, float, float, float, float]]) -> kdb.Layout:
    """One top cell ``T`` holding ``rects`` -- ``(layer, datatype, x0, y0, x1,
    y1)`` in micrometres at the deck's nominal 0.001 um dbu."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("T")
    for layer, datatype, x0, y0, x1, y1 in rects:
        box = kdb.Box(*(round(value * 1000) for value in (x0, y0, x1, y1)))
        top.shapes(layout.layer(layer, datatype)).insert(box)
    return layout


def test_run_drc_sg13g2_coverage_lists_unmodeled_pad_and_latchup_rules(tmp_path):
    """A clean sg13g2 verdict must disclose the un-transcribed `Pad.*`/`LU.*`
    (issues #3854, #12495), BEOL (issue #9209), `M1.c1` (issue #9224) and transistor
    (issues #10705, #10737) runset rules and every DRM family issue #9998 named: the
    exact set, sorted, duplicate-free, deck-static on a stream with no BEOL
    shape, the same list `klt deck info` and `klt deck rules` publish, and
    never an enforced rule; other decks unaffected."""
    path = tmp_path / "sg13g2_unmodeled.gds"
    _layout([(31, 0, 0.0, 0.0, 2.0, 2.0)]).write(str(path))

    report = run_drc(str(path), "sg13g2")
    unmodeled = report["coverage"]["unmodeled_rules"]

    assert report["status"] == "clean"
    assert len(SG13G2_BEOL_UNMODELED_IDS) == 31
    assert len(SG13G2_DRM_FAMILY_UNMODELED_IDS) == 184
    assert unmodeled == sorted(set(unmodeled))
    assert set(unmodeled) == SG13G2_UNMODELED_IDS
    assert len(unmodeled) == 240
    assert {
        "Pad.a1",
        "Pad.d",
        "Pad.jR",
        "LU.a",
        "LU.b",
        "LU.d1",
        "M1.c1",
        "Pas.c",
        "NW.b1",
        "Seal.a_TopMetal2",
        "Seal.b_psd",
        "Seal.d.Cont",
        "Seal.n",
        "Slt.a.M1",
        "Slt.e1_TM2",
        "Slt.i_M5",
        "Ant.a",
        "Ant.f_TopVia1",
        "Ant.i",
        "TGO.f",
        "Gat.a3",
        "Gat.a4",
        "TM1.c",
        "TM2.bR",
        "TM2.d",
        "AFil.g3",
        "GFil.g",
        "TM1Fil.a1",
        "TM2Fil.d",
    } <= set(unmodeled)
    assert unmodeled == get_unmodeled_rules("sg13g2")
    assert unmodeled == deck_info("sg13g2")["decks"][0]["unmodeled_rules"]
    rules = deck_rules("sg13g2")
    assert unmodeled == rules["unmodeled_rules"]
    assert not set(unmodeled) & {rule["id"] for rule in rules["rules"]}
    assert not set(unmodeled) & {
        rule["provenance"]["rule_id"]
        for rule in rules["rules"]
        if rule["provenance"] is not None
    }
    # gf180mcu discloses its own untranscribed remainder (MT30/MSLOT, issue
    # #3796; ESD.*/GR.*, issue #3792); a deck with no recorded remainder still
    # reports none.
    gf = get_unmodeled_rules("gf180mcu")
    assert gf == sorted(gf)
    assert {"ESD.7", "ESD.10", "MT30.1a", "MSLOT.1"} <= set(gf)
    assert not set(gf) & set(unmodeled)
    assert get_unmodeled_rules("no-such-deck") == []


def test_every_native_latchup_id_is_enforced_or_disclosed_never_both():
    """Issue #12495: `LU.b` is defined in a different runset file from its
    five siblings and was in neither list, so a `clean` verdict that named
    the other five read as covering it. Each of the six is accounted for
    exactly once: as a rule the deck enforces (under its own id or as a
    transcribed rule's `provenance.rule_id`) or as an id it discloses."""
    rules = deck_rules("sg13g2")
    enforced = {rule["id"] for rule in rules["rules"]} | {
        rule["provenance"]["rule_id"]
        for rule in rules["rules"]
        if rule["provenance"] is not None
    }
    disclosed = rules["unmodeled_rules"]
    native = sorted(set().union(*SG13G2_NATIVE_LATCHUP_IDS.values()))

    assert native == ["LU.a", "LU.b", "LU.c", "LU.c1", "LU.d", "LU.d1"]
    accounted = {
        rule_id: (rule_id in enforced) + disclosed.count(rule_id) for rule_id in native
    }
    assert accounted == dict.fromkeys(native, 1)


@pytest.mark.parametrize(
    ("name", "rects", "omitted"),
    [
        pytest.param("via-array", _VIA_ARRAY, ("V1.b1",), id="via-array"),
        pytest.param("wide-lines", _WIDE_LINES, ("M2.e",), id="wide-lines"),
        pytest.param("flush-via", _FLUSH_VIA, ("M2.c", "M2.c1"), id="flush-via"),
    ],
)
def test_issue_9209_fixture_reads_clean_and_names_the_omitted_rules(
    tmp_path, capsys, name, rects, omitted
):
    """Each stream issue #9209 reported breaks a foundry rule this deck does
    not model, so `klt drc` still exits 0 with `clean` and zero violations --
    and names the rule it was not measured against. Rewritten together with
    the registry when one of these rules is transcribed."""
    path = tmp_path / f"{name}.gds"
    _layout(rects).write(str(path))

    argv = ["drc", str(path), "--deck", "sg13g2", "--top", "T", "--format", "json"]
    assert main(argv) == 0
    report = json.loads(capsys.readouterr().out)

    assert report["status"] == "clean"
    assert report["violation_count"] == 0
    assert report["violations"] == []
    assert set(omitted) <= set(report["coverage"]["unmodeled_rules"])
    assert not set(omitted) & set(report["coverage"]["rules_checked"])
