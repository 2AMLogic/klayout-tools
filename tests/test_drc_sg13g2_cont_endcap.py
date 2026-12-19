"""sg13g2 `M1.c1` coverage regression pins (issue #9224).

`M1.c1` -- the 0.05 um Metal1 *endcap* enclosure of Cont in IHP-Open-PDK
v0.3.0's `sg13g2_maximal.drc` -- is not transcribed by the curated deck: the
runset applies it side-specifically (a contact at a Metal1 corner needs the
endcap on at least one of its flush sides, `M1.c`'s 0.00 on the others), which
no `DrcRule` check expresses, and a uniform 0.05 um enclosure would flag the
straight-edge contact the runset allows. The deck discloses the id through
`UNMODELED_RULES` instead, so a `clean` verdict on a corner contact states the
gap itself. The registry-wide pins (other decks, unknown deck) stay beside the
registry's own regression in `test_drc.py`; these are the ones that need a
Cont in the stream, or that `M1.c1` alone must keep on every surface that
publishes `unmodeled_rules`.
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from klayout_tools.decks import get_unmodeled_rules
from klayout_tools.decks.history import deck_info, deck_rules
from klayout_tools.drc import run_drc

#: The registry before issue #9224 (issue #3854's `Pad.*`/`LU.*` ids), spelled
#: out so the disclosure is checked to preserve them, not merely to grow.
_PAD_LATCHUP_UNMODELED_IDS = frozenset(
    (
        "LU.a",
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

#: Issue #9224's reproduction: a 1 um Metal1 (8/0) square with a 0.16 um Cont
#: (6/0) square in its lower-left corner, flush with two adjacent Metal1 edges
#: -- neither side carries the `M1.c1` endcap.
_FLUSH_CORNER_CONT = ((8, 0, 0, 0, 1000, 1000), (6, 0, 0, 0, 160, 160))
#: A bare NWell (31/0) square: no Cont anywhere in the stream.
_NO_CONT = ((31, 0, 0, 0, 2000, 2000),)


def _write(tmp_path, name, boxes) -> str:
    """Write one top cell ``T`` holding ``boxes`` -- ``(layer, datatype, x0,
    y0, x1, y1)`` in dbu at the deck's nominal 0.001 um."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("T")
    for layer, datatype, x0, y0, x1, y1 in boxes:
        top.shapes(layout.layer(layer, datatype)).insert(kdb.Box(x0, y0, x1, y1))
    path = tmp_path / name
    layout.write(str(path))
    return str(path)


def test_flush_corner_cont_reads_clean_and_names_the_omitted_endcap(tmp_path, capsys):
    """The curated `metal1.enclosing.cont.1` is the zero-margin `M1.c`
    containment, so a Cont flush with two adjacent Metal1 edges still exits 0
    `clean` -- and the report names the endcap check it was not measured
    against. Rewritten together with the registry when `M1.c1` is
    transcribed."""
    path = _write(tmp_path, "flush-cont.gds", _FLUSH_CORNER_CONT)

    argv = ["drc", path, "--deck", "sg13g2", "--top", "T", "--format", "json"]
    assert main(argv) == 0
    report = json.loads(capsys.readouterr().out)

    assert report["status"] == "clean"
    assert report["violation_count"] == 0
    assert report["violations"] == []
    coverage = report["coverage"]
    assert "metal1.enclosing.cont.1" in coverage["rules_checked"]
    assert "M1.c1" in coverage["unmodeled_rules"]
    assert "M1.c1" not in coverage["rules_checked"]


@pytest.mark.parametrize(
    ("name", "boxes"),
    [
        pytest.param("no-cont", _NO_CONT, id="no-cont"),
        pytest.param("flush-corner", _FLUSH_CORNER_CONT, id="flush-corner"),
    ],
)
def test_m1_c1_is_disclosed_once_on_every_surface_whatever_the_stream_draws(
    tmp_path, name, boxes
):
    """Deck-static: `M1.c1` is listed exactly once, in the sorted list, with
    every previous entry preserved, whether or not the stream draws a Cont --
    and `klt drc`, `decks.get_unmodeled_rules`, `klt deck info` and `klt deck
    rules` all publish the same list."""
    path = _write(tmp_path, f"{name}.gds", boxes)

    unmodeled = run_drc(str(path), "sg13g2")["coverage"]["unmodeled_rules"]

    assert unmodeled.count("M1.c1") == 1
    assert unmodeled == sorted(set(unmodeled))
    assert _PAD_LATCHUP_UNMODELED_IDS <= set(unmodeled)
    assert unmodeled == get_unmodeled_rules("sg13g2")
    assert unmodeled == deck_info("sg13g2")["decks"][0]["unmodeled_rules"]
    assert unmodeled == deck_rules("sg13g2")["unmodeled_rules"]


@pytest.mark.parametrize("verb", ["info", "rules"])
def test_deck_cli_publishes_m1_c1_as_a_disclosure_only(capsys, verb):
    """`klt deck info` and `klt deck rules` publish the DRC report's list
    unchanged, and `M1.c1` is only ever a coverage disclosure: neither an
    enforced rule id nor the foundry rule any enforced rule cites."""
    expected = get_unmodeled_rules("sg13g2")
    assert expected.count("M1.c1") == 1

    assert main(["deck", verb, "--deck", "sg13g2", "--format", "json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    listed = (
        payload["decks"][0]["unmodeled_rules"]
        if verb == "info"
        else payload["unmodeled_rules"]
    )
    assert listed == expected

    rules = deck_rules("sg13g2")["rules"]
    assert "M1.c1" not in {rule["id"] for rule in rules}
    assert "M1.c1" not in {
        rule["provenance"]["rule_id"] for rule in rules if rule["provenance"]
    }
