"""Issue #9357: ``ties[].net`` must be a string, and
``erc_coverage.well_selection_coverage`` discloses the drawn well shapes no
``ties[]`` entry's well-side selection claims.

New file rather than a ``tests/test_erc.py`` addition: that file sits at its
file-size baseline. The layouts are the issue's own synthetic stream (flat,
top cell ``TOP``, gf180mcu layer numbers): 4x4 um Nwell blocks, each holding
an N+ tap (``Comp`` and ``Nplus``) under a labelled Metal1 strip, beside a
PMOS diffusion that gives ``tap_requires`` something to remove so the ties
are not themselves tap-degenerate.
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

from klayout_tools.erc import ErcError, _parse_erc_spec, run_erc, validate_erc_spec
from klayout_tools.erc_well_regions import _well_selection_coverage

DBU = 0.001

NWELL = (21, 0)
PWELL = (20, 0)
COMP = (22, 0)
PPLUS = (31, 0)
NPLUS = (32, 0)
CONTACT = (33, 0)
METAL1 = (34, 0)
METAL1_LABEL = (34, 10)
MARKER = (64, 0)


def _um(value: float) -> int:
    return int(round(value / DBU))


def _tie(name: str, net, **extra) -> dict:
    """One ``ties[]`` entry in the issue's spelling; ``net`` is passed
    through verbatim so the non-string cases reach the parser uncoerced."""
    return {
        "name": name,
        "well_layer": "21/0",
        "tap_layer": "22/0",
        "tap_requires": ["32/0"],
        "connect_to": "Metal1",
        "net": net,
        **extra,
    }


def _spec(ties: list[dict]) -> dict:
    return {
        "stackup": [
            {"name": "poly2", "layer": "30/0", "role": "gate", "active_layer": "22/0"},
            {"name": "Metal1", "layer": "34/0", "label_layer": "34/10"},
        ],
        "vias": [{"name": "Contact", "layer": "33/0", "between": ["poly2", "Metal1"]}],
        "nets": [{"name": "VA", "kind": "supply"}, {"name": "VB", "kind": "supply"}],
        "ties": ties,
    }


def _layout(*wells: dict) -> kdb.Layout:
    """A flat ``TOP`` cell with one well per ``wells`` entry; see
    :func:`_well` for the keywords."""
    layout = kdb.Layout()
    layout.dbu = DBU
    top = layout.create_cell("TOP")
    for well in wells:
        _well(top, layout, **well)
    return layout


def _well(
    top,
    layout,
    x: float,
    *,
    layer=NWELL,
    net: str | None = None,
    tap: bool = True,
    strap_from: float | None = None,
) -> None:
    """One well at ``x``: the drawn ``(x, 1)-(x+4, 5)`` block plus a PMOS
    diffusion. ``net`` draws a Metal1 strip over the well carrying that
    text; ``tap=False`` omits the N+ tap (the strip stays, so the well is
    untied but not unlabelled); ``strap_from`` extends the strip back to
    that x, joining it to the strip of the well drawn there so the two are
    one labelled island."""

    def box(left, bottom, right, top_) -> kdb.Box:
        return kdb.Box.new(_um(left), _um(bottom), _um(right), _um(top_))

    def shapes(layer_id) -> kdb.Shapes:
        return top.shapes(layout.layer(*layer_id))

    shapes(layer).insert(box(x, 1, x + 4, 5))
    shapes(COMP).insert(box(x + 2.5, 3.5, x + 3.5, 4.5))
    shapes(PPLUS).insert(box(x + 2.5, 3.5, x + 3.5, 4.5))
    if tap:
        shapes(COMP).insert(box(x + 1, 2, x + 2, 3))
        shapes(NPLUS).insert(box(x + 1, 2, x + 2, 3))
        shapes(CONTACT).insert(box(x + 1.3, 2.3, x + 1.7, 2.7))
    if net is not None:
        left = x + 0.5 if strap_from is None else strap_from
        shapes(METAL1).insert(box(left, 2.25, x + 3, 2.75))
        shapes(METAL1_LABEL).insert(kdb.Text(net, kdb.Trans(_um(x + 1.5), _um(2.5))))


def _run(tmp_path, stem: str, layout: kdb.Layout, ties: list[dict]) -> dict:
    gds = tmp_path / f"{stem}.gds"
    layout.write(str(gds))
    spec_path = tmp_path / f"{stem}.erc.json"
    spec_path.write_text(json.dumps(_spec(ties)))
    return run_erc(str(gds), str(spec_path))


def _coverage(report: dict) -> list[dict]:
    return report["erc_coverage"]["well_selection_coverage"]


# The issue's two box-selected entries: one per sub-block, on one stream.
_BOXED_PAIR = [
    _tie("a", "VA", well_requires_boxes=[[0, 0, 10, 10]]),
    _tie("b", "VB", well_requires_boxes=[[15, 0, 30, 10]]),
]
# The same two, with ``b``'s box grown to reach a third sub-block at x=40.
_WIDE_PAIR = [
    _tie("a", "VA", well_requires_boxes=[[0, 0, 10, 10]]),
    _tie("b", "VB", well_requires_boxes=[[15, 0, 50, 10]]),
]
_TWO_WELLS = ({"x": 1, "net": "VA"}, {"x": 20, "net": "VB"})
_THIRD_UNTIED = {"x": 40}
# The third sub-block on ``b``'s net, but with no tap of its own.
_THIRD_UNTIED_STRAPPED = {"x": 40, "net": "VB", "tap": False, "strap_from": 22}


# --- a non-string ``ties[].net`` is a spec error ---------------------------


@pytest.mark.parametrize(
    "net",
    [["VA", "VB"], ["VA"], 3, 2.5, None, {"name": "VA"}, True],
    ids=["list", "one-element-list", "int", "float", "null", "object", "bool"],
)
def test_a_non_string_tie_net_is_a_spec_error(tmp_path, net):
    """Before the fix ``str(entry["net"])`` turned ``["VA", "VB"]`` into a
    search for a label literally named ``"['VA', 'VB']"``: ``--validate-spec``
    said ``valid`` and the run reported ``erc.missing_tie`` on every well,
    with that string printed as the finding's ``net``."""
    gds = tmp_path / "bad_net.gds"
    _layout(*_TWO_WELLS).write(str(gds))
    spec_path = tmp_path / "bad_net.erc.json"
    spec_path.write_text(json.dumps(_spec([_tie("a", net)])))

    expected = r"ties\[0\]\.net must be a string naming one net \(got "
    expected += type(net).__name__ + r"\)"
    with pytest.raises(ErcError, match=expected):
        validate_erc_spec(spec_path)
    with pytest.raises(ErcError, match=expected):
        run_erc(str(gds), str(spec_path))


