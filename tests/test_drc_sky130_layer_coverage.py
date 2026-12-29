"""SKY130 rule metadata, layer references, and DRC coverage reports."""

import klayout.db as kdb

from klayout_tools.decks import get_deck, history
from klayout_tools.drc import run_drc

# Selector inputs an ordinary-cut ``layer_selection`` reads after the rule's own
# operands, in operand order (#2835). Spelled out here rather than derived from
# ``CUT_SELECTION_LAYERS`` so the projection is checked against an independent
# expectation: licon reads RPM, URPM, PSDM, POLY and POLY_RS; mcon reads areaid:ce.
# The diff/tap x.2 / x.2c angle pairs read areaid_en and uhvi, and licon.7's
# isolated tap reads diff (#10366).
_CUT_SELECTOR_PAIRS = {
    "sky130_ordinary_licon": [(86, 20), (79, 20), (94, 20), (66, 20), (66, 13)],
    "sky130_ordinary_mcon": [(81, 2)],
    "sky130_outside_en_uhvi": [(81, 57), (74, 22)],
    "sky130_inside_en_uhvi": [(81, 57), (74, 22)],
    "sky130_isolated_tap": [(65, 20)],
}
# Markers a rule subtracts from its cut operand (``other_layer_subtract``),
# listed after the rule's own operands: li.5, licon.7 and m1.5 read areaid:ce
# (#10366).
_CUT_SUBTRACT_PAIRS = {
    "li1.enclosing_adjacent.licon1.1": [(81, 2)],
    "tap.enclosing_adjacent.licon.1": [(81, 2)],
    "met1.enclosing_adjacent.mcon.1": [(81, 2)],
}
# A clipped-operand rule (#11358) appends its ``OperandSpec`` layers after its
# own operands, each layer once. Spelled out for the same independence.
_SLOT_PAIRS = [(66, 44), (66, 20), (86, 20), (66, 13)]
_OPERAND_RULE_PAIRS = {
    "poly_rs.enclosed.psdm.1": [(66, 13), (94, 20), (66, 20), (86, 20)],
    "poly_rs.enclosed.npc.1": [(66, 13), (95, 20), (66, 20), (86, 20)],
    "licon.slot_edge.space.1": _SLOT_PAIRS,
    "licon.slot.separation.1": _SLOT_PAIRS,
    # ``layer`` and ``other_layer`` are both licon1, as for any same-layer rule.
    "licon.slot.separation.licon.1": [(66, 44), *_SLOT_PAIRS],
    # licon.15 (#11397): the cover is the other operand, so the clip's poly
    # is the one layer the rule itself does not name.
    "licon.enclosed.npc.1": [(66, 44), (95, 20), (66, 20)],
}


def test_contact_sizes_cite_the_pinned_mpw_precheck_runset():
    rules = {entry["id"]: entry for entry in history.deck_rules("sky130")["rules"]}
    for rule_id, native_id in (
        ("licon1.width.1", "licon.1"),
        ("mcon.width.1", "ct.1_a/ct.1_b"),
    ):
        assert rules[rule_id]["provenance"] == {
            "source_repo": "fossi-foundation/mpw_precheck",
            "source_path": "checks/tech-files/sky130A_mr.drc",
            "rule_id": native_id,
            "commit": "86b7362dacd931bf1fd957c84501bfbe7955fa7c",
        }


def test_deck_rules_layer_refs_match_the_deck_pair_for_every_rule():
    report = history.deck_rules("sky130")
    selected = set()
    for rule, entry in zip(get_deck("sky130"), report["rules"], strict=True):
        pairs = [rule.layer] + ([rule.other_layer] if rule.other_layer else [])
        pairs += _CUT_SUBTRACT_PAIRS.get(rule.id, [])
        pairs += _CUT_SELECTOR_PAIRS.get(rule.layer_selection, [])
        pairs = _OPERAND_RULE_PAIRS.get(rule.id, pairs)
        assert [(r["layer"], r["datatype"]) for r in entry["layer_refs"]] == pairs
        assert list(rule.other_layer_subtract) == _CUT_SUBTRACT_PAIRS.get(rule.id, [])
        if rule.layer_selection in _CUT_SELECTOR_PAIRS:
            selected.add(rule.id)
    assert selected == {
        "licon1.width.1",
        "mcon.width.1",
        "diff.angle.1",
        "diff.angle.2",
        "tap.angle.1",
        "tap.angle.2",
        "tap.enclosing_adjacent.licon.1",
    }


