"""IHP device-level coverage regression pins (issues #10705, #10737).

IHP's `sg13g2_maximal.drc` and `sg13cmos5l_maximal.drc` both define the
transistor rules `Act.c`, `Cnt.f`, `pSD.i` and `pSD.j` (issue #10705) and
`Gat.c`, `Gat.f`, `Cnt.j`, `pSD.i1` and `pSD.j1` (issue #10737), which
neither curated deck checks and neither used to disclose; `sg13cmos5l`
disclosed nothing at all, `M1.c1` and `M1.d` included. Each layout in
`_BREAKING_FIXTURES` breaks one rule under both PDK runsets (IHP-Open-PDK
v0.3.0 and ihp-sg13cmos5l `607e18d4`). The curated decks report it `clean`,
and the report has to name the rule it was not measured against.

Neither list is the whole remainder: each runset defines many more ids that
its curated deck neither checks nor lists. So both reports also say the list
is partial, in the JSON and in the text form.

`_CMOS5L_FIXTURES` (issue #11846) pins `Act.d`, `OffGrid.Metal1` and `Sal.b`,
which only the `sg13cmos5l` report names.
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
    "sg13cmos5l": frozenset(
        (
            "Act.c",
            "Act.d",
            "Cnt.f",
            "Cnt.j",
            "Gat.c",
            "Gat.f",
            "M1.c1",
            "M1.d",
            "OffGrid.Metal1",
            "pSD.i",
            "pSD.i1",
            "pSD.j",
            "pSD.j1",
            "Sal.b",
        )
    ),
}
_DECKS = sorted(_EXPECTED_IDS)
#: Decks whose disclosure is not described as partial.
_OTHER_DECKS = ("sky130", "gf180mcu")

_ACTIV, _GATPOLY, _CONT, _METAL1 = (1, 0), (5, 0), (6, 0), (8, 0)
_PSD, _NWELL = (14, 0), (31, 0)
_SALBLOCK = (28, 0)
_THICKGATEOX = (44, 0)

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
#: An NWell and nothing else: no layer any of these rules reads.
_NWELL_ONLY = [(_NWELL, (0, 0, 2000, 2000))]
#: A 1.4 x 1.0 um Activ crossed by a 0.45 um gate, for the ThickGateOx rules.
_HV_FET = [
    (_ACTIV, (0, 0, 1400, 1000)),
    (_GATPOLY, (475, -200, 925, 1200)),
]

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
    # The gate overhangs Activ by 0.02 um; `Gat.c` needs a 0.18 um end cap.
    pytest.param(
        "Gat.c",
        [(_ACTIV, (0, 0, 1000, 1000)), (_GATPOLY, (400, -20, 600, 1020))],
        id="Gat.c",
    ),
    # An L-shaped gate: GatPoly on Activ may have no 45 or 90 degree angle.
    pytest.param(
        "Gat.f",
        [
            (_ACTIV, (0, 0, 2000, 2000)),
            (_GATPOLY, (900, -200, 1100, 1100)),
            (_GATPOLY, (900, 900, 2200, 1100)),
        ],
        id="Gat.f",
    ),
    # A Cont where the gate crosses Activ: `Cnt.j` allows none there.
    pytest.param(
        "Cnt.j",
        [
            (_ACTIV, (0, 0, 1000, 1000)),
            (_GATPOLY, (300, -200, 700, 1200)),
            (_CONT, (420, 420, 580, 580)),
            (_METAL1, (300, 300, 700, 700)),
        ],
        id="Cnt.j",
    ),
    # pSD 0.15 um past a PFET gate inside ThickGateOx, 0.40 required.
    pytest.param(
        "pSD.i1",
        [
            *_HV_FET,
            (_PSD, (-400, -350, 1800, 1350)),
            (_NWELL, (-1500, -1500, 2900, 2500)),
            (_THICKGATEOX, (-1500, -1500, 2900, 2500)),
        ],
        id="pSD.i1",
    ),
    # pSD 0.15 um from an NFET gate inside ThickGateOx, 0.40 required.
    pytest.param(
        "pSD.j1",
        [
            *_HV_FET,
            (_PSD, (0, 1350, 1400, 2350)),
            (_THICKGATEOX, (-1000, -1000, 2400, 3350)),
        ],
        id="pSD.j1",
    ),
]

#: Issue #11846's fixtures as `(rule id, boxes, status, exit code, layers
#: without rules)`, boxes in dbu at 0.001 um. The native `sg13cmos5l_maximal.drc`
#: reports each one; the curated deck reads no rule on SalBlock 28/0 at all.
_CMOS5L_FIXTURES = [
    # 0.1156 um2 of Activ, 0.122 required.
    pytest.param("Act.d", [(_ACTIV, (0, 0, 340, 340))], "clean", 0, [], id="Act.d"),
    # Left and right edges 1 nm off the 5 nm grid.
    pytest.param(
        "OffGrid.Metal1",
        [(_METAL1, (1, 0, 1001, 1000))],
        "clean",
        0,
        [],
        id="OffGrid.Metal1",
    ),
    # SalBlock 0.40 um apart, 0.42 required.
    pytest.param(
        "Sal.b",
        [(_SALBLOCK, (0, 0, 1000, 1000)), (_SALBLOCK, (1400, 0, 2400, 1000))],
        "not_checked",
        4,
        ["28/0"],
        id="Sal.b",
    ),
]

#: The text form's statement that the list is partial.
_PARTIAL_WARNING = "this list of unenforced rules is partial"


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


@pytest.mark.parametrize(
    ("rule_id", "boxes", "status", "exit_code", "layers_without_rules"),
    _CMOS5L_FIXTURES,
)
def test_cmos5l_report_names_the_rule_it_did_not_measure(
    tmp_path, capsys, rule_id, boxes, status, exit_code, layers_without_rules
):
    """Issue #11846: zero violations, the status each fixture had before the
    disclosure, and the broken rule in `unmodeled_rules`."""
    path = _write(tmp_path / "breaking.gds", boxes)

    code = main(["drc", path, "--deck", "sg13cmos5l", "--format", "json"])
    report = json.loads(capsys.readouterr().out)

    assert (code, report["status"]) == (exit_code, status)
    assert report["violation_count"] == 0
    coverage = report["coverage"]
    assert coverage["layers_in_stream_without_rules"] == layers_without_rules
    assert rule_id in coverage["unmodeled_rules"]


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


@pytest.mark.parametrize("deck", _DECKS)
def test_report_says_the_list_of_unenforced_rules_is_partial(tmp_path, capsys, deck):
    """Issue #10737: the list names some of the rules the deck leaves out, not
    all of them, so a reader of the JSON alone or of the text alone can tell
    it is partial. The statement is deck-static: the same on a gate and on a
    bare NWell."""
    gate = _write(tmp_path / "gate.gds", _SHORT_EXTENSION)
    nwell = _write(tmp_path / "nwell.gds", _NWELL_ONLY)

    for path in (gate, nwell):
        coverage = _cli_json(capsys, "drc", path, "--deck", deck)["coverage"]
        assert coverage["unmodeled_rules_partial"] is True

        assert main(["drc", path, "--deck", deck, "--format", "text"]) == 0
        lines = capsys.readouterr().out.splitlines()
        (partial,) = [line for line in lines if _PARTIAL_WARNING in line]
        assert partial.startswith("warning: ")
        # Other ids are missing from the list, and the field is named.
        assert "not listed" in partial
        assert "coverage.unmodeled_rules_partial" in partial
        # It qualifies the list, so it follows that warning directly.
        (listed,) = [
            i for i, line in enumerate(lines) if "not enforced by this" in line
        ]
        assert lines.index(partial) == listed + 1


@pytest.mark.parametrize("deck", _OTHER_DECKS)
def test_other_decks_are_not_described_as_partial(tmp_path, capsys, deck):
    """Only the two IHP decks declare a partial list. sky130 and gf180mcu
    carry no such field and print no such warning."""
    path = _write(tmp_path / "nwell.gds", _NWELL_ONLY)

    main(["drc", path, "--deck", deck, "--format", "json"])
    coverage = json.loads(capsys.readouterr().out)["coverage"]
    assert "unmodeled_rules" in coverage
    assert "unmodeled_rules_partial" not in coverage

    main(["drc", path, "--deck", deck, "--format", "text"])
    out = capsys.readouterr().out
    assert _PARTIAL_WARNING not in out
    assert "unmodeled_rules_partial" not in out
