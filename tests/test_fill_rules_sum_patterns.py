"""A summed minimum and exempt layers beside ``patterns`` entries."""

from __future__ import annotations

import pytest

from helpers.fill_rules_fixture import (
    FIN,
    FIN_FILL,
    GATE,
    GATE_FILL,
    density,
    entry,
    fill_in,
    level,
    member,
    pattern,
    rules,
    run,
    write,
)
from klayout_tools.fill import FillError


def _sum_on_gate(**overrides):
    return entry(
        sum_min_density={"layers": [list(GATE)], "min": 0.5},
        **overrides,
    )


def _gate_pattern(**limits):
    """1 x 1 um tiles on ``GATE_FILL``, abutting each other."""
    return pattern(
        member(GATE_FILL),
        levels=[level(GATE, GATE_FILL, **limits)],
        pitch_um=1.0,
    )


def test_the_sum_sees_the_fill_a_pattern_adds_in_the_run(tmp_path):
    """The pattern fills GATE first, which meets the sum on its own: FIN adds
    nothing while the pattern runs, and everything without it."""
    src = write(tmp_path / "in.gds")
    path = rules(tmp_path, _sum_on_gate(), patterns=[_gate_pattern()])
    out = tmp_path / "out.gds"

    report = run(src, path, out, extent_um=(0, 0, 10, 10), window_um=5)

    [fin], [placed] = report["layers"], report["patterns"]
    assert (fin["fill_shape_count"], placed["placement_count"]) == (0, 100)
    assert (fin["misses"], fin["target_reached"]) == ([], True)

    narrowed = run(src, path, out, extent_um=(0, 0, 10, 10), window_um=5, layers=[FIN])
    [fin] = narrowed["layers"]
    assert narrowed["patterns"] == []
    assert (fin["fill_shape_count"], fin["misses"]) == (4 * 13, [])


def test_a_summed_minimum_keeps_its_spacing_to_pattern_fill_it_counts(tmp_path):
    """The pattern's cap gives it two rows, which FIN's tiles keep 1 um from
    while counting them toward the sum."""
    src = write(tmp_path / "in.gds")
    path = rules(
        tmp_path,
        _sum_on_gate(spacing_to={"20/0": 1.0}),
        patterns=[_gate_pattern(max_density=0.2)],
    )
    out = tmp_path / "out.gds"

    report = run(src, path, out, extent_um=(0, 0, 10, 10), window_um=10)

    [fin], [placed] = report["layers"], report["patterns"]
    assert (fin["fill_shape_count"], placed["placement_count"]) == (30, 20)
    assert fin["misses"] == []
    assert density(fill_in(out, GATE_FILL)[0], 0, 0, 10, 2) == 1.0
    assert density(fill_in(out, FIN_FILL)[0], 0, 3, 10, 6) == 1.0


def test_the_sum_counts_a_levels_fill_already_in_the_input(tmp_path):
    """With the pattern left out, its level's fill in the input still counts:
    2 of 25 um2 in one window."""
    src = write(tmp_path / "in.gds", [(GATE_FILL, (0, 0, 2, 1))])
    path = rules(tmp_path, _sum_on_gate(), patterns=[_gate_pattern()])
    out = tmp_path / "out.gds"

    [fin] = run(src, path, out, extent_um=(0, 0, 10, 10), window_um=5, layers=[FIN])[
        "layers"
    ]

    assert (fin["fill_shape_count"], fin["misses"]) == (11 + 3 * 13, [])


@pytest.mark.parametrize(
    "keys",
    [
        {"max_density": 0.5, "exempt_layers": [list(GATE_FILL)]},
        {"sum_min_density": {"layers": [list(GATE_FILL)], "min": 0.5}},
    ],
)
def test_a_levels_fill_layer_is_not_another_entrys_to_name(tmp_path, keys):
    src = write(tmp_path / "in.gds")
    path = rules(tmp_path, entry(**keys), patterns=[_gate_pattern()])

    with pytest.raises(FillError, match=r"20/4 is the fill_layer of patterns\[0\]"):
        run(src, path, tmp_path / "out.gds", extent_um=(0, 0, 10, 10))
