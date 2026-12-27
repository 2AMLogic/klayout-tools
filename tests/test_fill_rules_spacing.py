"""``klt fill --rules``: each keep-out marker's own distance and the spacing
to neighbouring layers (issue #11050), over one or two fill layers. The
process is invented (``tests/helpers/fill_rules_fixture.py``).
"""

from __future__ import annotations

import pytest

from helpers.fill_rules_fixture import (
    FIN,
    FIN_FILL,
    FIN_FILL2,
    GATE,
    GATE_FILL,
    NO_FILL,
    VIA_FILL,
    corners,
    entry,
    fill_in,
    gate_entry,
    region,
    rules,
    run,
    split_entry,
    via_entry,
    write,
)


def test_a_keep_out_marker_can_carry_its_own_distance(tmp_path):
    src = write(tmp_path / "in.gds", [(NO_FILL, (10, 10, 12, 12))])
    path = rules(
        tmp_path,
        entry(exclude_layers=[{"layer": list(NO_FILL), "spacing_um": 1.5}]),
    )
    out = tmp_path / "out.gds"

    report = run(src, path, out)

    fin, _ = fill_in(out, FIN_FILL)
    assert (fin & region(8.5, 8.5, 13.5, 13.5)).is_empty()
    assert not (fin - region(8.5, 8.5, 13.5, 13.5)).is_empty()
    assert [e["exclude_layers"] for e in report["layers"]] == [["90/5"]]
    assert [e["exclude_spacing_um"] for e in report["layers"]] == [{"90/5": 1.5}]


@pytest.mark.parametrize("right", [12.0, 12.001], ids=["exactly", "one_dbu_closer"])
@pytest.mark.parametrize("kind", ["marker", "neighbour"])
def test_a_shape_at_exactly_the_distance_is_allowed_and_one_dbu_closer_is_not(
    tmp_path, kind, right
):
    """Edge to edge: a tile whose edge is at the distance is placed, and is
    not when the shape is one dbu nearer. ``right`` is 12.0 at exactly 1 um
    from the tile at 13, and one dbu past it otherwise."""
    edge = (10, 10, right, 12)
    if kind == "marker":
        src = write(tmp_path / "in.gds", [(NO_FILL, edge)])
        path = rules(
            tmp_path,
            entry(exclude_layers=[{"layer": list(NO_FILL), "spacing_um": 1.0}]),
        )
    else:
        src = write(tmp_path / "in.gds", [(GATE, edge)])
        path = rules(tmp_path, entry(spacing_to={"20/0": 1.0}), gate_entry())
    out = tmp_path / "out.gds"

    run(src, path, out)

    fin, _ = fill_in(out, FIN_FILL)
    at_distance = region(13, 10, 14, 11)
    assert (fin & at_distance).is_empty() is (right > 12.0)
    assert (fin & region(12, 10, 13, 11)).is_empty()


def test_a_neighbour_spacing_holds_to_its_drawn_shapes_and_its_fill(tmp_path):
    src = write(
        tmp_path / "in.gds", [(GATE, (10, 10, 12, 12)), (GATE_FILL, (20, 20, 22, 22))]
    )
    path = rules(tmp_path, entry(spacing_to={"20/0": 1.0}), gate_entry())
    out = tmp_path / "out.gds"

    report = run(src, path, out)

    fin, _ = fill_in(out, FIN_FILL)
    for keep_off in (region(9, 9, 13, 13), region(19, 19, 23, 23)):
        assert (fin & keep_off).is_empty()
        assert not (fin - keep_off).is_empty()
    assert [e["spacing_to"] for e in report["layers"]] == [{"20/0": 1.0}, {}]
    assert report["layers"][0]["density_before"] == {
        "min": 0.0,
        "max": 0.0,
        "mean": 0.0,
    }


def test_a_neighbour_without_an_entry_counts_its_drawn_shapes_only(tmp_path):
    src = write(
        tmp_path / "in.gds", [((30, 0), (10, 10, 12, 12)), ((30, 4), (20, 20, 22, 22))]
    )
    path = rules(tmp_path, entry(spacing_to={"30/0": 1.0}))
    out = tmp_path / "out.gds"

    run(src, path, out)

    fin, _ = fill_in(out, FIN_FILL)
    assert (fin & region(9, 9, 13, 13)).is_empty()
    assert not (fin & region(20, 20, 22, 22)).is_empty()


@pytest.mark.parametrize(
    "naming_first", [True, False], ids=["naming_first", "named_first"]
)
def test_the_same_run_distance_holds_whichever_entry_is_listed_first(
    tmp_path, naming_first
):
    """Only the fin entry names the gate layer, yet the gate's new fill keeps
    the distance too, whether it is filled before or after the fin's. The
    first entry's fill is sparse (a 1 um tile every 8 um), so the second has
    room to fill around them: every tile that is clear of them on one axis
    (1600 - 23^2)."""
    src = write(tmp_path / "in.gds")
    naming, named = entry(spacing_to={"20/0": 2.0}), gate_entry()
    first, second = (naming, named) if naming_first else (named, naming)
    first["fill_gap_um"] = 7.0
    path = rules(tmp_path, first, second)
    out = tmp_path / "out.gds"

    report = run(src, path, out)

    assert [e["fill_shape_count"] for e in report["layers"]] == [25, 1071]
    regions = [
        fill_in(out, lay)[0] for lay in (first["fill_layer"], second["fill_layer"])
    ]
    assert (regions[0].sized(2000) & regions[1]).is_empty()
    assert (regions[0] & regions[1]).is_empty()