def _sky130_deck_layer_tuples() -> set[tuple[int, int]]:
    tuples = {pair for inputs in _CUT_SELECTOR_PAIRS.values() for pair in inputs}
    for rule in get_deck("sky130"):
        tuples.update(layer for layer in (rule.layer, rule.other_layer) if layer)
    return tuples


def test_run_drc_coverage_empty_stream(tmp_path):
    """A layout with no layers registered at all (degenerate empty stream)
    has empty `layers_checked` and `layers_in_stream_without_rules`, and
    does not raise -- every deck rule is skipped."""
    layout = kdb.Layout()
    layout.create_cell("TOP")
    path = tmp_path / "empty.gds"
    layout.write(str(path))

    report = run_drc(str(path), "sky130")

    assert report["status"] == "not_checked"
    assert report["coverage"]["layers_checked"] == []
    assert report["coverage"]["layers_in_stream_without_rules"] == []
    assert set(report["coverage"]["deck_layers"]) == {
        f"{layer}/{datatype}" for layer, datatype in _sky130_deck_layer_tuples()
    }
    assert report["coverage"]["rules_skipped"] == sorted(
        rule.id for rule in get_deck("sky130")
    )


def test_run_drc_coverage_fully_covered_stream(tmp_path):
    """A layout drawing a shape on every layer the sky130 deck's rules
    reference reports `layers_checked` == `deck_layers`, an empty
    `layers_in_stream_without_rules`, and no rules skipped."""
    layout = kdb.Layout()
    top = layout.create_cell("TOP")
    # A GDS write drops layers with no shapes (empty layers do not round-trip
    # through the stream format), so every deck layer needs at least one
    # shape to be findable via `Layout.find_layer(...)` after re-reading.
    for layer_num, datatype in _sky130_deck_layer_tuples():
        layer_index = layout.layer(layer_num, datatype)
        top.shapes(layer_index).insert(kdb.Box(0, 0, 10, 10))
    # The ordinary licon/mcon size rules (#2835) select cuts away from the
    # precision-resistor and areaid:ce regions, and the box above sits inside
    # both, so add one ordinary cut per layer clear of every exemption layer.
    # The diff/tap angle limit is split by areaid_en & uhvi (#10366), and the
    # box above sits inside that overlap, so the outside halves need their own
    # diff and tap shape clear of it as well.
    for clear_layer in ((66, 44), (67, 44), (65, 20)):
        top.shapes(layout.layer(*clear_layer)).insert(kdb.Box(1000, 1000, 1010, 1010))
    # licon.7 reads isolated tap (#10366): one tap shape clear of every diff.
    top.shapes(layout.layer(65, 44)).insert(kdb.Box(2000, 2000, 2010, 2010))
    # licon.2c (#11358) spaces resistor slots from each other, so it needs one:
    # a 0.19 x 2.0 um licon on poly under rpm.
    for slot_layer in ((66, 44), (66, 20), (86, 20)):
        top.shapes(layout.layer(*slot_layer)).insert(kdb.Box(0, 0, 190, 2000))
    path = tmp_path / "fully_covered.gds"
    layout.write(str(path))

    report = run_drc(str(path), "sky130")

    assert report["coverage"]["layers_in_stream_without_rules"] == []
    assert set(report["coverage"]["layers_checked"]) == set(
        report["coverage"]["deck_layers"]
    )
    assert report["coverage"]["rules_skipped"] == []
