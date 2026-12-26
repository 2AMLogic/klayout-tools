"""sky130 latch-up / ESD markers and the deck's recorded gaps (issue #10385).

The open sky130 sources publish Magic's 15 um tap-reach check and a 6 um
tap-to-diffusion rule waived inside ``areaid.ld`` (81/14), but not the 6 um
rule's reference geometry, distance metric or boundary inequality. W11
publishes the hvntm.7 ESD tap enclosure. The curated deck names the five
latch-up / ESD markers and records what it leaves unchecked in
``coverage.unmodeled_notes``.
"""

from __future__ import annotations

import json
import re

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from klayout_tools.decks import get_deck, get_marker_blind_layers
from klayout_tools.decks.unmodeled_notes import get_unmodeled_notes
from klayout_tools.drc import run_drc

DIFF = (65, 20)
NSDM = (93, 44)
SEAL_RING = (81, 1)

#: The published layer table's short names, keyed by the GDS pair. The lookup
#: is numeric on purpose: that table also spells the seal-ring row (81/1)
#: ``areaid.sl``.
MARKERS = {
    (81, 6): "areaid.sf",
    (81, 7): "areaid.sl",
    (81, 8): "areaid.sr",
    (81, 14): "areaid.ld",
    (81, 19): "areaid.ed",
}


def _write(path, layers) -> str:
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    for (layer, datatype), box in layers:
        top.shapes(layout.layer(layer, datatype)).insert(box)
    layout.write(str(path))
    return str(path)


def _untapped_diffusion(path, *, markers: bool) -> str:
    """A 1 x 1 um n-diffusion with 0.2 um of implant enclosure and no tap."""
    layers = [
        (DIFF, kdb.Box(0, 0, 1000, 1000)),
        (NSDM, kdb.Box(-200, -200, 1200, 1200)),
    ]
    if markers:
        layers += [(pair, kdb.Box(-500, -500, 1500, 1500)) for pair in MARKERS]
    return _write(path, layers)


def _json(capsys, argv) -> dict:
    assert main(argv) == 0
    return json.loads(capsys.readouterr().out)


def _note(topic: str) -> dict:
    (note,) = [n for n in get_unmodeled_notes("sky130") if n["topic"] == topic]
    return note


def test_klt_layers_names_the_five_markers_by_numeric_pair(tmp_path, capsys):
    gds = _write(
        tmp_path / "markers.gds",
        [(pair, kdb.Box(0, 0, 1000, 1000)) for pair in (*MARKERS, SEAL_RING)],
    )
    report = _json(capsys, ["layers", gds, "--deck", "sky130", "--format", "json"])
    named = {(e["layer"], e["datatype"]): e for e in report["layers"]}

    for pair, name in MARKERS.items():
        assert named[pair]["name"] == name
        assert named[pair]["shapes"] == 1
    # The seal-ring row shares the short spelling `areaid.sl` upstream; the
    # deck gives that name to 81/7 only.
    assert named[SEAL_RING]["name"] is None


def test_klt_deck_rules_layer_table_carries_the_same_mapping(capsys):
    report = _json(capsys, ["deck", "rules", "--deck", "sky130", "--format", "json"])
    table = {(e["layer"], e["datatype"]): e["name"] for e in report["layer_table"]}

    assert {pair: table.get(pair) for pair in MARKERS} == MARKERS
    assert SEAL_RING not in table
    assert [e["name"] for e in report["ambiguous_names"]] == []
    # Deck-static: the deck declares all five as markers it does not model.
    assert {f"{la}/{dt}" for la, dt in MARKERS} <= set(report["marker_blind_layers"])


