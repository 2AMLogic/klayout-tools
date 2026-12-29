"""Summed density across drawing layers and their fill destinations."""

from __future__ import annotations

import pytest

from helpers.fill_rules_fixture import (
    FIN,
    FIN_FILL,
    FIN_FILL2,
    GATE,
    GATE_FILL,
    NO_FILL,
    WIRE,
    density,
    entry,
    fill_in,
    gate_entry,
    miss,
    rules,
    run,
    split_entry,
    write,
)


def _sum(layers, minimum):
    return {
        "sum_min_density": {"layers": [list(lay) for lay in layers], "min": minimum}
    }


def test_a_summed_minimum_counts_the_other_layers_drawing(tmp_path):
    """Window (0, 0) starts at 0.4 from WIRE, so it needs three tiles for
    0.5; the others need thirteen each."""
    src = write(tmp_path / "in.gds", [(WIRE, (0, 0, 5, 2))])
    path = rules(tmp_path, entry(**_sum([WIRE], 0.5)))
    out = tmp_path / "out.gds"

    e = run(src, path, out, extent_um=(0, 0, 10, 10), window_um=5)["layers"][0]

    assert e["fill_shape_count"] == 3 + 3 * 13
    assert (e["misses"], e["target_reached"]) == ([], True)
    assert e["min_density"] is None


def test_the_sum_adds_per_layer_areas_and_the_fill_goes_to_the_entry(tmp_path):
    """Overlapping shapes on two layers count twice; the fill lands on the
    stating entry's fill layer only."""
    src = write(tmp_path / "in.gds", [(WIRE, (0, 0, 5, 2)), (GATE, (0, 0, 5, 2))])
    path = rules(tmp_path, entry(**_sum([WIRE, GATE], 0.6)))
    out = tmp_path / "out.gds"

    e = run(src, path, out, extent_um=(0, 0, 10, 10), window_um=5)["layers"][0]

    assert e["fill_shape_count"] == 3 * 15
    assert (e["misses"], e["target_reached"]) == ([], True)
    fill, layout = fill_in(out, FIN_FILL)
    assert fill.count() == e["fill_shape_count"]
    assert layout.find_layer(*GATE_FILL) is None


def test_the_sum_sees_the_fill_the_other_entries_add_in_the_run(tmp_path):
    """GATE's entry fills its layer first, which meets the sum on its own:
    FIN adds nothing while GATE is in the run, and everything without it."""
    src = write(tmp_path / "in.gds")
    path = rules(tmp_path, entry(**_sum([GATE], 0.5)), gate_entry())
    out = tmp_path / "out.gds"

    fin, gate = run(src, path, out, extent_um=(0, 0, 10, 10), window_um=5)["layers"]
    assert [(e["layer"], e["fill_shape_count"]) for e in (fin, gate)] == [
        ("10/0", 0),
        ("20/0", 100),
    ]
    assert (fin["misses"], gate["misses"]) == ([], [])

    [narrowed] = run(
        src, path, out, extent_um=(0, 0, 10, 10), window_um=5, layers=[FIN]
    )["layers"]
    assert narrowed["fill_shape_count"] == 4 * 13
    assert narrowed["misses"] == []


def test_a_summed_layer_left_out_by_layers_counts_its_input_fill_only(tmp_path):
    """With GATE's entry out of the run the sum sees GATE's drawing and the
    fill already in the input, 2 of 25 in one window, and nothing is added
    for it."""
    src = write(tmp_path / "in.gds", [(GATE_FILL, (0, 0, 2, 1))])
    path = rules(tmp_path, entry(**_sum([GATE], 0.5)), gate_entry())
    out = tmp_path / "out.gds"

    [e] = run(src, path, out, extent_um=(0, 0, 10, 10), window_um=5, layers=[FIN])[
        "layers"
    ]

    assert e["fill_shape_count"] == 11 + 3 * 13
    assert e["misses"] == []
    assert fill_in(out, GATE_FILL)[0].count() == 1


def test_a_window_below_the_summed_minimum_is_a_sum_miss(tmp_path):
    src = write(tmp_path / "in.gds", [(NO_FILL, (5, 5, 10, 10))])
    path = rules(tmp_path, entry(exclude_layers=[list(NO_FILL)], **_sum([WIRE], 0.5)))
    out = tmp_path / "out.gds"

    e = run(src, path, out, extent_um=(0, 0, 10, 10), window_um=5)["layers"][0]

    assert e["misses"] == [miss((5, 5, 10, 10), "sum_min", 0.0, 5)]
    assert e["target_reached"] is False
    assert e["fill_shape_count"] == 3 * 13


