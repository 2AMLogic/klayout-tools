"""gf180mcu's Metal1 end-of-line contact rules, ``CO.6a``/``CO.6b`` (issue #11309).

``rule_decks/contact.rb``: ``CO.6a`` holds a contact at the end of a Metal1
line at most 0.34 um wide (sides at least 0.24 um long) to 0.06 um of Metal1
past it; ``CO.6b`` is via.rb's ``Vn.3d`` on ``contact.not(sramcore)``, a side
under 0.04 um putting 0.06 um on the adjacent sides. Until this issue both
were disclosed as unmodeled (issue #3968), and a clean curated run passed a
contact 0.03 um from such a line's end.

The fixtures are the issue's, plus the bounds the runset's exclusive limits
set: nm boxes at a 1 nm dbu, one 0.22 um contact at the origin. The expected
counts are what the unmodified runset reports (the last test re-runs it
where a ``klayout`` binary and a gf180mcuD install are available). Only the
two rules are selected: the fixtures draw no COMP, so the rest of the deck
has its own findings on them.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import klayout.rdb as rdb
import pytest

from helpers.pdk_install_fixtures import make_install
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.decks import DrcRule
from klayout_tools.decks.gf180mcu import DECK, UNMODELED_RULES
from klayout_tools.drc import DrcError, list_deck_rules, run_drc
from klayout_tools.drc_eol_overlap import (
    EolOverlapSpec,
)
from klayout_tools.drc_eol_overlap import (
    validate as validate_eol_overlap,
)
from klayout_tools.drc_via_side_overlap import ViaSideOverlapSpec
from klayout_tools.gen import generate
from test_drc_gf180mcu_cut_containment import (
    CONTACT,
    M1,
    SRAMCORE,
    _hits,
    _layout,
    _synthetic_deck,
)

CO6A = "metal1.eol_overlap.contact.1"
CO6B = "metal1.via_side_overlap.contact.1"
_CUT = (CONTACT, (0, 0, 220, 220))
_LINE = (M1, (-1000, -40, 250, 260))  # 0.30 wide, 0.04 side margins, 0.03 past
#: (fixture, shapes beside the contact, markers per rule, what the row pins).
_ROWS = [
    pytest.param([_LINE], {CO6A: 1, CO6B: 2}, id="issue-eol-violate"),
    pytest.param([(M1, (-1000, -40, 280, 260))], {}, id="issue-eol-0.06"),
    pytest.param([(M1, (-1000, -290, 250, 510))], {}, id="issue-0.80-strap"),
    pytest.param([(M1, (-20, -30, 1000, 1000))], {CO6B: 1}, id="issue-adjacent"),
    pytest.param(
        [_LINE, (SRAMCORE, (-500, -500, 1500, 1500))],
        {CO6A: 1},
        id="issue-sramcore",
    ),
    pytest.param([(M1, (-1000, -60, 250, 280))], {}, id="line-0.34-exact"),
    pytest.param([(M1, (-1000, -65, 250, 285))], {}, id="line-0.35"),
    pytest.param([(M1, (-1000, -40, 279, 260))], {CO6A: 1}, id="end-0.059"),
    pytest.param([(M1, (-40, -1000, 260, 250))], {CO6A: 1, CO6B: 2}, id="vertical"),
    pytest.param([(M1, (-1000, -40, 100, 260))], {}, id="escape-is-co6"),
    pytest.param([(M1, (-40, -40, 250, 260))], {CO6B: 2}, id="stub-no-end-edge"),
    pytest.param([(M1, (10, 10, 210, 210))], {}, id="no-side-0.24-long"),
    pytest.param([(M1, (0, 0, 230, 260))], {CO6A: 2, CO6B: 1}, id="short-sides"),
    pytest.param([(M1, (-20, -30, 1000, 270))], {CO6A: 1, CO6B: 1}, id="joined"),
]
#: The runset's 0.002 um corner tolerance and 0.001 um marker enlargement
#: are whole units on these grids; the 5 nm grid is the last test's.
pytestmark = pytest.mark.usefixtures("pdk_isolation")

_DBUS = pytest.mark.parametrize("dbu", [0.0005, 0.001])
_RULES = [CO6A, CO6B]
_CHECKS = {CO6A: "eol_overlap", CO6B: "via_side_overlap"}


def _counts(report: dict) -> dict[str, int]:
    return {
        rule: count for rule, count in report["rule_counts"].items() if rule in _RULES
    }


def _run(tmp_path, shapes, dbu=0.001, child=None):
    path = _layout(tmp_path, "eol.gds", [_CUT, *shapes], dbu=dbu, child=child)
    return run_drc(path, "gf180mcu", rules=_RULES)


# --- the rules ---------------------------------------------------------------


def test_deck_transcribes_both_ids_and_leaves_the_unmodeled_list():
    by_id = {rule.id: rule for rule in DECK}
    co6a, co6b = by_id[CO6A], by_id[CO6B]
    assert (co6a.layer, co6a.other_layer) == (M1, CONTACT)
    assert (co6a.check, co6a.threshold_dbu, co6a.scope) == (
        "eol_overlap",
        60,
        "7.12 Contact",
    )
    assert co6a.eol_overlap_spec == EolOverlapSpec(340, 240, 340)
    assert co6a.other_layer_subtract == ()
    assert (co6b.check, co6b.threshold_dbu) == ("via_side_overlap", 60)
    assert co6b.via_side_overlap_spec == ViaSideOverlapSpec(40, 0.001)
    assert co6b.other_layer_subtract == (SRAMCORE,)  # `contact.not(sramcore)`
    for rule, native in ((co6a, "CO.6a"), (co6b, "CO.6b")):
        assert rule.provenance is not None
        assert rule.provenance.rule_id == native
        assert rule.provenance.source_path.endswith("rule_decks/contact.rb")
    assert not {"CO.6a", "CO.6b"} & set(UNMODELED_RULES)
    # The via end-of-line companions stay disclosed.
    assert {"V1.3c", "V4.4b"} <= set(UNMODELED_RULES)


@pytest.mark.parametrize(("shapes", "expected"), _ROWS)
def test_fixtures_match_the_runset(tmp_path, shapes, expected):
    report = _run(tmp_path, shapes)
    assert _counts(report) == expected
    assert report["coverage"]["rules_checked"] == _RULES
    for violation in report["violations"]:
        assert violation["rule"] in expected
        assert violation["layer"] == "Metal1"
        assert violation["check"] == _CHECKS[violation["rule"]]
        assert violation["polygon"]


@_DBUS
@pytest.mark.parametrize(("shapes", "expected"), _ROWS)
def test_fixtures_follow_the_database_unit(tmp_path, dbu, shapes, expected):
    assert _counts(_run(tmp_path, shapes, dbu=dbu)) == expected


def test_on_a_5nm_grid_the_enlargement_rounds_to_nothing(tmp_path):
    """``0.001.um`` is no whole unit on a 5 nm grid, so ``CO.6b`` keeps the
    ``Vn.3d`` markers there: the cut and the strip above it stay two. The
    runset itself reports nothing on that grid -- its ``0.002.um`` corner
    extension rounds to zero and empties its operand -- where this engine
    keeps checking with a one-unit tolerance, as the via rules do."""
    shapes = [(M1, (-20, -30, 1000, 270))]
    assert _counts(_run(tmp_path, shapes, dbu=0.005)) == {CO6A: 1, CO6B: 2}
    assert _counts(_run(tmp_path, [_LINE], dbu=0.005)) == {CO6A: 1, CO6B: 2}


def test_co6a_marker_is_the_contact_edge_facing_the_line_end(tmp_path):
    (marker,) = _hits(_run(tmp_path, [_LINE]), CO6A)
    # The contact's right edge and the line's end edge, 0.03 um apart.
    assert marker["bbox"] == {"left": 220, "bottom": 0, "right": 250, "top": 220}
    assert {tuple(point) for point in marker["polygon"]} == {
        (220, 0),
        (220, 220),
        (250, 220),
        (250, 0),
    }


def test_co6b_markers_are_the_enlarged_strips_beside_the_short_end(tmp_path):
    """The runset's ``l1``: the strips between the cut's top and bottom sides
    and the Metal1 edges 0.04 um away, grown by its ``.polygons(0.001.um)``."""
    assert [hit["bbox"] for hit in _hits(_run(tmp_path, [_LINE]), CO6B)] == [
        {"left": -1, "bottom": -41, "right": 221, "top": 1},
        {"left": -1, "bottom": 219, "right": 221, "top": 261},
    ]


def test_co6b_joins_a_short_adjacent_side_to_its_cut(tmp_path, monkeypatch):
    """Sides 0.02 and 0.03 trigger and meet, so ``l2`` is the whole cut; the
    top side is 0.05 um from Metal1, so ``l1`` is the strip above it. The
    strip's enlargement reaches the cut and the runset's ``l1.or(l2)`` is
    one marker, where ``Vn.3d``'s unenlarged form reports two."""
    shapes = [(M1, (-20, -30, 1000, 270))]
    (marker,) = _hits(_run(tmp_path, shapes), CO6B)
    assert marker["bbox"] == {"left": -1, "bottom": 0, "right": 221, "top": 271}

    unenlarged = DrcRule(
        id=CO6B,
        description="the Vn.3d form",
        layer=M1,
        other_layer=CONTACT,
        check="via_side_overlap",
        threshold_dbu=60,
        via_side_overlap_spec=ViaSideOverlapSpec(trigger_dbu=40),
        other_layer_subtract=(SRAMCORE,),
    )
    _synthetic_deck(monkeypatch, [unenlarged])
    path = _layout(tmp_path, "two.gds", [_CUT, *shapes])
    assert len(_hits(run_drc(path, "synthetic"), CO6B)) == 2


