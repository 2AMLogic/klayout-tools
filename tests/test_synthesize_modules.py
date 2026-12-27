"""The per-module rows of the `klt synthesize` report (issue #10755).

`synthesize_modules.module_rows` reads the same final `stat -liberty ... -json`
document `synthesize._read_stats` already parses and returns one row per
module definition under `hdl_toplevel`: `{module, instances, area_um2,
sequential_area_um2, instance_count}`, every figure for **one** instance of
the module with its submodules included. The byte-real Yosys captures it is
checked against are in `synthesize_modules_captures.py`; the optional
real-Yosys run of the issue's reproduction is in
`test_synthesize_modules_live.py`.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import synthesize, synthesize_modules
from klayout_tools.synthesize import run_synthesize
from synthesize_modules_captures import (
    _BB_033,
    _BB_067,
    _COMB_033,
    _COMB_067,
    _DEEP_033,
    _FLAT,
    _HIER_033,
    _HIER_067,
    _LAT_067,
    _PARAMOD_LEAF,
    _REPRO_033,
    _REPRO_067,
)
from test_synthesize import _setup_hierarchical_env, _stub_hierarchical_yosys


def _row(module, instances, area_um2, sequential_area_um2, instance_count):
    return {
        "module": module,
        "instances": instances,
        "area_um2": area_um2,
        "sequential_area_um2": sequential_area_um2,
        "instance_count": instance_count,
    }


def _rows(capture: dict, top: str = "top") -> list[dict]:
    return synthesize_modules.module_rows(capture, top)


def _write_stats(tmp_path: Path, capture: dict) -> str:
    path = tmp_path / "stats.json"
    path.write_text(json.dumps(capture), encoding="utf-8")
    return str(path)


def test_yosys_067_rows_already_include_submodules():
    """On Yosys 0.67 each block's own `area`/`sequential_area` is the whole
    subtree's, so the rows pass the figures through. `leaf` is instantiated
    twice under `mid` and nowhere else; the parameterised copy is its own
    module, instantiated once."""
    assert _rows(_HIER_067) == [
        _row(_PARAMOD_LEAF, 1, 762.048, 474.1632, 12),
        _row("leaf", 2, 508.032, 316.1088, 8),
        _row("mid", 1, 1016.064, 632.2176, 16),
        _row("top", 1, 2097.0432, 1185.408, 34),
    ]


def test_yosys_033_rows_roll_own_areas_up_through_the_hierarchy():
    """On Yosys 0.33 a block's `area` is its own cells only and a wrapper has
    none, so the rows sum each submodule's figure, scaled by its count:
    `mid` is 2 x 451.584 and `top` is 248.3712 + `mid` + the parameterised
    copy, which is `design.area`. The rollup is checked against that `design`
    figure, and equals Yosys's own here."""
    rows = _rows(_HIER_033)
    assert [(r["module"], r["instances"], r["instance_count"]) for r in rows] == [
        (_PARAMOD_LEAF, 1, 12),
        ("leaf", 2, 8),
        ("mid", 1, 16),
        ("top", 1, 34),
    ]
    assert [r["area_um2"] for r in rows] == pytest.approx(
        [677.376, 451.584, 903.168, 1828.9152]
    )
    assert rows[-1]["area_um2"] == _HIER_033["design"]["area"]
    assert all(r["sequential_area_um2"] is None for r in rows)


@pytest.mark.parametrize(
    ("capture", "area", "sequential", "count"),
    [
        (_REPRO_067, 17654.112, 8851.0464, 329),
        (_REPRO_033, 16844.0832, None, 313),
    ],
    ids=["yosys-0.67", "yosys-0.33"],
)
def test_issue_reproduction_leaf_row_is_the_whole_design(
    capture, area, sequential, count
):
    """The issue's reproduction: `top` wraps `leaf`, which holds every cell.
    `leaf` has `instances: 1` and its figures are the design's, whichever
    way the Yosys build reports the wrapper's own block."""
    assert _rows(capture) == [
        _row("leaf", 1, area, sequential, count),
        _row("top", 1, area, sequential, count),
    ]


@pytest.mark.parametrize("capture", [_HIER_033, _COMB_033, _REPRO_033])
def test_sequential_area_is_null_when_yosys_does_not_report_it(capture):
    """Yosys 0.33 writes no `sequential_area` anywhere, so no row has one,
    matching the top-level `sequential_area_um2`."""
    assert all(r["sequential_area_um2"] is None for r in _rows(capture))