def test_when_both_entries_name_each_other_the_larger_distance_applies(tmp_path):
    """Each entry is run alone (``--layers``), so only the other's drawn
    shapes are at stake: each keeps the gate's 3.0, not the fin's 1.0."""
    src = write(
        tmp_path / "in.gds", [(GATE, (10, 10, 12, 12)), (FIN, (30, 30, 31, 31))]
    )
    path = rules(
        tmp_path,
        entry(spacing_to={"20/0": 1.0}),
        gate_entry(spacing_to={"10/0": 3.0}),
    )
    out = tmp_path / "out.gds"

    run(src, path, out, layers=[FIN])
    fin, _ = fill_in(out, FIN_FILL)
    assert (fin & region(7, 7, 15, 15)).is_empty()
    assert not (fin & region(6, 7, 7, 15)).is_empty()

    run(src, path, out, layers=[GATE])
    gate, _ = fill_in(out, GATE_FILL)
    assert (gate & region(27, 27, 34, 34)).is_empty()
    assert not (gate & region(34, 27, 35, 34)).is_empty()


def test_a_neighbour_left_out_of_the_run_still_counts_in_both_directions(tmp_path):
    """``--layers`` narrows what is filled, not which entries are read: the
    gate's fill in the input keeps the fin's fill off, and so does the
    distance the gate's entry asks for."""
    src = write(
        tmp_path / "in.gds", [(GATE, (20, 20, 22, 22)), (GATE_FILL, (10, 10, 12, 12))]
    )
    out = tmp_path / "out.gds"
    for gate in (gate_entry(), gate_entry(spacing_to={"10/0": 1.0})):
        report = run(
            src,
            rules(tmp_path, entry(spacing_to={"20/0": 1.0}), gate),
            out,
            layers=[FIN],
        )

        fin, _ = fill_in(out, FIN_FILL)
        assert [e["layer"] for e in report["layers"]] == ["10/0"]
        for keep_off in (region(9, 9, 13, 13), region(19, 19, 23, 23)):
            assert (fin & keep_off).is_empty()
            assert not (fin - keep_off).is_empty()


def test_a_neighbour_spacing_counts_the_fill_on_both_of_its_destinations(tmp_path):
    """The neighbour is split over two fill layers (issue #11052): input fill
    on either destination keeps the other entry's fill off."""
    src = write(
        tmp_path / "in.gds",
        [(FIN_FILL, (10, 10, 12, 12)), (FIN_FILL2, (20, 20, 22, 22))],
    )
    path = rules(tmp_path, split_entry(), gate_entry(spacing_to={"10/0": 1.0}))
    out = tmp_path / "out.gds"

    run(src, path, out, layers=[GATE])

    gate, _ = fill_in(out, GATE_FILL)
    for keep_off in (region(9, 9, 13, 13), region(19, 19, 23, 23)):
        assert (gate & keep_off).is_empty()
        assert not (gate - keep_off).is_empty()


@pytest.mark.parametrize(
    "split_first", [True, False], ids=["split_first", "split_second"]
)
def test_the_same_run_distance_covers_both_destinations(tmp_path, split_first):
    """A split entry's new fill keeps the distance on both destinations,
    whether it is the fill kept off or the fill keeping off."""
    src = write(tmp_path / "in.gds")
    split, gate = split_entry(spacing_to={"20/0": 2.0}), gate_entry()
    first, second = (split, gate) if split_first else (gate, split)
    first["fill_gap_um"] = 7.0
    path = rules(tmp_path, first, second)
    out = tmp_path / "out.gds"

    run(src, path, out)

    fin, fin2, other = (
        fill_in(out, lay)[0] for lay in (FIN_FILL, FIN_FILL2, GATE_FILL)
    )
    assert not (fin.is_empty() or fin2.is_empty() or other.is_empty())
    assert ((fin + fin2).sized(2000) & other).is_empty()


@pytest.mark.parametrize(("spacing", "columns"), [(0, (5, 6, 8, 9)), (1, (5, 9))])
def test_enclosure_order_also_applies_to_reverse_neighbour_spacing(
    tmp_path, spacing, columns
):
    """The gate waits for the fin's second destination, so it must also
    keep the distance requested by the via entry that filled in the meantime.
    """
    src = write(tmp_path / "in.gds")
    path = rules(
        tmp_path,
        gate_entry(enclosed_by=[{"fill_layer": list(FIN_FILL2), "margin_um": 0}]),
        via_entry(fill_size_um=[1, 10], grid_um=[7, 10], spacing_to={"20/0": spacing}),
        split_entry(fill_size_um=5),
    )
    out = tmp_path / "out.gds"

    report = run(src, path, out, extent_um=(0, 0, 10, 10))

    assert [row["layer"] for row in report["layers"]] == ["20/0", "30/0", "10/0"]
    assert corners(out, VIA_FILL) == [(0, 0, 1, 10), (7, 0, 8, 10)]
    assert corners(out, GATE_FILL) == [
        (x, y, x + 1, y + 1) for x in columns for y in range(10)
    ]
