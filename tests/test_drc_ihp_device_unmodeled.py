"""IHP device-level coverage regression pins (issue #10705).

IHP's `sg13g2_maximal.drc` and `sg13cmos5l_maximal.drc` both define the
transistor rules `Act.c`, `Cnt.f`, `pSD.i` and `pSD.j`, which neither curated
deck checks and neither used to disclose; `sg13cmos5l` disclosed nothing at
all, `M1.c1` and `M1.d` included. Each layout in `_BREAKING_FIXTURES` breaks
one of the six rules under both PDK runsets (IHP-Open-PDK v0.3.0 and
ihp-sg13cmos5l `607e18d4`). The curated decks report it `clean`, and the
report has to name the rule it was not measured against.
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from klayout_tools.decks import get_unmodeled_rules
from test_drc_sg13g2_unmodeled import SG13G2_UNMODELED_IDS

#: Every id each deck must disclose, spelled out rather than read back from
#: the registry.
_EXPECTED_IDS = {
    "sg13g2": SG13G2_UNMODELED_IDS,
    "sg13cmos5l": frozenset(("Act.c", "Cnt.f", "M1.c1", "M1.d", "pSD.i", "pSD.j")),
}
_DECKS = sorted(_EXPECTED_IDS)

_ACTIV, _GATPOLY, _CONT, _METAL1 = (1, 0), (5, 0), (6, 0), (8, 0)
_PSD, _NWELL = (14, 0), (31, 0)

#: A 1 x 1 um Activ crossed by a 0.2 um gate, 0.4 um of drain/source each side.
_FET = [
    (_ACTIV, (0, 0, 1000, 1000)),
    (_GATPOLY, (400, -180, 600, 1180)),
]
#: Issue #10705's reproduction: the left extension is 0.10 um, `Act.c` is 0.23.
_SHORT_EXTENSION = [
    (_ACTIV, (0, 0, 1000, 1000)),
    (_GATPOLY, (100, -300, 300, 1300)),
]
#: An NWell and nothing else: no layer any of the six rules reads.
_NWELL_ONLY = [(_NWELL, (0, 0, 2000, 2000))]

#: `(rule id, boxes)`, boxes in dbu at the decks' nominal 0.001 um.
_BREAKING_FIXTURES = [
    pytest.param("Act.c", _SHORT_EXTENSION, id="Act.c"),
    # Cont 0.10 um from the gate, 0.11 required.
    pytest.param(
        "Cnt.f",
        [*_FET, (_CONT, (700, 400, 860, 560)), (_METAL1, (630, 280, 930, 680))],
        id="Cnt.f",
    ),
    # pSD 0.20 um past the PFET gate, 0.30 required.
    pytest.param(
        "pSD.i",
        [
            *_FET,
            (_PSD, (-200, -200, 1200, 1200)),
            (_NWELL, (-1000, -1000, 2000, 2000)),
        ],
        id="pSD.i",
    ),
    # pSD 0.20 um from the NFET gate, 0.30 required.
    pytest.param("pSD.j", [*_FET, (_PSD, (0, 1200, 1000, 2200))], id="pSD.j"),
    # Cont flush with two adjacent Metal1 edges: no 0.05 um endcap.
    pytest.param(
        "M1.c1",
        [
            (_ACTIV, (-500, -500, 1000, 1000)),
            (_CONT, (0, 0, 160, 160)),
            (_METAL1, (0, 0, 1000, 1000)),
        ],
        id="M1.c1",
    ),
    # 0.04 um2 of Metal1, 0.09 required.
    pytest.param("M1.d", [(_METAL1, (0, 0, 200, 200))], id="M1.d"),
]


def _write(path, boxes) -> str:
    """Write one top cell ``T`` holding ``boxes`` to ``path``."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("T")
    for layer, box in boxes:
        top.shapes(layout.layer(*layer)).insert(kdb.Box(*box))
    layout.write(str(path))
    return str(path)


def _cli_json(capsys, *argv) -> dict:
    assert main([*argv, "--format", "json"]) == 0
    return json.loads(capsys.readouterr().out)


@pytest.mark.parametrize("deck", _DECKS)
@pytest.mark.parametrize(("rule_id", "boxes"), _BREAKING_FIXTURES)
def test_layout_breaking_an_unmodeled_rule_reads_clean_and_names_it(
    tmp_path, capsys, deck, rule_id, boxes
):
    """The disclosure adds no check: exit 0, `clean`, zero violations, and the
    broken rule in `unmodeled_rules`. Rewrite together with the registry when
    a deck starts to enforce one of these rules."""
    path = _write(tmp_path / "breaking.gds", boxes)

    report = _cli_json(capsys, "drc", path, "--deck", deck)

    assert report["status"] == "clean"
    assert report["violation_count"] == 0
    assert rule_id in report["coverage"]["unmodeled_rules"]


@pytest.mark.parametrize("deck", _DECKS)
def test_every_surface_publishes_the_exact_ids_whatever_the_stream_draws(
    tmp_path, capsys, deck
):
    """`klt drc` reports the same sorted, duplicate-free list on a gate and on
    a bare NWell, `klt deck info` and `klt deck rules` publish that list, and
    no id in it is a rule the deck enforces or cites."""
    gate = _write(tmp_path / "gate.gds", _SHORT_EXTENSION)
    nwell = _write(tmp_path / "nwell.gds", _NWELL_ONLY)
    expected = sorted(_EXPECTED_IDS[deck])

    for path in (gate, nwell):
        report = _cli_json(capsys, "drc", path, "--deck", deck)
        assert report["coverage"]["unmodeled_rules"] == expected
    info = _cli_json(capsys, "deck", "info", "--deck", deck)
    assert info["decks"][0]["unmodeled_rules"] == expected
    rules = _cli_json(capsys, "deck", "rules", "--deck", deck)
    assert rules["unmodeled_rules"] == expected
    assert get_unmodeled_rules(deck) == expected

    enforced = {rule["id"] for rule in rules["rules"]}
    cited = {r["provenance"]["rule_id"] for r in rules["rules"] if r["provenance"]}
    assert not set(expected) & (enforced | cited)
