"""gf180mcu's butted-diffusion contact enclosure, ``CO.5a``/``CO.5b``
(issue #11309).

``rule_decks/contact.rb``: the N+ diffusion butted against P+ (``ncomp.
interacting(pcomp).not_overlapping(pcomp)``, and mirrored) must enclose every
contact touching it by 0.10 um, euclidian. Until this issue both ids were
disclosed as unmodeled, and a clean curated run passed a contact 0.05 um from
the butting edge.

The fixtures are the issue's, in nm at a 1 nm dbu: one ``Comp`` split at
x = 500 between ``Nplus`` and ``Pplus``, with a 0.22 um contact on either
side of the butting edge. Expected counts are what the unmodified runset
reports (the last test re-runs it where a ``klayout`` binary and a
gf180mcuD install are available). Only the two rules are selected; the
fixtures draw no Metal1, so the rest of the deck has its own findings.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import klayout.rdb as rdb
import pytest

from klayout_tools.decks import DrcRule, get_deck, get_unmodeled_rules, history
from klayout_tools.drc import DrcError, list_deck_rules, run_drc
from klayout_tools.drc_butted_enclosed import validate_butted_enclosed
from klayout_tools.drc_butted_enclosed_spec import ButtedDiffusionSpec
from test_drc_gf180mcu_cut_containment import (
    COMP,
    CONTACT,
    _hits,
    _layout,
    _synthetic_deck,
)

CO5A = "contact.butted_enclosed.nplus.1"
CO5B = "contact.butted_enclosed.pplus.1"
NPLUS, PPLUS = (32, 0), (31, 0)
_BUTTED = (
    (COMP, (0, 0, 1000, 500)),
    (NPLUS, (0, 0, 500, 500)),
    (PPLUS, (500, 0, 1000, 500)),
)
#: (contact box on top of ``_BUTTED``, markers per rule, what the row pins).
_ROWS = [
    pytest.param((230, 140, 450, 360), {CO5A: 1}, id="ncomp-0.05-violate"),
    pytest.param((180, 140, 400, 360), {}, id="ncomp-0.10-clean"),
    pytest.param((550, 140, 770, 360), {CO5B: 1}, id="pcomp-0.05-violate"),
    pytest.param((600, 140, 820, 360), {}, id="pcomp-0.10-clean"),
    pytest.param((400, 140, 620, 360), {}, id="straddling-is-co9"),
    pytest.param((280, 140, 500, 360), {CO5A: 1}, id="on-the-butting-edge"),
    pytest.param((50, 140, 270, 360), {CO5A: 1}, id="0.05-from-comp-edge"),
]
_DBUS = pytest.mark.parametrize("dbu", [0.0005, 0.001, 0.005])
_RULES = [CO5A, CO5B]
_ABSENT = "inapplicable_empty_checked_region"
_NO_INPUT = "no_applicable_geometry"


def _counts(report: dict) -> dict[str, int]:
    return {
        rule: count for rule, count in report["rule_counts"].items() if rule in _RULES
    }


def _run(tmp_path, shapes, dbu=0.001, child=None):
    path = _layout(tmp_path, "butted.gds", shapes, dbu=dbu, child=child)
    return run_drc(path, "gf180mcu", rules=_RULES)


def _inapplicable(report: dict) -> dict[str, str]:
    return {
        entry["id"]: entry["reason"] for entry in report["coverage"]["inapplicable"]
    }


# --- the rules ---------------------------------------------------------------


def test_deck_transcribes_both_ids_and_leaves_the_unmodeled_list():
    rules = {rule.id: rule for rule in get_deck("gf180mcu") if rule.id in _RULES}
    for rule_id, native, implant, other in (
        (CO5A, "CO.5a", NPLUS, PPLUS),
        (CO5B, "CO.5b", PPLUS, NPLUS),
    ):
        rule = rules[rule_id]
        assert (rule.layer, rule.other_layer) == (CONTACT, None)
        assert (rule.check, rule.threshold_dbu, rule.scope) == (
            "butted_enclosed",
            100,
            "7.12 Contact",
        )
        assert rule.region_spec == ButtedDiffusionSpec(COMP, implant, other)
        assert rule.derived_layer is None and rule.report_escapes
        assert rule.provenance is not None
        assert rule.provenance.rule_id == native
        assert rule.provenance.source_path.endswith("rule_decks/contact.rb")
    assert not {"CO.5a", "CO.5b"} & set(get_unmodeled_rules("gf180mcu"))
    # The contact straddling the butting edge is a separate rule.
    assert "CO.9" in get_unmodeled_rules("gf180mcu")


@pytest.mark.parametrize(("contact", "expected"), _ROWS)
def test_fixtures_match_the_runset(tmp_path, contact, expected):
    report = _run(tmp_path, [*_BUTTED, (CONTACT, contact)])
    assert _counts(report) == expected
    for violation in report["violations"]:
        assert violation["rule"] in expected
        assert (violation["layer"], violation["check"]) == (
            "Contact",
            "butted_enclosed",
        )
        assert violation["polygon"]


@_DBUS
@pytest.mark.parametrize(("contact", "expected"), _ROWS)
def test_fixtures_follow_the_database_unit(tmp_path, dbu, contact, expected):
    assert _counts(_run(tmp_path, [*_BUTTED, (CONTACT, contact)], dbu=dbu)) == expected


def test_marker_is_the_contact_edge_and_the_butting_edge(tmp_path):
    (marker,) = _hits(_run(tmp_path, [*_BUTTED, (CONTACT, (230, 140, 450, 360))]), CO5A)
    assert marker["bbox"] == {"left": 450, "bottom": 53, "right": 500, "top": 447}
    assert {tuple(point) for point in marker["polygon"]} == {
        (450, 140),
        (450, 360),
        (500, 447),
        (500, 53),
    }


@pytest.mark.parametrize(
    ("contact", "expected"),
    [((380, 10, 600, 230), 1), ((380, -20, 600, 200), 0)],
    ids=("70 nm corner", "100 nm corner"),
)
def test_co5a_measures_euclidian(tmp_path, contact, expected):
    """``enclosed(..., euclidian)``: beside the end of a butting edge the
    contact is held to the corner distance, with no projection to pair."""
    comp = (COMP, (-1000, -1000, 2000, 1500))
    patch = (600, 300, 900, 500)  # Pplus inside Nplus: its outline is the edge
    nplus = [
        (NPLUS, (-1000, -1000, 600, 1500)),
        (NPLUS, (600, -1000, 2000, 300)),
        (NPLUS, (600, 500, 2000, 1500)),
        (NPLUS, (900, 300, 2000, 500)),
    ]
    shapes = [comp, (PPLUS, patch), *nplus, (CONTACT, contact)]
    assert _counts(_run(tmp_path, shapes)) == ({CO5A: 1} if expected else {})


def test_only_the_implant_that_butts_is_measured(tmp_path):
    """A second Comp island under Nplus alone is not butted: its contact
    0.05 um from the island's edge is ``CO.4``'s, not ``CO.5a``'s."""
    shapes = [
        *_BUTTED,
        (CONTACT, (230, 140, 450, 360)),
        (COMP, (2000, 0, 3000, 500)),
        (NPLUS, (2000, 0, 3000, 500)),
        (CONTACT, (2780, 140, 3000, 360)),
    ]
    assert _counts(_run(tmp_path, shapes)) == {CO5A: 1}


