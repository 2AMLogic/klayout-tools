"""A ``klt fill --rules`` file holding both ``patterns`` and ``enclosed_by``
entries (issues #11053 and #11066)."""

from __future__ import annotations

import pytest

from helpers.fill_rules_fixture import (
    FIN_FILL,
    GATE,
    GATE_FILL,
    VIA_FILL,
    entry,
    fill_in,
    member,
    pattern,
    rules,
    run,
    via_entry,
    write,
)
from klayout_tools.fill import FillError

#: One 1 x 1 um rectangle on 20/4 per 4 um cell.
_TILES = pattern(member(GATE_FILL), pitch_um=(4.0, 4.0))


def _via_inside(producer, **group):
    return via_entry(
        enclosed_by=[{"fill_layer": list(producer), "margin_um": 0.0, **group}]
    )


def test_an_enclosed_entry_and_a_pattern_fill_in_one_run(tmp_path):
    src = write(tmp_path / "in.gds")
    out = tmp_path / "out.gds"
    path = rules(tmp_path, _via_inside(FIN_FILL), entry(), patterns=[_TILES])

    report = run(src, path, out, extent_um=(0, 0, 8, 8), window_um=8.0)

    via, fin = report["layers"]
    [pat] = report["patterns"]
    assert via["fill_shape_count"] == fin["fill_shape_count"] == 64
    assert pat["placement_count"] == 4
    assert via["enclosed_by"] == [
        {"fill_layer": "10/4", "drawn_layers": [], "margin_um": 0.0}
    ]
    assert "enclosed_by" not in pat["levels"][0]
    assert fill_in(out, VIA_FILL)[0].count() == 64
    assert fill_in(out, GATE_FILL)[0].count() == 4


@pytest.mark.parametrize(
    "via, message",
    [
        (_via_inside(GATE_FILL), "20/4 is no entry's fill_layer"),
        (
            _via_inside(FIN_FILL, drawn_layers=[list(GATE_FILL)]),
            "drawn_layers\\[0\\] 20/4 is the fill_layer of",
        ),
    ],
    ids=["producer", "drawn-layer"],
)
def test_a_group_cannot_name_a_pattern_levels_fill(tmp_path, via, message):
    src = write(tmp_path / "in.gds", [(GATE, (10, 10, 11, 11))])
    out = tmp_path / "out.gds"
    path = rules(tmp_path, via, entry(), patterns=[_TILES])

    with pytest.raises(FillError, match=message):
        run(src, path, out)

    assert not out.exists()