def test_co6a_reads_drawn_metal1_alone_like_co6(tmp_path):
    """The runset's ``metal1`` includes dummy Metal1 (34/4); the deck reads
    the drawn layer only, as ``CO.6`` does, so a line completed by dummy
    still reports here."""
    dummy = ((34, 4), (250, -40, 280, 260))
    assert _counts(_run(tmp_path, [_LINE, dummy])) == {CO6A: 1, CO6B: 2}


def test_co6b_sramcore_is_a_clipped_operand_not_a_skip(tmp_path):
    """The carve is geometric: a marker over the contact's right 100 nm
    leaves its left part, now 0.13 um from the line's end."""
    report = _run(tmp_path, [_LINE, (SRAMCORE, (120, -500, 1500, 1500))])
    assert _counts(report) == {CO6A: 1}
    coverage = report["coverage"]
    assert "108/5" in coverage["deck_layers"]
    assert "108/5" in coverage["layers_checked"]


def test_rules_read_shapes_drawn_in_a_child_cell(tmp_path):
    report = _run(tmp_path, [_LINE], child=([M1, CONTACT], (0, 0)))
    assert _counts(report) == {CO6A: 1, CO6B: 2}
    assert {hit["source_cell"] for hit in report["violations"]} == {"SUB"}


@pytest.mark.parametrize("absent", [M1, CONTACT], ids=("metal1", "contact"))
def test_rules_are_inapplicable_without_an_input(tmp_path, absent):
    shapes = [shape for shape in (_CUT, _LINE) if shape[0] != absent]
    report = run_drc(_layout(tmp_path, "eol.gds", shapes), "gf180mcu", rules=_RULES)
    assert not report["violations"]
    coverage = report["coverage"]
    assert coverage["rules_checked"] == []
    assert sorted(coverage["rules_skipped"]) == sorted(_RULES)
    assert {entry["id"] for entry in coverage["inapplicable"]} == set(_RULES)
    assert {entry["reason"] for entry in coverage["inapplicable"]} == {
        "no_applicable_geometry"
    }