def test_drc_reports_the_markers_in_the_stream_and_the_same_verdict(tmp_path):
    plain = run_drc(
        _untapped_diffusion(tmp_path / "plain.gds", markers=False), "sky130"
    )
    marked = run_drc(
        _untapped_diffusion(tmp_path / "marked.gds", markers=True), "sky130"
    )

    assert plain["coverage"]["marker_blind_layers_in_stream"] == []
    assert marked["coverage"]["marker_blind_layers_in_stream"] == sorted(
        f"{layer}/{datatype}" for layer, datatype in MARKERS
    )
    assert set(MARKERS) <= set(get_marker_blind_layers("sky130"))
    # "Marker-blind" is literal: no rule of the deck reads one of the five.
    assert not {f"{la}/{dt}" for la, dt in MARKERS} & set(
        marked["coverage"]["deck_layers"]
    )
    # Diffusion with no tap anywhere is not flagged, marked or not: no rule
    # reads a tap distance or any of the five markers.
    for report in (plain, marked):
        assert report["status"] == "clean"
        assert report["violation_count"] == 0
    assert marked["rule_counts"] == plain["rule_counts"]
    assert marked["coverage"]["rules_checked"] == plain["coverage"]["rules_checked"]


def test_core_marker_is_disclosed_and_excludes_mcon_from_the_size_check(tmp_path):
    enclosure = kdb.Box(-500, -500, 620, 620)
    contact = [
        ((67, 44), kdb.Box(0, 0, 120, 120)),  # undersized mcon
        ((67, 20), enclosure),  # li1
        ((68, 20), enclosure),  # met1
    ]
    plain = run_drc(_write(tmp_path / "plain.gds", contact), "sky130")
    core = run_drc(
        _write(tmp_path / "core.gds", [*contact, ((81, 2), enclosure)]), "sky130"
    )

    assert plain["coverage"]["marker_blind_layers_in_stream"] == []
    assert plain["rule_counts"] == {"mcon.width.1": 2}
    assert core["coverage"]["marker_blind_layers_in_stream"] == ["81/2"]
    assert "81/2" in core["coverage"]["layers_checked"]
    assert core["status"] == "clean"


def test_empty_oasis_marker_is_reported_as_present(tmp_path, capsys):
    layout = kdb.Layout()
    top = layout.create_cell("TOP")
    top.shapes(layout.layer(*DIFF)).insert(kdb.Box(0, 0, 1000, 1000))
    layout.layer(kdb.LayerInfo(81, 14, "areaid.ld"))
    path = str(tmp_path / "empty-marker.oas")
    layout.write(path)

    layers = _json(capsys, ["layers", path, "--deck", "sky130", "--format", "json"])
    (marker,) = [r for r in layers["layers"] if (r["layer"], r["datatype"]) == (81, 14)]
    assert marker["shapes"] == 0
    assert run_drc(path, "sky130")["coverage"]["marker_blind_layers_in_stream"] == [
        "81/14"
    ]


def test_the_deck_has_no_tap_distance_guard_ring_or_esd_rule():
    """The recorded gaps stay true: adding such a rule fails here, so the
    notes that say none exists are revisited with it."""
    rules = get_deck("sky130")
    assert [r.id for r in rules if r.check == "tap_distance"] == []
    pattern = re.compile(r"latch|lu\.|esd|tap.?dist|guard", re.IGNORECASE)
    assert [r.id for r in rules if pattern.search(r.id)] == []


def test_tap_distance_is_recorded_as_deferred_with_what_is_missing():
    note = _note("latchup_tap_distance")

    # No rule id exists to list: the open runsets define no latch-up rule.
    assert note["rules"] == []
    assert note["disposition"] == "deferred"
    assert note["markers"] == ["81/14"]
    assert note["missing"] == [
        "reference_geometry",
        "distance_metric",
        "boundary_inequality",
    ]
    description = note["description"]
    assert "no latch-up tap-distance rule" in description
    assert "clean verdict" in description
    assert "areaid.ld (81/14)" in description
    reason = note["reason"]
    # The published rule and its waiver ...
    assert "6 um" in reason and "areaid.ld" in reason
    # ... the three things no open source fixes for it ...
    for missing in ("reference geometry", "distance metric", "boundary inequality"):
        assert missing in reason
    # ... and why Magic's check alone is not the published rule.
    assert "Magic" in reason and "15 um" in reason
    assert "ignores the marker" in reason
    assert "between 6 and 15 um" in reason