def test_zero_sequential_area_is_a_number_when_yosys_reports_the_field():
    """Yosys 0.67 writes `sequential_area: 0.0` for a combinational module:
    a reported zero, not a missing field."""
    assert _rows(_COMB_067) == [
        _row("c1", 2, 45.1584, 0.0, 4),
        _row("top", 1, 90.3168, 0.0, 8),
    ]


def test_module_without_liberty_area_reports_zero():
    """A block with no liberty-recognised cell has no `area` key at all
    (the latch-only module, issue #1588's shape). That is a zero, not an
    unknown, and it is `0.0` as the top-level `area_um2` is."""
    assert _rows(_LAT_067) == [
        _row("lat", 1, 0.0, 0.0, 1),
        _row("top", 1, 11.2896, 0.0, 2),
    ]


@pytest.mark.parametrize(
    ("capture", "blk_area", "sequential"),
    [(_BB_067, 519.3216, 316.1088), (_BB_033, 462.8736, None)],
    ids=["yosys-0.67", "yosys-0.33"],
)
def test_blackbox_instance_gets_no_row(capture, blk_area, sequential):
    """A declared blackbox is not a module block in the stats document on
    either build, so it has no row. Its instance is still a cell of the
    module that instantiates it, with no area: `top` owns that one cell."""
    assert "bb_hard" in capture["modules"]["\\top"]["num_cells_by_type"]
    assert _rows(capture) == [
        _row("blk", 1, blk_area, sequential, 9),
        _row("top", 1, blk_area, sequential, 10),
    ]


def test_single_module_row_equals_the_top_level_totals(tmp_path):
    """A single-module design has one row whose figures are the report's."""
    result = synthesize._read_stats(_write_stats(tmp_path, _FLAT), "gcd")

    assert result["module_rows"] == [
        _row("gcd", 1, result["area"], result["sequential_area"], result["num_cells"])
    ]
    assert result["module_rows"][0]["area_um2"] == 2951.5808
    assert result["module_rows"][0]["instance_count"] == 335


def test_instances_are_counted_through_every_level():
    """`leaf` is instantiated once directly under `top2` and three times
    under each of the three `mid` instances (one direct, two under `upper`):
    1 + 3 x 3. A module reached by two paths is not counted once."""
    rows = {r["module"]: r for r in _rows(_DEEP_033, "top2")}

    assert {name: r["instances"] for name, r in rows.items()} == {
        "top2": 1,
        "upper": 1,
        "mid": 3,
        "leaf": 10,
    }
    assert {name: r["instance_count"] for name, r in rows.items()} == {
        "top2": 13,
        "upper": 8,
        "mid": 4,
        "leaf": 1,
    }
    assert all(r["area_um2"] == 0.0 for r in rows.values())
    assert all(r["sequential_area_um2"] is None for r in rows.values())


def test_area_of_a_module_reached_by_two_paths_is_summed_on_each_path():
    """`leaf` is instantiated twice directly under `top` and three times
    under `mid`: `instances` is 5, and on the own-cells reading `top` is its
    own 1.0 plus 2 x 4.0 plus `mid`'s (2.0 plus 3 x 4.0), which is
    `design.area`. A row's figure is per instance of *that* module, so
    summing rows would count `leaf` once here and three times under `mid`."""
    capture = {
        "modules": {
            "\\top": {
                "num_cells": 4,
                "area": 1.0,
                "num_cells_by_type": {"leaf": 2, "mid": 1, "sky130_fd_sc_hd__inv_1": 1},
            },
            "\\mid": {"num_cells": 3, "area": 2.0, "num_cells_by_type": {"leaf": 3}},
            "\\leaf": {
                "num_cells": 1,
                "area": 4.0,
                "num_cells_by_type": {"sky130_fd_sc_hd__buf_1": 1},
            },
        },
        "design": {"num_cells": 6, "area": 23.0},
    }

    assert _rows(capture) == [
        _row("leaf", 5, 4.0, None, 1),
        _row("mid", 1, 14.0, None, 3),
        _row("top", 1, 23.0, None, 6),
    ]


def test_top_level_area_is_the_hierarchy_rollup_on_yosys_033(tmp_path):
    """Yosys 0.33 reports a non-wrapper top's own `area` as its own cells
    only. The report's `area_um2` is the whole design's, the same scope its
    `instance_count` already had, not that own-cell figure."""
    result = synthesize._read_stats(_write_stats(tmp_path, _HIER_033), "top")

    assert _HIER_033["modules"]["\\top"]["area"] == 248.3712
    assert result["area"] == pytest.approx(1828.9152)
    assert result["num_cells"] == 34
    assert result.get("sequential_area") is None