def test_rules_are_listed_with_their_specs():
    rows = {row["id"]: row for row in list_deck_rules("gf180mcu")["rules"]}
    co6a, co6b = rows[CO6A], rows[CO6B]
    assert (co6a["layer_name"], co6a["other_layer_name"]) == ("Metal1", "Contact")
    assert co6a["threshold_um"] == 0.06
    assert co6a["eol_overlap"] == {
        "narrow_width_um": 0.34,
        "side_length_um": 0.24,
        "eol_length_um": 0.34,
    }
    assert co6b["via_side_overlap"] == {"trigger_um": 0.04, "marker_enlarge_um": 0.001}
    assert "eol_overlap" not in co6b and "via_side_overlap" not in co6a
    # The via rules' entries are unchanged by the new field.
    assert rows["metal1.via_side_overlap.via1.1"]["via_side_overlap"] == {
        "trigger_um": 0.04
    }


# --- engine contract ---------------------------------------------------------


def test_spec_rejects_a_non_positive_length():
    fields = tuple(EolOverlapSpec.__dataclass_fields__)
    for field in fields:
        lengths = dict.fromkeys(fields, 1)
        with pytest.raises(ValueError, match=f"{field} must be positive"):
            EolOverlapSpec(**{**lengths, field: 0})
    with pytest.raises(ValueError, match="marker_enlarge_um must not be negative"):
        ViaSideOverlapSpec(trigger_dbu=40, marker_enlarge_um=-0.001)


def test_validation_passes_a_well_formed_rule():
    by_id = {rule.id: rule for rule in DECK}
    validate_eol_overlap(by_id[CO6A])
    validate_eol_overlap(by_id[CO6B])
    validate_eol_overlap(by_id["metal1.enclosing.contact.1"])