def test_the_minimums_and_the_maximum_are_listed_per_window(tmp_path):
    """Window (0, 0) is kept out and fails both minimums, at 0.0 of its own
    and 0.4 summed. Window (5, 0) is drawn past the maximum, so it gets no
    fill and fails the sum and the maximum; the sum pulls the rest up to
    the maximum's seven tiles, 0.28, and they still fail it. Within a window
    the minimums come before the maximum."""
    src = write(
        tmp_path / "in.gds",
        [(NO_FILL, (0, 0, 5, 5)), (WIRE, (0, 0, 5, 2)), (FIN, (5, 0, 8, 3))],
    )
    path = rules(
        tmp_path,
        entry(
            exclude_layers=[list(NO_FILL)],
            min_density=0.2,
            max_density=0.3,
            **_sum([WIRE], 0.6),
        ),
    )
    out = tmp_path / "out.gds"

    e = run(src, path, out, extent_um=(0, 0, 10, 10), window_um=5)["layers"][0]

    assert [
        (m["missed"], m["window_um"]["left"], m["window_um"]["bottom"])
        for m in e["misses"]
    ] == [
        ("min", 0, 0),
        ("sum_min", 0, 0),
        ("sum_min", 5, 0),
        ("max", 5, 0),
        ("sum_min", 0, 5),
        ("sum_min", 5, 5),
    ]
    assert [m["density_after"] for m in e["misses"]] == [
        0.0,
        0.4,
        0.36,
        0.36,
        0.28,
        0.28,
    ]
    assert e["fill_shape_count"] == 2 * 7
    assert e["target_reached"] is False


def test_sum_counts_both_fill_destinations_with_and_without_their_rule(tmp_path):
    """The two existing rectangles overlap. Together they cover three of the
    four columns. Running the split rule also fills the fourth column."""
    src = write(
        tmp_path / "in.gds",
        [(FIN_FILL, (0, 0, 2, 4)), (FIN_FILL2, (1, 0, 3, 4))],
    )
    path = rules(tmp_path, gate_entry(**_sum([FIN], 1)), split_entry())
    out = tmp_path / "out.gds"

    gate, fin = run(src, path, out, extent_um=(0, 0, 4, 4), window_um=4)["layers"]

    both = fill_in(out, FIN_FILL)[0] + fill_in(out, FIN_FILL2)[0]
    assert density(both, 0, 0, 4, 4) == 1
    assert fin["fill_shape_count"] == 4
    assert (gate["fill_shape_count"], gate["misses"]) == (0, [])

    [gate] = run(src, path, out, extent_um=(0, 0, 4, 4), window_um=4, layers=[GATE])[
        "layers"
    ]

    assert (gate["fill_shape_count"], gate["misses"]) == (4, [])
    assert density(fill_in(out, GATE_FILL)[0], 0, 0, 4, 4) == 0.25


@pytest.mark.parametrize(
    ("minimum", "count_per_destination", "expected_misses"),
    [
        (0.75, 6, []),
        (
            0.5,
            4,
            [miss((0, 0, 4, 4), "sum_min", 0.5, 4)],
        ),
    ],
)
def test_later_split_fill_counts_in_an_earlier_summed_minimum_report(
    tmp_path, minimum, count_per_destination, expected_misses
):
    src = write(tmp_path / "in.gds", [(NO_FILL, (0, 0, 4, 4))])
    path = rules(
        tmp_path,
        gate_entry(exclude_layers=[NO_FILL], **_sum([FIN], 0.75)),
        split_entry(**_sum([WIRE], minimum)),
    )
    out = tmp_path / "out.gds"

    gate, fin = run(src, path, out, extent_um=(0, 0, 4, 4), window_um=4)["layers"]

    assert fin["fill_counts"] == {
        "10/4": count_per_destination,
        "10/5": count_per_destination,
    }
    assert gate["fill_shape_count"] == 0
    assert gate["target_reached"] == (not expected_misses)
    assert gate["misses"] == expected_misses


@pytest.mark.parametrize("sum_first", [True, False])
def test_a_summed_minimum_keeps_its_spacing_to_fill_it_counts(tmp_path, sum_first):
    """FIN's sum counts GATE's fill, which FIN's own tiles keep 1 um from:
    GATE is filled first in either file order, its cap giving two rows."""
    src = write(tmp_path / "in.gds")
    fin_rule = entry(spacing_to={"20/0": 1.0}, **_sum([GATE], 0.5))
    gate_rule = gate_entry(max_density=0.2)
    entries = [fin_rule, gate_rule] if sum_first else [gate_rule, fin_rule]
    out = tmp_path / "out.gds"

    report = run(
        src, rules(tmp_path, *entries), out, extent_um=(0, 0, 10, 10), window_um=10
    )

    counts = {e["layer"]: e["fill_shape_count"] for e in report["layers"]}
    assert counts == {"10/0": 30, "20/0": 20}
    assert [e["misses"] for e in report["layers"]] == [[], []]
    assert density(fill_in(out, GATE_FILL)[0], 0, 0, 10, 2) == 1.0
    assert density(fill_in(out, FIN_FILL)[0], 0, 3, 10, 6) == 1.0
