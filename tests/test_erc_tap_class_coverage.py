"""Issue #10122: ``erc_coverage.tap_class_coverage``.

New file rather than a ``tests/test_erc.py`` addition: that file sits at its
file-size baseline. The layouts are the issue's own synthetic stream on
gf180mcu layer numbers (flat, top cell ``TOP``), so the curated gf180mcu deck
-- which declares ``Nplus``/``Pplus`` as its well- and substrate-tie implants
-- is the "applicable deck" the issue asks for: one Nwell holding **no** N+
tap, beside a P+ tap on ``VSS`` that overlaps it with positive area and lands
on its own ``Metal1``.
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

from klayout_tools.decks import ExtractionDeck
from klayout_tools.erc import run_erc

DBU = 0.001

NWELL = (21, 0)
COMP = (22, 0)
PPLUS = (31, 0)
NPLUS = (32, 0)
CONTACT = (33, 0)
METAL1 = (34, 0)
LABEL = (34, 10)

#: The issue's well, ``(0, 0)-(6, 6)`` um, in database units.
FOREIGN_WELL = {"left": 0, "bottom": 0, "right": 6000, "top": 6000}
#: The same well grown to ``(0, 0)-(12, 6)`` um to hold two taps.
WIDE_WELL = FOREIGN_WELL | {"right": 12000}
NPLUS_CLASS = {"source": "deck", "marker": "tap_nplus", "layers": ["32/0"]}
PPLUS_CLASS = {"source": "deck", "marker": "tap_pplus", "layers": ["31/0"]}
TIE_ID = 'erc.missing_tie:["nwell_vdd"]'
NO_TAP = "well/tub region has no 'nwell_vdd' tap contact drawn inside it"
SUPPLIES = [{"name": "VDD", "kind": "supply"}, {"name": "VSS", "kind": "supply"}]
_SPEC = {
    "stackup": [
        {"name": "poly2", "layer": "30/0", "role": "gate", "active_layer": "22/0"},
        {"name": "Metal1", "layer": "34/0", "label_layer": "34/10"},
    ],
    "vias": [{"name": "Contact", "layer": "33/0", "between": ["poly2", "Metal1"]}],
}


def _um(value: float) -> int:
    return int(round(value / DBU))


class _Stream:
    """A flat ``TOP`` cell: one method per drawn shape family."""

    def __init__(self) -> None:
        self.layout = kdb.Layout()
        self.layout.dbu = DBU
        self.top = self.layout.create_cell("TOP")

    def box(self, layer, left, bottom, right, top_) -> None:
        self.top.shapes(self.layout.layer(*layer)).insert(
            kdb.Box.new(_um(left), _um(bottom), _um(right), _um(top_))
        )

    def well(self, left, bottom, right, top_, layer=NWELL) -> None:
        self.box(layer, left, bottom, right, top_)

    def tap(self, left, bottom, right, top_, net, implants=(PPLUS,)) -> None:
        """``Comp`` under each implant, a cut, and a ``Metal1`` landing
        running ``4 um`` past the tap and carrying ``net``."""
        self.box(COMP, left, bottom, right, top_)
        for implant in implants:
            self.box(implant, left, bottom, right, top_)
        cx, cy = (left + right) / 2, (bottom + top_) / 2
        self.box(CONTACT, cx - 0.5, cy - 0.5, cx + 0.5, cy + 0.5)
        self.box(METAL1, left, bottom, right + 4, top_)
        self.top.shapes(self.layout.layer(*LABEL)).insert(
            kdb.Text(net, kdb.Trans(_um(right + 3), _um(cy)))
        )

    def rail(self, net, y) -> None:
        """A labelled ``Metal1`` rail across the cell at ``y``."""
        self.box(METAL1, 0, y, 20, y + 1)
        self.top.shapes(self.layout.layer(*LABEL)).insert(
            kdb.Text(net, kdb.Trans(_um(10), _um(y + 0.5)))
        )


def _foreign_only() -> _Stream:
    """The issue's layout: an Nwell with no N+ tap, overlapped by a P+ tap
    on ``VSS``, and the ``VDD`` rail it should have reached drawn above."""
    stream = _Stream()
    stream.well(0, 0, 6, 6)
    stream.tap(1, 1, 3, 3, "VSS")
    stream.rail("VDD", 7)
    return stream


def _tie(net="VSS", *, dedicated=True, **extra) -> dict:
    """The issue's entry: a dedicated tie on the Nwell, by default; a tie
    that narrows or skips instead passes ``dedicated=False``."""
    return {
        "name": "nwell_vdd",
        "well_layer": "21/0",
        "tap_layer": "22/0",
        "connect_to": "Metal1",
        "through": "Contact",
        "net": net,
        **({"tap_is_dedicated": True} if dedicated else {}),
        **extra,
    }


def _write(tmp_path, name, stream, ties, *, nets=None):
    """The stream and its spec on disk, as ``(gds, spec)``."""
    gds = tmp_path / f"{name}.gds"
    stream.layout.write(str(gds))
    spec = tmp_path / f"{name}.erc.json"
    spec.write_text(
        json.dumps({**_SPEC, "nets": SUPPLIES if nets is None else nets, "ties": ties})
    )
    return gds, spec


def _run(tmp_path, name, stream, ties, *, deck=None, nets=None) -> dict:
    gds, spec = _write(tmp_path, name, stream, ties, nets=nets)
    return run_erc(str(gds), str(spec), deck=deck)


def _entry(bbox, reason, **evidence) -> dict:
    return {"id": TIE_ID, "well_bbox": bbox, "reason": reason, **evidence}


def _foreign(bbox=FOREIGN_WELL) -> dict:
    return _entry(
        bbox,
        "foreign_tap_class",
        intended_tap_class=NPLUS_CLASS,
        foreign_tap_class=PPLUS_CLASS,
    )


def _missing_tie(report) -> list[tuple]:
    return [
        (finding["rule"], finding["description"], finding["bbox"])
        for finding in report["erc_findings"]
        if finding["rule"] == "erc.missing_tie"
    ]


def _disclosed(report) -> list[dict]:
    return report["erc_coverage"]["tap_class_coverage"]


# --- the reported layout: disclosed with the applicable deck -------------


@pytest.mark.parametrize(
    ("net", "erc_status", "status", "findings"),
    [
        ("VSS", "clean", "not_checked", []),
        (
            "VDD",
            "violations",
            "violations",
            [
                (
                    "erc.missing_tie",
                    "well/tub tap is not connected to declared net 'VDD'",
                    FOREIGN_WELL,
                )
            ],
        ),
    ],
)
def test_foreign_only_well_is_disclosed_on_either_rail(
    tmp_path, net, erc_status, status, findings
):
    """With the deck naming the well's intended implant (``Nplus``, absent)
    and the foreign one (``Pplus``, under the only tap), the mismatch is
    disclosed for the declaration that passes (``VSS``) and the one that
    fails (``VDD``) alike: the absent intended class suppresses nothing, and
    the finding, the checked classification, ``erc_status`` and the overall
    ``status`` are what they were before the disclosure existed."""
    report = _run(
        tmp_path, f"foreign_{net}", _foreign_only(), [_tie(net)], deck="gf180mcu"
    )
    coverage = report["erc_coverage"]

    assert _disclosed(report) == [_foreign()]
    assert _missing_tie(report) == findings
    assert TIE_ID in coverage["checked"] and coverage["skipped"] == []
    assert report["erc_status"] == erc_status
    assert report["status"] == status


def test_a_deck_declaring_only_the_foreign_implant_leaves_the_intended_null(
    tmp_path, monkeypatch
):
    """A deck may declare one side only: the entry still names the foreign
    class and reports the intended one as ``null``."""
    monkeypatch.setattr(
        "klayout_tools.erc._resolve_deck",
        lambda name: ExtractionDeck(
            active=COMP,
            poly=(30, 0),
            nwell=NWELL,
            contact=CONTACT,
            metals=(METAL1,),
            tap_pplus=PPLUS,
        ),
    )

    report = _run(tmp_path, "one_implant", _foreign_only(), [_tie()], deck="custom")

    assert _disclosed(report) == [
        _entry(
            FOREIGN_WELL,
            "foreign_tap_class",
            intended_tap_class=None,
            foreign_tap_class=PPLUS_CLASS,
        )
    ]


def test_without_class_knowledge_nothing_is_inferred(tmp_path):
    """No deck, no spec selector: the well's one tap reaches one net, and
    neither the P+-looking layer under it nor the tie's name is read as a
    class. The report is exactly what it was before -- the limitation the
    issue asks to have documented."""
    for net in ("VSS", "VDD"):
        report = _run(tmp_path, f"bare_{net}", _foreign_only(), [_tie(net)])
        assert _disclosed(report) == []


def test_an_unrelated_layer_under_the_tap_is_not_evidence(tmp_path):
    """The deck's markers are the only stream layers examined: a tap marked
    by a layer no deck or spec names stays undisclosed, however implant-like
    it looks."""
    stream = _Stream()
    stream.well(0, 0, 6, 6)
    stream.tap(1, 1, 3, 3, "VSS", implants=((61, 0),))
    stream.rail("VDD", 7)

    report = _run(tmp_path, "unrelated", stream, [_tie()], deck="gf180mcu")
    assert _disclosed(report) == []


def test_a_deck_that_declares_no_implants_supplies_no_classes(tmp_path):
    """sky130 draws a dedicated tap layer and declares no implant classes,
    so even on its own well layer the deck model says nothing here, and
    nothing is inferred."""
    stream = _Stream()
    stream.well(0, 0, 6, 6, layer=(64, 20))
    stream.tap(1, 1, 3, 3, "VSS")
    stream.rail("VDD", 7)

    report = _run(tmp_path, "sky130", stream, [_tie(well_layer="64/20")], deck="sky130")
    assert _disclosed(report) == []


# --- what counts as evidence ---------------------------------------------


def test_a_tap_in_a_sibling_well_is_not_evidence(tmp_path):
    """Two wells: the foreign-only one, and a correctly dedicated one whose
    only tap is its intended class on one net. Only the first is disclosed,
    and its entry names its own bbox -- the sibling's N+ tap, a known class,
    sits in another well."""
    stream = _foreign_only()
    stream.well(10, 0, 16, 6)
    stream.tap(11, 1, 13, 3, "VDD", implants=(NPLUS,))

    report = _run(tmp_path, "sibling", stream, [_tie()], deck="gf180mcu")

    assert _disclosed(report) == [_foreign()]


def test_two_foreign_wells_are_listed_in_bbox_order(tmp_path):
    stream = _foreign_only()
    stream.well(10, 0, 16, 6)
    stream.tap(11, 1, 13, 3, "VSS")

    report = _run(tmp_path, "two", stream, [_tie()], deck="gf180mcu")

    assert _disclosed(report) == [
        _foreign(),
        _foreign({"left": 10000, "bottom": 0, "right": 16000, "top": 6000}),
    ]


def test_a_tap_merely_touching_the_well_edge_is_not_a_site(tmp_path):
    """The foreign tap abuts the well instead of overlapping it: it leaves no
    positive-area tap site inside, so there is nothing to disclose and the
    well keeps its ordinary "no tap drawn" finding."""
    stream = _Stream()
    stream.well(0, 0, 6, 6)
    stream.tap(6, 1, 8, 3, "VSS")
    stream.rail("VDD", 7)

    report = _run(tmp_path, "touching", stream, [_tie()], deck="gf180mcu")

    assert _disclosed(report) == []
    assert _missing_tie(report) == [("erc.missing_tie", NO_TAP, FOREIGN_WELL)]


def test_a_marker_merely_touching_the_tap_site_is_not_under_it(tmp_path):
    """A known implant that abuts the tap instead of lying under it: no
    positive-area overlap with the site, so no entry."""
    stream = _Stream()
    stream.well(0, 0, 6, 6)
    stream.tap(1, 1, 3, 3, "VSS", implants=())
    stream.box(PPLUS, 3, 1, 4, 3)
    stream.rail("VDD", 7)

    report = _run(tmp_path, "abutting", stream, [_tie()], deck="gf180mcu")
    assert _disclosed(report) == []


def test_taps_reaching_two_declared_nets_are_disclosed_without_a_deck(tmp_path):
    """Two taps of one class in one well, on ``VDD`` and on ``VSS``: no
    implant knowledge is needed to see the well is not tied to one rail."""
    stream = _Stream()
    stream.well(0, 0, 12, 6)
    stream.tap(1, 1, 3, 3, "VDD", implants=(NPLUS,))
    stream.tap(5, 1, 7, 3, "VSS", implants=(NPLUS,))

    report = _run(tmp_path, "two_nets", stream, [_tie()])

    assert _disclosed(report) == [
        _entry(WIDE_WELL, "distinct_nets", nets=["VDD", "VSS"])
    ]


@pytest.mark.parametrize("extractor_global", [False, True])
def test_distinct_nets_only_counts_label_resolved_nets(tmp_path, extractor_global):
    stream = _Stream()
    stream.well(0, 0, 12, 6)
    stream.tap(1, 1, 3, 3, "VDD", implants=(NPLUS,))
    stream.tap(5, 1, 7, 3, "SUB", implants=(NPLUS,))
    nets = [{"name": "VDD"}, {"name": "SUB", "extractor_global": extractor_global}]

    report = _run(tmp_path, "label_resolution", stream, [_tie("VDD")], nets=nets)

    expected = _entry(WIDE_WELL, "distinct_nets", nets=["SUB", "VDD"])
    assert _disclosed(report) == ([] if extractor_global else [expected])
    sub_id = 'erc.net_connectivity:["SUB"]'
    global_entry = {"id": sub_id, "reason": "extractor_global_net"}
    assert (global_entry in report["erc_coverage"]["inapplicable"]) == extractor_global
    assert (sub_id in report["erc_coverage"]["checked"]) == (not extractor_global)


@pytest.mark.parametrize(
    ("second", "nets"),
    [
        ("VDDA", [{"name": "VDD", "same_net_as": "VDDA"}, {"name": "VDDA"}]),
        ("VDD", SUPPLIES),
    ],
    ids=["same_net_as_alias", "two_islands_of_one_net"],
)
def test_one_intended_net_on_two_taps_is_not_two_nets(tmp_path, second, nets):
    """A ``same_net_as`` alias and a second island of the same name are one
    intended net: neither is the "two declared nets" evidence."""
    stream = _Stream()
    stream.well(0, 0, 12, 6)
    stream.tap(1, 1, 3, 3, "VDD", implants=(NPLUS,))
    stream.tap(5, 1, 7, 3, second, implants=(NPLUS,))

    report = _run(tmp_path, f"alias_{second}", stream, [_tie()], nets=nets)
    assert _disclosed(report) == []


def test_taps_of_two_deck_classes_disclose_both_reasons(tmp_path):
    """An N+ tap and a P+ tap in one well, both on ``VDD``: the class
    evidence does not depend on the rails. The P+ tap is foreign, and two
    known classes sit in the well."""
    stream = _Stream()
    stream.well(0, 0, 12, 6)
    stream.tap(1, 1, 3, 3, "VDD", implants=(NPLUS,))
    stream.tap(5, 1, 7, 3, "VDD")

    report = _run(tmp_path, "two_classes", stream, [_tie()], deck="gf180mcu")

    assert _disclosed(report) == [
        _entry(
            WIDE_WELL,
            "distinct_tap_classes",
            tap_classes=[NPLUS_CLASS, PPLUS_CLASS],
        ),
        _foreign(WIDE_WELL),
    ]


# --- where the class knowledge comes from --------------------------------


def test_a_substrate_tie_swaps_the_deck_roles(tmp_path):
    """A dedicated tie on the substrate outside the deck's Nwell: there P+ is
    the intended class and the N+ diffusion under the tap is foreign. The
    well polygon is the merged complement -- the cell extent minus the
    Nwell."""
    stream = _Stream()
    stream.well(10, 0, 16, 6)
    stream.tap(1, 1, 3, 3, "VSS", implants=(NPLUS,))
    tie = _tie(well_layer=None, well_complement_of=["21/0"])

    report = _run(tmp_path, "substrate", stream, [tie], deck="gf180mcu")

    assert _disclosed(report) == [
        _entry(
            {"left": 1000, "bottom": 0, "right": 10000, "top": 6000},
            "foreign_tap_class",
            intended_tap_class=PPLUS_CLASS,
            foreign_tap_class=NPLUS_CLASS,
        )
    ]


# --- what is not this disclosure's subject -------------------------------


@pytest.mark.parametrize(
    "narrowing",
    [{"tap_requires": ["32/0"]}, {"tap_excludes": ["31/0"]}],
    ids=["tap_requires", "tap_excludes"],
)
def test_narrowing_the_tap_ends_the_reliance_on_the_assertion(tmp_path, narrowing):
    """The remedy: with ``tap_requires`` naming the intended implant or
    ``tap_excludes`` naming the foreign one, the foreign tap is no longer a
    tap site, the entry disappears and the well gets the honest finding on
    either rail -- the assertion is no longer what the verdict rests on."""
    key = next(iter(narrowing))
    for net in ("VSS", "VDD"):
        report = _run(
            tmp_path,
            f"narrowed_{key}_{net}",
            _foreign_only(),
            [_tie(net, **narrowing)],
            deck="gf180mcu",
        )
        assert _disclosed(report) == []
        assert _missing_tie(report) == [("erc.missing_tie", NO_TAP, FOREIGN_WELL)]


def test_a_skipped_tie_is_not_disclosed(tmp_path):
    """Without ``tap_is_dedicated`` the tie is skipped as degenerate: the
    disclosure is about checked work, so it says nothing."""
    report = _run(
        tmp_path, "skipped", _foreign_only(), [_tie(dedicated=False)], deck="gf180mcu"
    )

    assert _disclosed(report) == []
    assert [record["reason"] for record in report["erc_coverage"]["skipped"]] == [
        "degenerate_tap_declaration"
    ]


@pytest.mark.parametrize("overlap", ["marker", "site", "reached_net"])
def test_half_dbu_squared_overlap_counts_as_positive_area(tmp_path, overlap):
    stream = _Stream()
    stream.well(0, 0, 12, 6)
    stream.tap(1, 1, 3, 3, "VSS", implants=())
    triangle = kdb.Polygon(
        [kdb.Point(2000, 2000), kdb.Point(2000, 2001), kdb.Point(2001, 2000)]
    )
    stream.top.shapes(stream.layout.layer(*PPLUS)).insert(triangle)
    if overlap != "marker":
        comp = stream.top.shapes(stream.layout.layer(*COMP))
        comp.clear()
        comp.insert(triangle)
    expected = []
    if overlap == "reached_net":
        stream.tap(8, 1, 10, 3, "VDD", implants=())
        expected.append(_entry(WIDE_WELL, "distinct_nets", nets=["VDD", "VSS"]))
    expected.append(_foreign(WIDE_WELL))

    report = _run(tmp_path, "triangle", stream, [_tie()], deck="gf180mcu")
    assert _disclosed(report) == expected


def test_ineffective_exclusion_keeps_dedicated_tie_checked(tmp_path):
    report = _run(
        tmp_path,
        "absent_exclusion",
        _foreign_only(),
        [_tie(tap_excludes=["61/0"])],
        deck="gf180mcu",
    )
    assert TIE_ID in report["erc_coverage"]["checked"]
    assert report["erc_coverage"]["skipped"] == []
    assert _disclosed(report) == [_foreign()]