def test_a_string_tie_net_behaves_as_before(tmp_path):
    """A string net still validates, is still stripped, and an empty one is
    still the non-empty error it always was (not the string error)."""
    spec_path = tmp_path / "str_net.erc.json"
    spec_path.write_text(json.dumps(_spec([_tie("a", "  VA  ")])))
    assert validate_erc_spec(spec_path)["status"] == "valid"
    ties = _parse_erc_spec(spec_path)[5]
    assert ties[0]["net"] == "VA"

    blank_path = tmp_path / "blank_net.erc.json"
    blank_path.write_text(json.dumps(_spec([_tie("a", "   ")])))
    with pytest.raises(ErcError, match=r"ties\[0\]\.net must be non-empty"):
        validate_erc_spec(blank_path)


# --- ``erc_coverage.well_selection_coverage`` ------------------------------


def test_an_unselected_well_is_disclosed_while_the_verdict_stays_clean(tmp_path):
    """The issue's third reproduction row: two box-selected entries grade
    their sub-blocks, a third Nwell outside every box has no tap and no
    label, and nothing grades it. The report still reads ``clean`` -- the
    measure is disclosure, not a verdict -- but the silent well is now a
    number."""
    report = _run(
        tmp_path, "unselected", _layout(*_TWO_WELLS, _THIRD_UNTIED), _BOXED_PAIR
    )

    assert _coverage(report) == [
        {
            "well_layer": "21/0",
            "drawn_area_um2": 48.0,
            "uncovered_area_um2": 16.0,
            "uncovered_shape_count": 1,
            "uncovered_fraction": 0.333333,
        }
    ]
    assert report["erc_findings"] == []
    assert report["erc_status"] == "clean"
    assert report["erc_coverage"]["checked_by_well_assertion"] == [
        'erc.missing_tie:["a"]',
        'erc.missing_tie:["b"]',
    ]


