"""sky130 implant / npc deck rules (issue #2934, phase C).

`klt gen` draws nsdm (93/44), psdm (94/20) and npc (95/20); the curated deck
checks their plain-layer width/spacing rules and discloses the compound rules
it cannot evaluate through `coverage.unmodeled_rules`.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from klayout_tools.drc import run_drc


def _layout(boxes: list[tuple[tuple[int, int], kdb.Box]]) -> kdb.Layout:
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    for (layer, datatype), box in boxes:
        li = layout.layer(layer, datatype)
        top.shapes(li).insert(box)
    return layout


NPC = (95, 20)
NSDM = (93, 44)
PSDM = (94, 20)


@pytest.mark.parametrize(
    ("layer", "rule", "ok_size", "bad_size"),
    [
        (NPC, "npc.width.1", 270, 260),
        (NSDM, "nsdm.width.1", 380, 370),
        (PSDM, "psdm.width.1", 380, 370),
    ],
)
def test_implant_width_rules(tmp_path, layer, rule, ok_size, bad_size):
    for size, expected in ((ok_size, 0), (bad_size, 1)):
        path = tmp_path / f"w{size}.gds"
        _layout([(layer, kdb.Box(0, 0, 2000, size))]).write(str(path))
        report = run_drc(str(path), "sky130")
        assert report["rule_counts"].get(rule, 0) == expected, report["rule_counts"]


@pytest.mark.parametrize(
    ("layer", "rule", "ok_gap", "bad_gap"),
    [
        (NPC, "npc.space.1", 270, 260),
        (NSDM, "nsdm.space.1", 380, 370),
        (PSDM, "psdm.space.1", 380, 370),
    ],
)
def test_implant_spacing_rules(tmp_path, layer, rule, ok_gap, bad_gap):
    for gap, expected in ((ok_gap, 0), (bad_gap, 1)):
        path = tmp_path / f"s{gap}.gds"
        _layout(
            [
                (layer, kdb.Box(0, 0, 1000, 1000)),
                (layer, kdb.Box(1000 + gap, 0, 2000 + gap, 1000)),
            ]
        ).write(str(path))
        report = run_drc(str(path), "sky130")
        assert report["rule_counts"].get(rule, 0) == expected, report["rule_counts"]


def test_unmodeled_implant_rules_are_disclosed(tmp_path):
    path = tmp_path / "x.gds"
    _layout([(NSDM, kdb.Box(0, 0, 1000, 1000))]).write(str(path))
    unmodeled = set(run_drc(str(path), "sky130")["coverage"]["unmodeled_rules"])
    assert {"n/psdm.5a", "n/psdm.5b", "difftap.8", "difftap.9"} <= unmodeled
    assert {"difftap.11", "npc.4"} <= unmodeled
    # Issue #9037: difftap.10 is transcribed as tap.enclosed.nwell.1.
    assert "difftap.10" not in unmodeled


# Issue #9037: sky130.lydrc's difftap.10,
#   nwell.enclosing(tap.not(uhvi).and(nsdm), 0.18, euclidian)
# -> "difftap.10 : min. n+tap enclosure by nwell : 0.18um", transcribed as
# tap.enclosed.nwell.1 over the tap polygons that overlap nsdm.
NWELL = (64, 20)
WELL_TIE_RULE = "tap.enclosed.nwell.1"


def _well_tie(enclosure_dbu, implant=NSDM, with_well=True):
    """An n+ tap inset ``enclosure_dbu`` from its Nwell's right edge, the
    implant drawn 0.125um past it; a 2um Nwell at the origin."""
    tap = kdb.Box(500, 500, 2000 - enclosure_dbu, 1500)
    boxes = [(NWELL, kdb.Box(0, 0, 2000, 2000))] if with_well else []
    if implant is not None:
        boxes.append((implant, tap.enlarged(125, 125)))
    return boxes + [(TAP, tap)]


@pytest.mark.parametrize(("enclosure_dbu", "expected"), [(180, 0), (175, 1)])
def test_nwell_must_enclose_an_nplus_tap_by_018um(tmp_path, enclosure_dbu, expected):
    path = tmp_path / f"tie_{enclosure_dbu}.gds"
    _layout(_well_tie(enclosure_dbu)).write(str(path))

    report = run_drc(str(path), "sky130")

    assert report["rule_counts"].get(WELL_TIE_RULE, 0) == expected, report[
        "rule_counts"
    ]
    assert WELL_TIE_RULE not in report["coverage"]["rules_skipped"]


def test_well_tie_rule_cites_difftap_10():
    from klayout_tools.decks import get_deck

    (rule,) = [r for r in get_deck("sky130") if r.id == WELL_TIE_RULE]

    assert rule.check == "enclosed" and rule.threshold_dbu == 180
    assert rule.layer == TAP and rule.other_layer == NWELL
    assert rule.derived_layer.base == TAP
    assert rule.derived_layer.intersect_with == NSDM
    assert rule.derived_layer.mode == "overlapping"
    assert rule.provenance.rule_id == "difftap.10"
    assert rule.provenance.source_path == "sky130/klayout/sky130.lydrc"


def test_tap_with_no_implant_over_it_is_not_a_well_tie(tmp_path):
    path = tmp_path / "bare.gds"
    _layout(_well_tie(175, implant=None)).write(str(path))

    report = run_drc(str(path), "sky130")

    assert report["rule_counts"].get(WELL_TIE_RULE, 0) == 0


def test_ptap_in_nwell_is_not_the_nplus_tie_rule(tmp_path):
    """The p+ counterpart is difftap.8, which stays unmodeled."""
    path = tmp_path / "ptap.gds"
    boxes = _well_tie(175, implant=PSDM)
    # nsdm is drawn elsewhere, so the rule runs; the tap is not under it.
    boxes.append((NSDM, kdb.Box(3000, 0, 4000, 1000)))
    _layout(boxes).write(str(path))

    report = run_drc(str(path), "sky130")

    assert WELL_TIE_RULE not in report["coverage"]["rules_skipped"]
    assert report["rule_counts"].get(WELL_TIE_RULE, 0) == 0


def test_nplus_substrate_tap_near_a_well_it_never_touches_is_clean(tmp_path):
    path = tmp_path / "substrate.gds"
    other_well = (NWELL, kdb.Box(3000, 0, 5000, 2000))
    _layout(_well_tie(0, with_well=False) + [other_well]).write(str(path))

    report = run_drc(str(path), "sky130")

    assert WELL_TIE_RULE not in report["coverage"]["rules_skipped"]
    assert report["rule_counts"].get(WELL_TIE_RULE, 0) == 0


def test_tap_straddling_the_well_edge_is_reported(tmp_path):
    """The part of an nsdm-bearing tap that escapes Nwell is the same
    defect as its shortfall, so it is reported under the same rule."""
    path = tmp_path / "straddle.gds"
    _layout(_well_tie(-500)).write(str(path))

    report = run_drc(str(path), "sky130")

    assert report["rule_counts"].get(WELL_TIE_RULE, 0) == 1


def test_partly_implanted_tap_is_measured_whole(tmp_path):
    """A deviation from the source's clip, strict on purpose: the source
    measures only the nsdm-covered part of a tap; this deck the whole tap
    polygon, so an uncovered edge flush with the well is still reported."""
    path = tmp_path / "partial.gds"
    tap = kdb.Box(500, 500, 2000, 1500)
    _layout(
        [
            (NWELL, kdb.Box(0, 0, 2000, 2000)),
            (NSDM, kdb.Box(375, 375, 1250, 1625)),
            (TAP, tap),
        ]
    ).write(str(path))

    report = run_drc(str(path), "sky130")

    assert report["rule_counts"].get(WELL_TIE_RULE, 0) == 1


# Issue #8663: a diffusion or tap box with no implant over it is `clean`, so
# the report must say in words that implant enclosure/overlap is unchecked.
DIFF = (65, 20)
TAP = (65, 44)
IMPLANT_RULE_IDS = {
    "n/psdm.5a",
    "n/psdm.5b",
    "n/psdm.6",
    "n/psdm.7",
    "n/psdm.8",
    "n/psdm.10a",
    "n/psdm.10b",
}


def _bare_box(tmp_path, layer):
    path = tmp_path / f"bare_{layer[0]}_{layer[1]}.gds"
    _layout([(layer, kdb.Box(0, 0, 2000, 2000))]).write(str(path))
    return str(path)


@pytest.mark.parametrize("layer", [DIFF, TAP], ids=["diffusion", "tap"])
def test_bare_diffusion_or_tap_json_states_implants_are_unchecked(tmp_path, layer):
    report = run_drc(_bare_box(tmp_path, layer), "sky130")

    # The verdict is unchanged: the note adds disclosure, not a violation.
    assert report["status"] == "clean"
    assert report["violation_count"] == 0
    assert report["coverage"]["unchecked_rules"] == []
    assert IMPLANT_RULE_IDS <= set(report["coverage"]["unmodeled_rules"])

    # The deck declares other notes too (latch-up, ESD: issue #10385).
    (note,) = [
        n
        for n in report["coverage"]["unmodeled_notes"]
        if n["topic"] == "implant_enclosure_overlap"
    ]
    assert note["rules"] == sorted(IMPLANT_RULE_IDS)
    description = note["description"]
    assert "sky130" in description
    # Plain language: no rule-id lookup is needed to read it.
    assert "implant enclosure of diffusion and tap" in description
    assert "overlap" in description
    assert "implant area" in description  # 10a/10b are area rules
    assert "clean verdict" in description
    assert "n/psdm" not in description


def test_unmodeled_note_does_not_depend_on_drawn_implants(tmp_path):
    bare = run_drc(_bare_box(tmp_path, DIFF), "sky130")["coverage"]
    path = tmp_path / "with_implant.gds"
    _layout(
        [(DIFF, kdb.Box(0, 0, 2000, 2000)), (NSDM, kdb.Box(0, 0, 3000, 3000))]
    ).write(str(path))
    drawn = run_drc(str(path), "sky130")["coverage"]
    assert drawn["unmodeled_notes"] == bare["unmodeled_notes"]


@pytest.mark.parametrize("layer", [DIFF, TAP], ids=["diffusion", "tap"])
def test_bare_diffusion_or_tap_text_states_implants_are_unchecked(
    tmp_path, capsys, layer
):
    from klayout_tools.cli import main

    gds = _bare_box(tmp_path, layer)
    assert main(["drc", gds, "--deck", "sky130", "--format", "text"]) == 0
    out = capsys.readouterr().out

    assert "status: clean" in out
    assert "violations: 0" in out
    # The existing abbreviated list still elides every implant id ...
    (abbreviated,) = [ln for ln in out.splitlines() if "not enforced by this" in ln]
    assert "n/psdm" not in abbreviated
    # ... so the note carries the implant statement in the same words as JSON.
    description = run_drc(gds, "sky130")["coverage"]["unmodeled_notes"][0][
        "description"
    ]
    (note_line,) = [ln for ln in out.splitlines() if description in ln]
    assert note_line.startswith("warning: ")
    for rule in sorted(IMPLANT_RULE_IDS):
        assert rule in note_line


@pytest.mark.parametrize("deck", ["gf180mcu", "sg13g2", "sg13cmos5l"])
def test_other_decks_do_not_acquire_the_sky130_note(tmp_path, capsys, deck):
    from klayout_tools.cli import main
    from klayout_tools.decks.unmodeled_notes import get_unmodeled_notes

    assert get_unmodeled_notes(deck) == []
    gds = _bare_box(tmp_path, DIFF)
    assert "unmodeled_notes" not in run_drc(gds, deck)["coverage"]

    main(["drc", gds, "--deck", deck, "--format", "text"])
    out = capsys.readouterr().out
    assert "unmodeled_notes" not in out
    assert "sky130 deck" not in out


def test_unmodeled_notes_registry_is_consistent_with_unmodeled_rules():
    from klayout_tools.decks import get_unmodeled_rules
    from klayout_tools.decks.unmodeled_notes import get_unmodeled_notes

    assert get_unmodeled_notes("no-such-deck") == []
    unmodeled = set(get_unmodeled_rules("sky130"))
    for note in get_unmodeled_notes("sky130"):
        # Implementing a rule removes its id from `UNMODELED_RULES`; this then
        # fails, forcing the note that claims the rule is unchecked to be
        # revisited rather than left stale.
        assert set(note["rules"]) <= unmodeled, note["topic"]
        assert note["rules"] == sorted(note["rules"])
        # Callers get copies: mutating one report never edits the deck's note.
        note["rules"].append("mutated")
    assert all("mutated" not in n["rules"] for n in get_unmodeled_notes("sky130"))


@pytest.mark.parametrize("flavor", ["nfet", "pfet"])
@pytest.mark.parametrize("gate_contact", [False, True])
def test_generated_diff_pair_has_no_implant_violations(tmp_path, flavor, gate_contact):
    from klayout_tools.cli import main

    gds = tmp_path / "dp.gds"
    params = (
        '{"w_um":3.015,"l_um":1.2,"splits":2,"add_guard_ring":true,'
        f'"gate_contact":{str(gate_contact).lower()},"flavor":"{flavor}"}}'
    )
    assert (
        main(
            [
                "gen",
                "diff_pair",
                "--params",
                params,
                "--pdk",
                "sky130A",
                "-o",
                str(gds),
                "--format",
                "json",
            ]
        )
        == 0
    )
    counts = run_drc(str(gds), "sky130")["rule_counts"]
    implant = {
        k: v for k, v in counts.items() if k.split(".")[0] in {"npc", "nsdm", "psdm"}
    }
    assert implant == {}
