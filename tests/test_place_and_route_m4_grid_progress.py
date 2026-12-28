"""What the ASAP7 M4 grid repair says on the merge's log (issue #11644): its
target count before the first repair, then ``<done>/<n> targets`` on the
pass's own lines. The narration every pass shares is in
``test_place_and_route_post_route_progress.py``.
"""

from __future__ import annotations

import io
import re

import klayout.db as kdb

from klayout_tools import place_and_route_m4_grid as m4_grid
from klayout_tools import place_and_route_post_route as post_route
from test_place_and_route_post_route_progress import _events


def _m4_stub_layout(
    boxes: list[tuple[int, int, int, int]],
) -> tuple[kdb.Layout, kdb.Cell]:
    """An ASAP7 M4-only layout holding ``boxes`` given in nanometres."""
    layout = kdb.Layout()
    layout.dbu = 0.00025
    top = layout.create_cell("top")
    m4 = layout.layer(40, 0)
    for box in boxes:
        top.shapes(m4).insert(kdb.Box(*(round(v / 0.25) for v in box)))
    return layout, top


def _m4_grid_repair(layout, top) -> dict:
    return m4_grid.repair_m4_grid(
        kdb,
        layout=layout,
        top_cell=top,
        variant="asap7A",
        lef_to_gds={"M4": (40, 0)},
    )


def test_m4_grid_repair_says_its_target_count_before_the_first_repair(
    tmp_path, monkeypatch, capsys
):
    """Issue #11644: a pass that learns the size of its job says it on the
    log before it starts the work, so a run ended inside the repairs still
    records how many targets there were; its ``finished`` line then carries
    the ``-- done/total`` count."""
    layout, top = _m4_stub_layout(
        [
            (0, 53988, 300, 54012),
            (600, 53988, 900, 54012),
            (1200, 53988, 1500, 54012),
            # 20 nm from the third stub's end: no patch may draw toward it.
            (1520, 54000, 1700, 54024),
        ]
    )
    seen: list[str] = []
    real = m4_grid._repair_polygon

    def spy(*args, **kwargs):
        seen.append(log.getvalue())
        return real(*args, **kwargs)

    monkeypatch.setattr(m4_grid, "_repair_polygon", spy)
    log = io.StringIO()
    with post_route.post_route_progress(
        str(tmp_path / "out.gds"), hdl_toplevel="top", stream=log
    ):
        with post_route.post_route_step("m4_grid_repair"):
            report = _m4_grid_repair(layout, top)
    assert (report["targets"], report["repaired"], report["left"]) == (3, 2, 1)
    label = post_route.PROGRESS_LABEL
    assert len(seen) == 3
    assert f"{label}: m4_grid_repair found 3 targets\n" in seen[0]
    lines = [line for line in log.getvalue().splitlines() if " m4_grid_repair " in line]
    assert lines[0].startswith(f"{label}: m4_grid_repair started (")
    assert lines[1] == f"{label}: m4_grid_repair found 3 targets"
    assert re.fullmatch(
        rf"{re.escape(label)}: m4_grid_repair finished in [\d.]+s \(\d+s total\)"
        " -- 3/3 targets",
        lines[-1],
    )
    assert _events(log.getvalue()) == [
        ("m4_grid_repair", "started"),
        ("m4_grid_repair", "finished"),
    ]

    # One target reads in the singular; a pass with nothing to repair (the
    # same layout again) says nothing more than its own two lines.
    layout, top = _m4_stub_layout([(0, 53988, 300, 54012)])
    log = io.StringIO()
    with post_route.post_route_progress(
        str(tmp_path / "out.gds"), hdl_toplevel="top", stream=log
    ):
        with post_route.post_route_step("m4_grid_repair"):
            assert _m4_grid_repair(layout, top)["repaired"] == 1
        with post_route.post_route_step("m4_grid_repair"):
            assert _m4_grid_repair(layout, top)["status"] == "clean"
    assert f"{label}: m4_grid_repair found 1 target\n" in log.getvalue()
    assert "targets" not in log.getvalue().replace("-- 1/1 targets", "")
    assert _events(log.getvalue()) == [
        ("m4_grid_repair", "started"),
        ("m4_grid_repair", "finished"),
        ("m4_grid_repair", "started"),
        ("m4_grid_repair", "finished"),
    ]
    # Without a log, neither the note nor the count writes anything.
    assert _m4_grid_repair(layout, top)["status"] == "clean"
    post_route.post_route_note("outside a merge")
    post_route.post_route_count(1, 1, "targets")
    assert capsys.readouterr().err == ""