def test_a_well_inside_a_selecting_box_leaves_nothing_uncovered(tmp_path):
    """The same stream with the third sub-block inside ``b``'s box (and
    tied to ``b``'s net through the strap): the partition covers the layer,
    and the measure says so."""
    third = {"x": 40, "net": "VB", "strap_from": 22}
    report = _run(tmp_path, "covered", _layout(*_TWO_WELLS, third), _WIDE_PAIR)

    (entry,) = _coverage(report)
    assert entry["drawn_area_um2"] == 48.0
    assert entry["uncovered_area_um2"] == 0.0
    assert entry["uncovered_shape_count"] == 0
    assert entry["uncovered_fraction"] == 0.0
    assert report["erc_findings"] == []
    assert report["erc_status"] == "clean"


def test_selecting_the_third_well_is_what_makes_its_missing_tie_visible(tmp_path):
    """The gap in one pair of runs: the same untied third well is ``clean``
    while no box selects it and a real ``erc.missing_tie`` once one does --
    which is exactly why the uncovered count has to be in the report."""
    layout = _layout(*_TWO_WELLS, _THIRD_UNTIED_STRAPPED)
    untied_outside = _run(tmp_path, "untied_outside", layout, _BOXED_PAIR)
    untied_inside = _run(tmp_path, "untied_inside", layout, _WIDE_PAIR)

    assert untied_outside["erc_status"] == "clean"
    assert _coverage(untied_outside)[0]["uncovered_shape_count"] == 1

    (finding,) = untied_inside["erc_findings"]
    assert finding["rule"] == "erc.missing_tie"
    assert finding["layer"] == "b"
    assert untied_inside["erc_status"] == "violations"
    assert _coverage(untied_inside)[0]["uncovered_shape_count"] == 0


def test_no_entry_without_a_selector_using_tie(tmp_path):
    """An unselected entry claims every shape on its layer, so there is no
    partition to measure: the key is present and empty, and the run is the
    issue's first reproduction row unchanged -- one entry, one false
    ``erc.missing_tie`` on the other sub-block's well."""
    report = _run(tmp_path, "unselected_tie", _layout(*_TWO_WELLS), [_tie("a", "VA")])

    assert _coverage(report) == []
    (finding,) = report["erc_findings"]
    assert finding["rule"] == "erc.missing_tie"
    assert finding["net"] == "VA"
    assert report["erc_status"] == "violations"


def test_an_asserted_substrate_region_is_not_a_drawn_layer(tmp_path):
    """``well_layer: null`` names no layer to measure, so a ``well_boxes``
    tie -- which spec validation already forbids a selector beside -- emits
    no entry, alone or beside a selecting tie on a drawn layer."""
    substrate = {
        "name": "sub",
        "well_layer": None,
        "well_boxes": [[0, 0, 10, 10]],
        "tap_layer": "22/0",
        "tap_requires": ["32/0"],
        "connect_to": "Metal1",
        "net": "VA",
    }
    alone = _run(tmp_path, "substrate_alone", _layout(*_TWO_WELLS), [substrate])
    assert _coverage(alone) == []
    assert (
        'erc.missing_tie:["sub"]' in alone["erc_coverage"]["checked_by_well_assertion"]
    )

    beside = _run(
        tmp_path, "substrate_beside", _layout(*_TWO_WELLS), [substrate, _BOXED_PAIR[1]]
    )
    assert [entry["well_layer"] for entry in _coverage(beside)] == ["21/0"]


