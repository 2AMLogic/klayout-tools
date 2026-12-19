"""Layout-anchored `{path, scope}` emitters beyond the one-input-per-verb
sweep of `test_layout_verbs_relocated_checkout.py` (#9457): `klt lvs`'s curated
engine, whose report carries two inputs under one root (#5631), and the
per-top netlists of a multi-top `klt pex` run -- an output the first review of
the fix missed.

Real repositories throughout, as in the sibling module.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from klayout_tools.lvs import run_lvs
from klayout_tools.pex import run_pex
from test_layout_verbs_relocated_checkout import (
    _EXTERNAL,
    _SPICE,
    _lvs_curated_report,
)
from test_pex import _measurement, _write_gds
from test_pex_multi_top import _make_two_top_resistor_layout, _two_top_request
from test_sim_relocated_checkout import _relocated, _repo

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="requires git")


def test_lvs_curated_reports_both_inputs_external_from_a_relocated_checkout(tmp_path):
    """The curated engine's report carries two `{path, scope}` inputs under
    one root (#5631): from a copy under an unrelated repository neither
    names anything in the checkout the report is committed into."""
    _repo_, baseline = _relocated(tmp_path)

    report = _lvs_curated_report(baseline)

    assert report["layout"] == _EXTERNAL
    assert report["reference"] == _EXTERNAL
    assert report["status"] == "match"


def test_lvs_curated_asks_git_per_input(tmp_path):
    """One root per report, one verdict per path: a reference netlist the
    repository ignores (a generated one) is `external` while the un-ignored
    layout beside it stays a `repo` path."""
    repo = _repo(tmp_path / "repo", gitignore="*.gen.spice\n")
    design = repo / "design"
    design.mkdir()
    (design / "layout.spice").write_text(_SPICE, encoding="utf-8")
    (design / "ref.gen.spice").write_text(_SPICE, encoding="utf-8")
    request = design / "request.json"
    request.write_text(
        json.dumps(
            {
                "layout": {"netlist": "layout.spice", "top": "top"},
                "reference": {"netlist": "ref.gen.spice", "top": "top"},
            }
        ),
        encoding="utf-8",
    )

    report = run_lvs(str(request))

    assert report["layout"] == {"path": "design/layout.spice", "scope": "repo"}
    assert report["reference"] == _EXTERNAL


def _multi_top_report(monkeypatch, directory: Path) -> dict:
    """A two-`--top` `klt pex` run with its simulator faked: the per-top
    staged extractions land in the default `<layout dir>/.klt/pex/tops/`."""
    import klayout_tools.pex as pex_module

    sim_report = {
        "corners": [
            {"corner_id": "tt/1.800V/27C", "measurements": [_measurement(1.4)]},
        ],
        "corner_count": 1,
        "measurements": [{"name": "vout"}],
    }
    monkeypatch.setattr(pex_module, "run_sim", lambda *_a, **_k: sim_report)
    layout = _write_gds(_make_two_top_resistor_layout(), directory / "two_tops.gds")
    return run_pex(
        layout,
        [str(_two_top_request(directory))],
        "sky130",
        top=["RESA", "RESB"],
        output=str(directory / ".klt" / "pex" / "combined.spice"),
    )


def test_pex_multi_top_outputs_follow_the_layout_s_directory(tmp_path, monkeypatch):
    """`tops[].netlist` is an output by construction -- the per-top staged
    extraction under `<artifacts dir>/tops/` -- and is documented as the
    same shape as the top-level `netlist`: both keep their handle in an
    ordinary checkout whose `.gitignore` excludes the `.klt/pex/` default."""
    repo = _repo(tmp_path / "repo", gitignore=".klt/\n")
    design = repo / "design"
    design.mkdir()

    report = _multi_top_report(monkeypatch, design)

    assert report["netlist"] == {
        "path": "design/.klt/pex/combined.spice",
        "scope": "repo",
    }
    assert [entry["netlist"] for entry in report["tops"]] == [
        {"path": "design/.klt/pex/tops/00-RESA.spice", "scope": "repo"},
        {"path": "design/.klt/pex/tops/01-RESB.spice", "scope": "repo"},
    ]
    assert report["layout"] == {"path": "design/two_tops.gds", "scope": "repo"}


def test_pex_multi_top_report_is_external_from_a_relocated_checkout(
    tmp_path, monkeypatch
):
    """The per-top entries follow the top-level `netlist` here too: the
    layout's directory is excluded, so none of them names anything in the
    real checkout."""
    _repo_, baseline = _relocated(tmp_path)

    report = _multi_top_report(monkeypatch, baseline)

    assert report["netlist"] == _EXTERNAL
    assert [entry["netlist"] for entry in report["tops"]] == [_EXTERNAL, _EXTERNAL]
