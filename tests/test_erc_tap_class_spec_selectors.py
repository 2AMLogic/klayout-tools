"""Issue #10122: spec selectors as the known tap classes.

Without an applicable deck, the ``tap_requires``/``tap_excludes`` sets that
``ties[]`` entries declare on the dedicated tie's own ``tap_layer`` are what
the tool knows about tap classes there. Fixtures come from
``tests/test_erc_tap_class_coverage.py``.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from klayout_tools.erc import _resolve_deck
from test_erc_tap_class_coverage import (
    FOREIGN_WELL,
    NPLUS,
    NPLUS_CLASS,
    PPLUS,
    TIE_ID,
    WIDE_WELL,
    _disclosed,
    _run,
    _Stream,
    _tie,
)

#: The sibling substrate tie's well layer, drawn only in that test.
PWELL = (20, 0)


def _narrowed(name, well_layer, selectors, net, **extra) -> dict:
    """A sibling entry narrowing a ``tap_layer`` with ``selectors``."""
    return _tie(
        net, dedicated=False, name=name, well_layer=well_layer, **selectors, **extra
    )


def _spec_class(marker, tie, layers) -> dict:
    return {"source": "spec", "marker": marker, "tie": tie, "layers": layers}


def _entry(bbox, reason, **evidence) -> dict:
    return {"id": TIE_ID, "well_bbox": bbox, "reason": reason, **evidence}


def test_spec_selectors_on_the_shared_layer_supply_the_known_classes(tmp_path):
    """No deck: two sibling entries narrow the same ``tap_layer`` with
    ``tap_requires``, each naming its class's implant, and the dedicated
    entry's one tap carries both implants. The two selectors are the known
    classes, and the tap overlaps both."""
    ties = [
        _tie("VSS"),
        _narrowed("nwell_tied", "21/0", {"tap_requires": ["32/0"]}, "VDD"),
        _narrowed("pwell_tied", "20/0", {"tap_requires": ["31/0"]}, "VSS"),
    ]
    stream = _Stream()
    stream.well(0, 0, 6, 6)
    stream.tap(1, 1, 3, 3, "VSS", implants=(NPLUS, PPLUS))
    stream.well(10, 0, 16, 6, layer=PWELL)
    stream.tap(11, 1, 13, 3, "VSS")

    report = _run(tmp_path, "selectors", stream, ties)

    assert _disclosed(report) == [
        _entry(
            FOREIGN_WELL,
            "distinct_tap_classes",
            tap_classes=[
                _spec_class("tap_requires", "nwell_tied", ["32/0"]),
                _spec_class("tap_requires", "pwell_tied", ["31/0"]),
            ],
        )
    ]


def test_a_selector_set_is_one_class_however_many_layers_it_names(tmp_path):
    """An implant *and* a marker required together are one class, and an
    exclusion list is the one class it keeps out: a tap under every layer of
    either set overlaps one class, not one per layer."""
    ties = [
        _tie("VSS"),
        _narrowed("nwell_tied", "21/0", {"tap_requires": ["32/0", "61/0"]}, "VDD"),
        _narrowed("pwell_tied", "20/0", {"tap_excludes": ["31/0", "61/0"]}, "VSS"),
    ]
    stream = _Stream()
    stream.well(0, 0, 6, 6)
    stream.tap(1, 1, 3, 3, "VSS", implants=(NPLUS, PPLUS, (61, 0)))

    report = _run(tmp_path, "selector_sets", stream, ties)

    assert _disclosed(report) == [
        _entry(
            FOREIGN_WELL,
            "distinct_tap_classes",
            tap_classes=[
                _spec_class("tap_requires", "nwell_tied", ["32/0", "61/0"]),
                _spec_class("tap_excludes", "pwell_tied", ["31/0", "61/0"]),
            ],
        )
    ]


def test_selectors_on_another_tap_layer_are_not_known_classes(tmp_path):
    """Only entries narrowing *this* ``tap_layer`` speak about its classes:
    the same two implants named by entries on another tap layer say nothing,
    and the double-implanted tap is not disclosed."""
    ties = [
        _tie("VSS"),
        _narrowed(
            "other_a", "21/0", {"tap_layer": "23/0", "tap_requires": ["32/0"]}, "VDD"
        ),
        _narrowed(
            "other_b", "21/0", {"tap_layer": "23/0", "tap_requires": ["31/0"]}, "VSS"
        ),
    ]
    stream = _Stream()
    stream.well(0, 0, 6, 6)
    stream.tap(1, 1, 3, 3, "VSS", implants=(NPLUS, PPLUS))

    report = _run(tmp_path, "other_layer", stream, ties)

    assert _disclosed(report) == []


@pytest.mark.parametrize("box_left", [7, 0], ids=["outside_well", "includes_well"])
def test_substrate_box_counts_only_registered_substrate_taps(tmp_path, box_left):
    stream = _Stream()
    stream.well(0, 0, 6, 6)
    stream.tap(1, 1, 3, 3, "VDD", implants=(NPLUS,))
    stream.tap(10, 1, 12, 3, "VSS")
    stream.rail("VDD", 8)
    ties = [
        _tie("VDD", tap_requires=["32/0"], tap_excludes=["31/0"]),
        _tie(name="substrate_vss", well_layer=None, well_boxes=[[box_left, 0, 16, 6]]),
    ]
    report = _run(tmp_path, "boxed", stream, ties)
    assert report["erc_coverage"]["skipped"] == []
    assert _disclosed(report) == []


@pytest.mark.parametrize("reverse", [False, True])
def test_multi_layer_selectors_keep_their_boolean_meaning(tmp_path, reverse):
    stream = _Stream()
    stream.well(0, 0, 12, 6)
    stream.tap(1, 1, 3, 3, "VDD", implants=(NPLUS,))
    stream.tap(7, 1, 9, 3, "VDD")
    selectors = [
        _tie(name="require_pair", tap_requires=["32/0", "61/0"]),
        _tie(name="exclude_pair", tap_excludes=["61/0", "32/0"]),
    ]
    if reverse:
        selectors.reverse()
    ties = [_tie("VDD"), *selectors, _tie(name="pplus", tap_requires=["31/0"])]
    report = _run(tmp_path, "selector_order", stream, ties)
    assert report["erc_coverage"]["skipped"] == []
    assert _disclosed(report) == [
        _entry(
            WIDE_WELL,
            "distinct_tap_classes",
            tap_classes=[
                _spec_class("tap_excludes", "exclude_pair", ["32/0", "61/0"]),
                _spec_class("tap_requires", "pplus", ["31/0"]),
            ],
        )
    ]


@pytest.mark.parametrize("pplus_present", [False, True])
def test_partial_deck_and_spec_share_evidence(tmp_path, monkeypatch, pplus_present):
    deck = replace(_resolve_deck("gf180mcu"), tap_pplus=None)
    monkeypatch.setattr("klayout_tools.erc._resolve_deck", lambda name: deck)
    stream = _Stream()
    stream.well(0, 0, 12, 6)
    stream.tap(1, 1, 3, 3, "VDD", implants=(NPLUS,))
    if pplus_present:
        stream.tap(7, 1, 9, 3, "VDD")
    # Both spec keys and the deck identify the same N+ marker.
    ties = [
        _tie("VDD"),
        _narrowed("nplus", "20/0", {"tap_requires": ["32/0"]}, "VSS"),
        _narrowed("exclude_nplus", "20/0", {"tap_excludes": ["32/0"]}, "VSS"),
        _narrowed("pplus", "20/0", {"tap_requires": ["31/0"]}, "VSS"),
    ]
    report = _run(tmp_path, "partial_deck", stream, ties, deck="custom")
    expected = _entry(
        WIDE_WELL,
        "distinct_tap_classes",
        tap_classes=[
            NPLUS_CLASS,
            _spec_class("tap_requires", "pplus", ["31/0"]),
        ],
    )
    assert _disclosed(report) == ([expected] if pplus_present else [])


@pytest.mark.parametrize(
    ("key", "extra_marker", "disclosed"),
    [
        ("tap_requires", True, False),
        ("tap_excludes", False, False),
        ("tap_excludes", True, True),
    ],
)
def test_compound_selector_sharing_a_deck_implant(
    tmp_path, key, extra_marker, disclosed
):
    stream = _Stream()
    stream.well(0, 0, 6, 6)
    implants = (NPLUS, (61, 0)) if extra_marker else (NPLUS,)
    stream.tap(1, 1, 3, 3, "VDD", implants=implants)
    ties = [_tie("VDD"), _narrowed("selector", "20/0", {key: ["32/0", "61/0"]}, "VDD")]
    report = _run(tmp_path, "compound", stream, ties, deck="gf180mcu")
    expected = _entry(
        FOREIGN_WELL,
        "distinct_tap_classes",
        tap_classes=[
            NPLUS_CLASS,
            _spec_class(key, "selector", ["32/0", "61/0"]),
        ],
    )
    assert _disclosed(report) == ([expected] if disclosed else [])


@pytest.mark.parametrize("deck", [None, "gf180mcu"])
@pytest.mark.parametrize("extra_marker", [False, True])
def test_selector_union_needs_an_independent_observed_marker(
    tmp_path, deck, extra_marker
):
    stream = _Stream()
    stream.well(0, 0, 6, 6)
    implants = (NPLUS, (61, 0)) if extra_marker else (NPLUS,)
    stream.tap(1, 1, 3, 3, "VDD", implants=implants)
    ties = [
        _tie("VDD"),
        _tie("VDD", name="exclude_either", tap_excludes=["32/0", "61/0"]),
        _tie("VDD", name="require_nplus", tap_requires=["32/0"]),
    ]

    report = _run(tmp_path, "selector_union", stream, ties, deck=deck)

    assert report["erc_coverage"]["skipped"] == []
    assert [
        entry["reason"] for entry in _disclosed(report) if entry["id"] == TIE_ID
    ] == (["distinct_tap_classes"] if extra_marker else [])