def test_guard_ring_and_esd_gap_is_recorded_with_the_outstanding_sources():
    note = _note("guard_ring_esd")

    assert note["rules"] == []
    assert note["disposition"] == "blocked_on_source"
    assert note["markers"] == ["81/6", "81/7", "81/8", "81/19"]
    assert note["missing"] == [
        "design_rule_manual_latchup_section",
        "design_rule_manual_esd_section",
        "latchup_run",
    ]
    description = note["description"]
    assert "Guard-ring dimensions" in description
    assert "remaining ESD criteria" in description
    assert "clean verdict" in description
    # Marker presence alone establishes neither.
    assert (
        "establishes neither guard-ring construction nor ESD compliance" in description
    )
    reason = note["reason"]
    assert "design-rule manual" in reason
    assert "latch-up run" in reason


def test_hvntm7_is_published_but_unchecked(capsys):
    report = _json(capsys, ["deck", "rules", "--deck", "sky130", "--format", "json"])
    assert "hvntm.7" in report["unmodeled_rules"]
    assert all(
        r.id != "hvntm.7"
        and (r.provenance is None or r.provenance.rule_id != "hvntm.7")
        for r in get_deck("sky130")
    )
    description = _note("esd_nwell_tap_enclosure")["description"]
    assert "W10 defines ESD_nwell_tap within areaid.ed" in description
    assert "n+ tap coincident with its n-well" in description
    assert "n+ diffusion abutting both along every edge" in description
    assert "use code P" in description
    assert "inside hvi in the periphery outside areaid.ce (81/2)" in description
    assert "at least 0.000 um of hvntm enclosure" in description
    assert "Coincident edges pass" in description
    assert "any part of the tap protruding outside hvntm fails" in description


def test_drc_json_carries_the_notes_whatever_the_stream_draws(tmp_path):
    plain = run_drc(
        _untapped_diffusion(tmp_path / "plain.gds", markers=False), "sky130"
    )
    marked = run_drc(
        _untapped_diffusion(tmp_path / "marked.gds", markers=True), "sky130"
    )

    assert plain["coverage"]["unmodeled_notes"] == marked["coverage"]["unmodeled_notes"]
    by_topic = {n["topic"]: n for n in plain["coverage"]["unmodeled_notes"]}
    assert by_topic["latchup_tap_distance"] == _note("latchup_tap_distance")
    assert by_topic["guard_ring_esd"] == _note("guard_ring_esd")
    esd = by_topic["esd_nwell_tap_enclosure"]
    assert esd["rules"] == ["hvntm.7"]
    for report in (plain, marked):
        assert "hvntm.7" in report["coverage"]["unmodeled_rules"]
    # Magic's labels do not identify published tap-distance rules.
    assert not set(plain["coverage"]["unmodeled_rules"]) & {"LU.2", "LU.2.1", "LU.3"}


def test_drc_text_states_both_gaps_without_an_empty_rule_list(tmp_path, capsys):
    gds = _untapped_diffusion(tmp_path / "plain.gds", markers=False)
    assert main(["drc", gds, "--deck", "sky130", "--format", "text"]) == 0
    out = capsys.readouterr().out

    assert "status: clean" in out
    for topic in ("latchup_tap_distance", "guard_ring_esd"):
        description = _note(topic)["description"]
        (line,) = [ln for ln in out.splitlines() if description in ln]
        assert line.startswith("warning: ")
        assert line.endswith("(no rule id is published; see coverage.unmodeled_notes)")
    assert "(rules: hvntm.7; see coverage.unmodeled_notes)" in out
    assert "(rules: ;" not in out


@pytest.mark.parametrize("deck", ["gf180mcu", "sg13g2", "sg13cmos5l"])
def test_other_decks_gain_no_sky130_marker_or_note(deck):
    assert get_unmodeled_notes(deck) == []
    assert not set(MARKERS) & set(get_marker_blind_layers(deck))