def test_an_asserted_region_never_reaches_the_measure(tmp_path):
    """The helper's own guard: a record with no ``well_layer`` is skipped
    even if it carried a selector key, so a relaxed spec parser could not
    put a ``null`` layer into the report."""
    layout = _layout(*_TWO_WELLS)
    record = {
        "name": "sub",
        "well_layer": None,
        "well_requires_boxes": [[0, 0, 10, 10]],
        "well_region": kdb.Region(),
    }
    assert _well_selection_coverage(layout, layout.top_cell(), [record]) == []


def test_each_drawn_well_layer_gets_its_own_entry(tmp_path):
    """Two bias classes on two different drawn layers, each split by its
    own boxes: one entry per layer, sorted by ``(layer, datatype)``."""
    layout = _layout(
        {"x": 1, "net": "VA"},
        {"x": 8},
        {"x": 20, "net": "VB", "layer": PWELL},
        {"x": 28, "layer": PWELL},
    )
    ties = [
        _tie("a", "VA", well_requires_boxes=[[0, 0, 6, 10]]),
        _tie("b", "VB", well_layer="20/0", well_requires_boxes=[[16, 0, 26, 10]]),
    ]
    report = _run(tmp_path, "two_layers", layout, ties)

    assert [
        (entry["well_layer"], entry["drawn_area_um2"], entry["uncovered_area_um2"])
        for entry in _coverage(report)
    ] == [("20/0", 32.0, 16.0), ("21/0", 32.0, 16.0)]
    assert [entry["uncovered_shape_count"] for entry in _coverage(report)] == [1, 1]


def test_a_marker_layer_selection_counts_as_a_selector(tmp_path):
    """``well_requires`` partitions by a drawn marker rather than by boxes,
    but it is still a selection whose union can leave shapes out: a marker
    over the first well only leaves the other two uncovered."""
    layout = _layout(*_TWO_WELLS, _THIRD_UNTIED)
    top = layout.top_cell()
    top.shapes(layout.layer(*MARKER)).insert(
        kdb.Box.new(_um(1.5), _um(1.5), _um(2.5), _um(2.5))
    )
    report = _run(tmp_path, "marker", layout, [_tie("a", "VA", well_requires=["64/0"])])

    (entry,) = _coverage(report)
    assert entry["uncovered_area_um2"] == 32.0
    assert entry["uncovered_shape_count"] == 2
    assert entry["uncovered_fraction"] == 0.666667
    assert report["erc_coverage"]["checked_by_well_assertion"] == []


def test_an_unselected_entry_on_the_same_layer_claims_every_shape(tmp_path):
    """The union is over every entry on the layer, not only the selecting
    ones: an unselected ``a`` grades both wells (against its own net, which
    is the false finding #2339 exists to remove), so no shape is left
    ungraded even though ``b``'s box reaches one of them."""
    report = _run(
        tmp_path, "mixed", _layout(*_TWO_WELLS), [_tie("a", "VA"), _BOXED_PAIR[1]]
    )

    (entry,) = _coverage(report)
    assert entry["uncovered_area_um2"] == 0.0
    assert entry["uncovered_shape_count"] == 0
    assert report["erc_status"] == "violations"


def test_a_layer_that_draws_nothing_reports_a_null_fraction(tmp_path):
    """A selecting tie on a layer absent from the stream (skipped as
    ``empty_well_region``) still gets its entry: zero drawn, zero
    uncovered, and a fraction that says "not measured" rather than 0."""
    report = _run(
        tmp_path,
        "nothing_drawn",
        _layout(*_TWO_WELLS),
        [_tie("a", "VA", well_layer="99/0", well_requires_boxes=[[0, 0, 10, 10]])],
    )

    assert _coverage(report) == [
        {
            "well_layer": "99/0",
            "drawn_area_um2": 0.0,
            "uncovered_area_um2": 0.0,
            "uncovered_shape_count": 0,
            "uncovered_fraction": None,
        }
    ]
    assert report["erc_coverage"]["skipped"][0]["reason"] == "empty_well_region"
