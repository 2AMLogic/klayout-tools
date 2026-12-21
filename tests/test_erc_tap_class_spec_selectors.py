"""Issue #10122: spec selectors as the known tap classes.

Without an applicable deck, the ``tap_requires``/``tap_excludes`` sets that
``ties[]`` entries declare on the dedicated tie's own ``tap_layer`` are what
the tool knows about tap classes there. Fixtures come from
``tests/test_erc_tap_class_coverage.py``.
"""

from __future__ import annotations

from test_erc_tap_class_coverage import (
    FOREIGN_WELL,
    NPLUS,
    PPLUS,
    TIE_ID,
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
