"""Tests for the floorplan DEF as a declared batch input (issue #8311,
`src/klayout_tools/place_and_route_batch.py`).

`floorplan.def_path` (`method: def`) must go through the same request-tree
containment check as the netlist and macro LEF/GDS: a DEF outside the tree,
or a symlink escaping it, is refused with `batch_input_outside_tree` before
any upload.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from klayout_tools import place_and_route_batch as par_batch
from klayout_tools.place_and_route import PlaceAndRouteError


def _def_request(tmp_path, def_path):
    tree = tmp_path / "tree"
    tree.mkdir(exist_ok=True)
    (tree / "top.v").write_text("module top; endmodule\n")
    return (
        {"netlist": "top.v", "floorplan": {"method": "def", "def_path": def_path}},
        str(tree),
    )


def test_package_tree_refuses_outside_floorplan_def_issue_8311(tmp_path):
    outside = tmp_path / "outside.def"
    outside.write_text("VERSION 5.8 ;\n")
    for value in (str(outside), "../outside.def"):
        request, tree = _def_request(tmp_path, value)
        with pytest.raises(PlaceAndRouteError) as exc:
            par_batch.package_tree(request, tree)
        assert exc.value.code == "batch_input_outside_tree"
        assert "outside.def" in str(exc.value)


def test_package_tree_refuses_symlinked_floorplan_def_issue_8311(tmp_path):
    outside = tmp_path / "outside.def"
    outside.write_text("VERSION 5.8 ;\n")
    request, tree = _def_request(tmp_path, "link.def")
    (Path(tree) / "link.def").symlink_to(outside)
    with pytest.raises(PlaceAndRouteError) as exc:
        par_batch.package_tree(request, tree)
    assert exc.value.code == "batch_input_outside_tree"


def test_package_tree_accepts_inside_floorplan_def_issue_8311(tmp_path):
    request, tree = _def_request(tmp_path, "fp.def")
    (Path(tree) / "fp.def").write_text("VERSION 5.8 ;\n")
    names = {name for _, name in par_batch.package_tree(request, tree)}
    assert "fp.def" in names