def test_overlapping_implants_are_not_butted(tmp_path):
    """``not_overlapping``: where the two implants share area, the diffusion
    under both is not a butted pair, and the rules have nothing to measure."""
    shapes = [
        (COMP, (0, 0, 1000, 500)),
        (NPLUS, (0, 0, 600, 500)),
        (PPLUS, (400, 0, 1000, 500)),
        (CONTACT, (380, 140, 600, 360)),
    ]
    report = _run(tmp_path, shapes)
    assert not report["violations"]
    assert report["coverage"]["rules_checked"] == []
    assert _inapplicable(report) == {CO5A: _ABSENT, CO5B: _ABSENT}


def test_rules_read_shapes_drawn_in_a_child_cell(tmp_path):
    shapes = [*_BUTTED, (CONTACT, (550, 140, 770, 360))]
    report = _run(tmp_path, shapes, child=([COMP, NPLUS, PPLUS, CONTACT], (0, 0)))
    assert _counts(report) == {CO5B: 1}
    assert report["violations"][0]["source_cell"] == "SUB"


def test_a_cut_over_a_childs_butted_diffusion_is_attributed_to_the_child(tmp_path):
    """The butting edge is the implant's own geometry: a contact drawn in the
    top cell over a butted pair drawn in a child is the child's marker."""
    shapes = [*_BUTTED, (CONTACT, (230, 140, 450, 360))]
    report = _run(tmp_path, shapes, child=([COMP, NPLUS, PPLUS], (0, 0)))
    (marker,) = _hits(report, CO5A)
    assert marker["cell"] == "TOP"
    assert marker["source_cell"] == "SUB"


def test_rules_are_inapplicable_without_a_butted_pair(tmp_path):
    """No Pplus, or no Comp: there is no butted diffusion, nothing to measure,
    and an absent context layer is never a skipped input."""
    contact = (CONTACT, (0, 140, 220, 360))
    for name, shapes in (
        ("no pplus", [(COMP, (0, 0, 1000, 500)), (NPLUS, (0, 0, 1000, 500)), contact]),
        ("no comp", [(NPLUS, (0, 0, 1000, 500)), contact]),
    ):
        report = _run(tmp_path, shapes)
        assert not report["violations"], name
        assert report["coverage"]["rules_checked"] == [], name
        assert _inapplicable(report) == {CO5A: _ABSENT, CO5B: _ABSENT}, name
        assert sorted(report["coverage"]["rules_skipped"]) == sorted(_RULES)