def test_top_level_figures_pass_through_unchanged_on_yosys_067(tmp_path):
    """Where the top block already carries the hierarchy-wide figures they
    are kept as Yosys wrote them, exactly."""
    result = synthesize._read_stats(_write_stats(tmp_path, _HIER_067), "top")

    assert result["area"] == 2097.0432
    assert result["sequential_area"] == 1185.408
    assert result["num_cells"] == 34
    top = result["module_rows"][-1]
    assert (top["area_um2"], top["instance_count"]) == (
        result["area"],
        result["num_cells"],
    )


def test_wrapper_with_area_settles_the_scope_without_a_design_rollup():
    """With no `design` block to compare against, a module that owns no
    cells of its own but reports an `area` can only be reporting its
    submodules': every row then passes its own figure through."""
    capture = {
        "\\grand": {"num_cells": 0, "area": 999.0, "num_cells_by_type": {"mid": 1}},
        "\\mid": {
            "num_cells": 5,
            "area": 999.0,
            "num_cells_by_type": {"sky130_fd_sc_hd__buf_1": 5, "leaf": 2},
        },
        "\\leaf": {
            "num_cells": 10,
            "area": 999.0,
            "num_cells_by_type": {"sky130_fd_sc_hd__inv_1": 10},
        },
    }

    assert _rows({"modules": capture}, "grand") == [
        _row("grand", 1, 999.0, None, 25),
        _row("leaf", 2, 999.0, None, 10),
        _row("mid", 1, 999.0, None, 25),
    ]


def test_area_is_null_when_the_document_cannot_establish_the_scope():
    """No `design` block, and no wrapper carrying an area to show which
    reading holds: a module with submodules could be reporting either scope,
    so its figure is `null`. A module without submodules has one scope, and
    keeps its figure."""
    capture = {
        "\\mixed_top": {
            "num_cells": 3,
            "area": 999.0,
            "num_cells_by_type": {"sky130_fd_sc_hd__inv_1": 3, "adder16": 1},
        },
        "\\adder16": {
            "num_cells": 54,
            "area": 400.0,
            "num_cells_by_type": {
                "sky130_fd_sc_hd__xor2_1": 32,
                "sky130_fd_sc_hd__a211o_1": 22,
            },
        },
    }

    assert _rows({"modules": capture}, "mixed_top") == [
        _row("adder16", 1, 400.0, None, 54),
        _row("mixed_top", 1, None, None, 57),
    ]


def test_own_area_rollup_that_contradicts_the_design_rollup_is_null(tmp_path):
    """When the summed own areas do not reproduce `design.area`, the
    own-cells reading is not what this document means either, and no figure
    is claimed for a module with submodules. The report keeps Yosys's own
    top-block figure, as it did before this field existed."""
    capture = {
        "modules": {
            "\\top": {
                "num_cells": 2,
                "area": 10.0,
                "num_cells_by_type": {"sky130_fd_sc_hd__inv_1": 1, "sub": 1},
            },
            "\\sub": {
                "num_cells": 1,
                "area": 5.0,
                "num_cells_by_type": {"sky130_fd_sc_hd__buf_1": 1},
            },
        },
        "design": {"num_cells": 2, "area": 999.0},
    }

    assert _rows(capture) == [
        _row("sub", 1, 5.0, None, 1),
        _row("top", 1, None, None, 2),
    ]
    result = synthesize._read_stats(_write_stats(tmp_path, capture), "top")
    assert result["area"] == 10.0


def test_module_outside_the_hierarchy_gets_no_row():
    """A module definition nothing under the top instantiates is not part of
    the design; real Yosys removes it before `stat`, and a document that
    still lists it gets no row for it."""
    capture = {"modules": {**_FLAT["modules"], "\\unused": _FLAT["modules"]["\\gcd"]}}

    assert [r["module"] for r in _rows(capture, "gcd")] == ["gcd"]


def test_missing_top_module_gives_no_rows(tmp_path):
    """The `design` fallback of `_read_stats` (top absent from `modules`)
    has no hierarchy to walk, so the rows are empty and the report is
    otherwise what it was."""
    stats_path = _write_stats(
        tmp_path,
        {"modules": _FLAT["modules"], "design": {"num_cells": 335, "area": 2951.5808}},
    )

    assert _rows({"modules": _FLAT["modules"]}, "renamed_top") == []
    result = synthesize._read_stats(stats_path, "renamed_top")
    assert result["module_rows"] == []
    assert result["area"] == 2951.5808


