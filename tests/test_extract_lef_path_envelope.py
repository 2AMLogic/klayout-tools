"""`klt extract` reports `abstracted_cells[].lef_path` as a `{path, scope}`
envelope (issue #9595, `schema_version` 6).

The `netlist_path` half of the same change is pinned in
`tests/test_extract_netlist_path_envelope.py` (its helpers are reused here).
Each abstracted cell's `lef_path` follows the same rule: an
`env_provenance.repo_relative_path` entry against the checkout containing the
input layout, `{"path": null, "scope": "external"}` outside it, and a bare
`null` when no LEF supplied the cell's pins (`in_cell_labels` cells without a
LEF pin merge).

`run_extract` itself keeps returning the real LEF path -- `klt lvs` echoes its
own copy of the same list -- and `extract_output_paths.scope_output_paths`
scopes a copy where the report is emitted, so the in-process tests below pin
that half of the contract too.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_abstract_lef_pin_layer as tal
import test_extract_netlist_path_envelope as tnpe
from klayout_tools.extract import run_extract
from klayout_tools.extract_output_paths import scope_output_paths


def _abstract_argv(gds: str, lef: str, spice: str) -> list[str]:
    return [
        "extract",
        gds,
        "--deck",
        "sky130",
        "-o",
        spice,
        "--abstract-cells",
        "mylib__*",
        "--abstract-cell-lef",
        lef,
    ]


def _hard_macro(root: Path) -> tuple[str, str]:
    gds = root / "layout" / "hardmacro.gds"
    gds.parent.mkdir(parents=True, exist_ok=True)
    tal._hard_macro_layout().write(str(gds))
    lef = root / "lef" / "hardmacro.lef"
    lef.parent.mkdir(parents=True, exist_ok=True)
    return str(gds), tal._write_lef(lef)


def test_lef_path_with_abstract_cells_is_an_envelope(tmp_path, capsys):
    root = tnpe._repo(tmp_path / "checkout")
    gds, lef = _hard_macro(root)

    report = tnpe._cli_json(capsys, _abstract_argv(gds, lef, str(root / "hm.spice")))

    (cell,) = report["abstracted_cells"]
    assert cell["resolution_source"] == "lef_abstract"
    assert cell["lef_path"] == {"path": "lef/hardmacro.lef", "scope": "repo"}
    assert report["netlist_path"] == {"path": "hm.spice", "scope": "repo"}
    assert tnpe._lint(tmp_path, report)["status"] == "clean"


def test_lef_outside_the_repo_degrades_to_external(tmp_path, capsys):
    root = tnpe._repo(tmp_path / "checkout")
    gds, _ = _hard_macro(root)
    outside = tmp_path / "vendor"
    outside.mkdir()
    lef = tal._write_lef(outside / "hardmacro.lef")

    report = tnpe._cli_json(capsys, _abstract_argv(gds, lef, str(root / "hm.spice")))

    (cell,) = report["abstracted_cells"]
    assert cell["lef_path"] == {"path": None, "scope": "external"}
    assert str(outside) not in json.dumps(report)


def test_lef_path_is_real_in_process_and_does_not_alias_the_shared_list(tmp_path):
    root = tnpe._repo(tmp_path / "checkout")
    gds, lef = _hard_macro(root)
    report = run_extract(
        gds,
        "sky130",
        output=str(root / "hm.spice"),
        abstract_cell_patterns=("mylib__*",),
        abstract_cell_lef_paths=(lef,),
    )
    (cell,) = report["abstracted_cells"]
    assert cell["lef_path"] == lef

    scoped = scope_output_paths(report, gds)

    # The in-process entry (`klt lvs` echoes its own copy of this list) is not
    # rewritten through the emitted one.
    assert cell["lef_path"] == lef
    assert scoped["abstracted_cells"][0] is not cell
    assert scoped["abstracted_cells"][0]["lef_path"] == {
        "path": "lef/hardmacro.lef",
        "scope": "repo",
    }


def test_in_cell_labels_cell_keeps_a_null_lef_path(tmp_path):
    gds = tnpe._layout(tnpe._repo(tmp_path / "checkout"))
    report = {
        "netlist_path": None,
        "abstracted_cells": [
            {"cell": "A", "resolution_source": "in_cell_labels", "lef_path": None},
            {"cell": "B", "resolution_source": "lef_abstract", "lef_path": "/x/b.lef"},
        ],
    }

    cells = scope_output_paths(report, gds)["abstracted_cells"]

    assert cells[0]["lef_path"] is None  # not {"path": null, "scope": "absent"}
    assert cells[1]["lef_path"] == {"path": None, "scope": "external"}
    assert cells[1]["cell"] == "B"