_MALFORMED = [
    (
        DrcRule(
            id="x.enclosing.contact.1",
            description="spec on another check kind",
            layer=M1,
            other_layer=CONTACT,
            check="enclosing",
            threshold_dbu=60,
            eol_overlap_spec=EolOverlapSpec(340, 240, 340),
        ),
        "only valid on 'eol_overlap' checks, not 'enclosing'",
    ),
    (
        DrcRule(
            id="x.eol_overlap.contact.1",
            description="check kind without a spec",
            layer=M1,
            other_layer=CONTACT,
            check="eol_overlap",
            threshold_dbu=60,
        ),
        "requires eol_overlap_spec",
    ),
    (
        DrcRule(
            id="x.eol_overlap.contact.1",
            description="no cut layer",
            layer=M1,
            check="eol_overlap",
            threshold_dbu=60,
            eol_overlap_spec=EolOverlapSpec(340, 240, 340),
        ),
        "requires other_layer",
    ),
]


@pytest.mark.parametrize(
    ("rule", "message"), _MALFORMED, ids=[rule.id for rule, _ in _MALFORMED]
)
def test_run_drc_rejects_a_malformed_declaration(
    tmp_path, monkeypatch, rule: DrcRule, message: str
):
    _synthetic_deck(monkeypatch, [rule])
    path = _layout(tmp_path, "malformed.gds", [_CUT, _LINE])
    with pytest.raises(DrcError, match=message) as excinfo:
        run_drc(path, "synthetic")
    assert f"rule '{rule.id}'" in str(excinfo.value)


# --- generated geometry ------------------------------------------------------


@pytest.fixture()
def gf180mcu_root(tmp_path):
    return make_install(tmp_path / "pdk_install", "gf180mcuD", assets=("libs_ref",))


@pytest.mark.parametrize(
    ("generator", "params", "has_contact"),
    [
        ("mos_array", {}, True),
        ("diff_pair", {"splits": 1}, True),
        ("spiral_inductor", {"shape": "square"}, False),
    ],
    ids=("mos_array", "diff_pair", "spiral_inductor"),
)
def test_generated_devices_clear_the_rules(
    tmp_path, gf180mcu_root, generator, params, has_contact
):
    """Every generated S/D contact sits on a Metal1 pad well past any line
    end: the rules run on that geometry and find nothing, as the foundry
    runset does. The spiral lands on vias alone, so there they have no cut."""
    output = tmp_path / f"{generator}.gds"
    generate(
        {
            "generator": generator,
            "pdk": {"variant": "gf180mcuD", "root": str(gf180mcu_root)},
            "params": params,
            "options": {"output": str(output)},
        }
    )
    report = run_drc(str(output), "gf180mcu", rules=_RULES)
    assert not report["violations"], report["rule_counts"]
    checked = sorted(report["coverage"]["rules_checked"])
    assert checked == (sorted(_RULES) if has_contact else [])


# --- the unmodified runset ---------------------------------------------------

_NATIVE_MAIN = Path.home() / ".ciel/gf180mcuD/libs.tech/klayout/tech/drc/gf180mcu.drc"


def _native_markers(gds: Path, report: Path) -> dict[str, int]:
    subprocess.run(
        [
            "klayout",
            "-b",
            "-r",
            str(_NATIVE_MAIN),
            "-rd",
            f"input={gds}",
            "-rd",
            f"report={report}",
            "-rd",
            "variant=D",
            "-rd",
            "decks=contact",
            "-rd",
            "threads=1",
            "-rd",
            "workers=1",
            "-rd",
            "run_mode=flat",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    database = rdb.ReportDatabase("drc")
    database.load(str(report))
    counts = {"CO.6a": 0, "CO.6b": 0}
    for category in database.each_category():
        if category.name() in counts:
            counts[category.name()] = sum(
                1 for _ in database.each_item_per_category(category.rdb_id())
            )
    return counts


@pytest.mark.skipif(
    shutil.which("klayout") is None or not _NATIVE_MAIN.is_file(),
    reason="needs the klayout binary and a gf180mcuD install under ~/.ciel",
)
@pytest.mark.parametrize(("shapes", "expected"), _ROWS)
def test_agrees_with_the_unmodified_runset(tmp_path, shapes, expected):
    gds = Path(_layout(tmp_path, "native.gds", [_CUT, *shapes]))
    native = _native_markers(gds, tmp_path / "native.lyrdb")
    assert native == {
        "CO.6a": expected.get(CO6A, 0),
        "CO.6b": expected.get(CO6B, 0),
    }