@pytest.mark.parametrize("capture", [None, [], "modules", {"modules": []}, {}])
def test_document_without_a_modules_object_gives_no_rows(capture):
    assert synthesize_modules.module_rows(capture, "top") == []


def test_cyclic_modules_graph_terminates():
    """Two modules instantiating each other is malformed; the instance walk
    and the area sum both stop at a module already on the path, treating it
    as a leaf, as the cell rollup does. Here that reads as the own-cells
    scope (`a`'s 10.0 is not `design`'s 15.0) and the sum reproduces it."""
    capture = {
        "modules": {
            "\\a": {
                "num_cells": 2,
                "area": 10.0,
                "num_cells_by_type": {"sky130_fd_sc_hd__inv_1": 1, "b": 1},
            },
            "\\b": {
                "num_cells": 2,
                "area": 5.0,
                "num_cells_by_type": {"sky130_fd_sc_hd__buf_1": 1, "a": 1},
            },
        },
        "design": {"num_cells": 2, "area": 15.0},
    }

    assert _rows(capture, "a") == [
        _row("a", 1, 15.0, None, 3),
        _row("b", 1, 5.0, None, 3),
    ]


def test_malformed_blocks_never_raise():
    """A block that is not an object, a block with no by-type breakdown, a
    by-type count that is not an integer, a figure that is not a number:
    each is read as absent, and a breakdown-less block passes its own
    `num_cells` through, as the report's `instance_count` does. The instance
    of the module without a block is still a cell of its parent. With every
    block figure absent, the sum cannot reproduce `design.area`, so the top
    -- the one module with submodules -- claims no figure rather than a
    wrong one."""
    capture = {
        "modules": {
            "\\top": {
                "num_cells": 3,
                "area": "large",
                "num_cells_by_type": {
                    "sky130_fd_sc_hd__inv_1": "one",
                    "sub": 1,
                    "plain": 1,
                },
            },
            "\\sub": "not a block",
            "\\plain": {"num_cells": 3},
        },
        "design": {"num_cells": 3, "area": 4.0},
    }

    assert _rows(capture) == [
        _row("plain", 1, 0.0, None, 3),
        _row("sub", 1, 0.0, None, 0),
        _row("top", 1, None, None, 3),
    ]
    assert synthesize_modules.module_rows({"modules": {"\\top": 7}}, "top") == []


def test_both_figures_roll_up_on_a_build_that_writes_own_cells_only(tmp_path):
    """No checked build writes a `sequential_area` per module that leaves
    out submodules, but the scope is read per document, not per Yosys
    version: were one to, `sequential_area` would be summed and checked
    against `design` exactly as `area` is, in the rows and in the report."""
    capture = {
        "modules": {
            "\\top": {
                "num_cells": 2,
                "area": 10.0,
                "sequential_area": 4.0,
                "num_cells_by_type": {"sky130_fd_sc_hd__inv_1": 1, "sub": 1},
            },
            "\\sub": {
                "num_cells": 1,
                "area": 5.0,
                "sequential_area": 5.0,
                "num_cells_by_type": {"sky130_fd_sc_hd__dfrtp_1": 1},
            },
        },
        "design": {"num_cells": 2, "area": 15.0, "sequential_area": 9.0},
    }

    assert _rows(capture) == [
        _row("sub", 1, 5.0, 5.0, 1),
        _row("top", 1, 15.0, 9.0, 2),
    ]
    result = synthesize._read_stats(_write_stats(tmp_path, capture), "top")
    assert (result["area"], result["sequential_area"]) == (15.0, 9.0)


def test_run_synthesize_reports_module_rows(tmp_path, monkeypatch):
    """The response's additive `modules` field carries the rows, and the top
    row's figures are the report's own totals -- here on the Yosys 0.33
    shape, where the top block's own `area` is not the design's."""
    request_path = _setup_hierarchical_env(tmp_path, monkeypatch, "top")
    _stub_hierarchical_yosys(
        monkeypatch,
        modules=_HIER_033["modules"],
        design=_HIER_033["design"],
        version="0.33",
    )

    report = run_synthesize(request_path)

    assert [r["module"] for r in report["modules"]] == [
        _PARAMOD_LEAF,
        "leaf",
        "mid",
        "top",
    ]
    top = report["modules"][-1]
    assert top["instances"] == 1
    assert top["area_um2"] == pytest.approx(1828.9152)
    assert report["area_um2"] == top["area_um2"]
    assert report["instance_count"] == top["instance_count"] == 34
    assert report["sequential_area_um2"] is None
    assert top["sequential_area_um2"] is None