def test_rules_are_inapplicable_without_the_contact_layer(tmp_path):
    report = _run(tmp_path, list(_BUTTED))
    assert report["coverage"]["rules_checked"] == []
    assert _inapplicable(report) == {CO5A: _NO_INPUT, CO5B: _NO_INPUT}


def test_rules_are_listed_with_their_spec_and_layers():
    rows = {row["id"]: row for row in list_deck_rules("gf180mcu")["rules"]}
    assert rows[CO5A]["butted_diffusion"] == {
        "diffusion": "22/0",
        "implant": "32/0",
        "other_implant": "31/0",
    }
    assert rows[CO5B]["butted_diffusion"]["implant"] == "31/0"
    assert (rows[CO5A]["layer_name"], rows[CO5A]["other_layer"]) == ("Contact", None)
    assert rows[CO5A]["threshold_um"] == 0.1
    assert "butted_diffusion" not in rows["contact.separation.poly2.1"]
    deck_rules = {rule["id"]: rule for rule in history.deck_rules("gf180mcu")["rules"]}
    assert deck_rules[CO5A]["layers"] == ["Contact", "Comp", "Nplus", "Pplus"]
    assert deck_rules[CO5B]["provenance"]["rule_id"] == "CO.5b"


# --- engine contract ---------------------------------------------------------


def test_spec_rejects_a_layer_used_twice():
    with pytest.raises(ValueError, match="must differ"):
        ButtedDiffusionSpec(COMP, NPLUS, NPLUS)


def test_validation_passes_a_well_formed_rule():
    by_id = {rule.id: rule for rule in get_deck("gf180mcu")}
    validate_butted_enclosed(by_id[CO5A])
    validate_butted_enclosed(by_id["contact.separation.poly2.1"])
    validate_butted_enclosed(by_id["comp.coverage.1"])


def _rule(**overrides) -> DrcRule:
    fields = dict(
        id="syn.butted_enclosed.x.1",
        description="synthetic",
        layer=(1, 0),
        check="butted_enclosed",
        threshold_dbu=100,
        region_spec=ButtedDiffusionSpec((2, 0), (3, 0), (4, 0)),
    )
    fields.update(overrides)
    return DrcRule(**fields)


_MALFORMED = [
    (_rule(check="enclosed"), "takes no ButtedDiffusionSpec region_spec"),
    (_rule(region_spec=None), "requires a ButtedDiffusionSpec region_spec"),
    (_rule(other_layer=(3, 0)), "rejects other_layer"),
]


@pytest.mark.parametrize(
    ("rule", "message"),
    _MALFORMED,
    ids=("spec on another kind", "no spec", "other_layer"),
)
def test_run_drc_rejects_a_malformed_declaration(
    tmp_path, monkeypatch, rule: DrcRule, message: str
):
    _synthetic_deck(monkeypatch, [rule])
    path = _layout(tmp_path, "syn.gds", [((1, 0), (0, 0, 200, 200))])
    with pytest.raises(DrcError, match=message) as excinfo:
        run_drc(path, "synthetic")
    assert f"rule '{rule.id}'" in str(excinfo.value)


def test_engine_measures_the_cut_against_the_butted_implant(tmp_path, monkeypatch):
    """Layers: 1 the cut, 2 the diffusion, 3 the implant, 4 the other one."""
    _synthetic_deck(monkeypatch, [_rule()])
    diffusion = ((2, 0), (0, 0, 1000, 500))
    implants = [((3, 0), (0, 0, 500, 500)), ((4, 0), (500, 0, 1000, 500))]
    near = [((1, 0), (280, 140, 500, 360))]  # touching the butting edge
    far = [((1, 0), (180, 140, 400, 360))]  # 0.10 um from it
    path = _layout(tmp_path, "near.gds", [diffusion, *implants, *near])
    assert len(_hits(run_drc(path, "synthetic"), "syn.butted_enclosed.x.1")) == 1
    path = _layout(tmp_path, "far.gds", [diffusion, *implants, *far])
    assert not _hits(run_drc(path, "synthetic"), "syn.butted_enclosed.x.1")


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
    counts = {"CO.5a": 0, "CO.5b": 0}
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
@pytest.mark.parametrize(("contact", "expected"), _ROWS)
def test_agrees_with_the_unmodified_runset(tmp_path, contact, expected):
    gds = Path(_layout(tmp_path, "native.gds", [*_BUTTED, (CONTACT, contact)]))
    assert _native_markers(gds, tmp_path / "native.lyrdb") == {
        "CO.5a": expected.get(CO5A, 0),
        "CO.5b": expected.get(CO5B, 0),
    }
