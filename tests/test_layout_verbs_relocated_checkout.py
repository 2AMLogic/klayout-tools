"""A `.git`-less copy of a checkout under an unrelated repository, for the
layout-anchored `{path, scope}` emitters (#9457).

`klt drc`/`extract`/`lvs`/`erc`/`pex`/`array-check` anchor their input
layout's `{path, scope}` field on the nearest `.git` above the layout
(`env_provenance.repo_root_for`). For a sandbox copy at
`<repo>/loom-nt/<id>/<run>/baseline/` -- no `.git` of its own, beneath a
repository that excludes it -- that is the unrelated repository, so the
field carried the sandbox prefix under `scope: "repo"` and named nothing in
the checkout the report is committed into: the defect #9454 fixed for
`klt sim`. The emitters now anchor on `env_provenance_repo.checkout_root_for`,
which asks git per path (#9460) and reports such a layout `external`,
identity staying in `provenance.input.content_hash`.

Real repositories throughout: the bare `.git`-marked fixture directories
the other suites use exercise no index.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers import lvs_runset_fixtures as fx
from helpers.extract_inverter_fixtures import _make_gf180mcu_inverter_layout
from klayout_tools import env_provenance, env_provenance_repo, extract_runset
from klayout_tools.array_check import run_array_check
from klayout_tools.drc import run_drc, run_drc_klayout_engine
from klayout_tools.erc import run_erc
from klayout_tools.extract import run_extract
from klayout_tools.lvs import run_lvs
from klayout_tools.pex import run_pex
from klayout_tools.pex_dry_run import run_pex_dry_run
from test_erc import _basic_fixture, _basic_spec
from test_pex import (
    _make_sky130_poly_resistor_layout,
    _write_gds,
    _write_harness,
    _write_request,
    _write_schematic_dut,
    _write_testbench,
)
from test_sim_relocated_checkout import _git, _relocated, _repo

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="requires git")

_DBU = 0.001
_PITCH = 10.0
_EXTERNAL = {"path": None, "scope": "external"}
_SPICE = ".SUBCKT top A Y VSS\nR1 A Y 1k\n.ENDS\n"

#: The `klayout -b -r <deck> -rd report=<path>` launch of `klt drc --engine
#: klayout`, stubbed to write this database (`tests/test_drc.py`'s own).
_KLAYOUT_STUB_RDB = """<?xml version="1.0" encoding="utf-8"?>
<report-database>
 <description>stub</description>
 <categories>
  <category><name>W.1</name><description>min width</description></category>
 </categories>
 <cells><cell><name>TOP</name></cell></cells>
 <items/>
</report-database>
"""


def _array_layout(path: Path) -> Path:
    """TOP holding four placements of BIT -- the shape `klt array-check`
    needs (`tests/test_array_check.py`'s `_write`, abutment-clean)."""
    layout = kdb.Layout()
    layout.dbu = _DBU
    bit = layout.create_cell("BIT")
    top = layout.create_cell("TOP")
    layer = layout.layer(68, 20)
    bit.shapes(layer).insert(kdb.Box(0, 0, 10000, 2000))
    for index in range(4):
        top.insert(
            kdb.CellInstArray(
                bit.cell_index(), kdb.Trans(kdb.Trans.R0, index * 10000, 0)
            )
        )
    layout.write(str(path))
    return path


def _array_check(monkeypatch, directory: Path) -> tuple[Path, dict]:
    layout = _array_layout(directory / "a.gds")
    report = run_array_check(str(layout), cell="BIT", pitch_um=_PITCH, count=4)
    return layout, report["file"]


def _drc(monkeypatch, directory: Path) -> tuple[Path, dict]:
    layout = _array_layout(directory / "top.gds")
    return layout, run_drc(str(layout), "sky130")["file"]


def _drc_klayout(monkeypatch, directory: Path) -> tuple[Path, dict]:
    """`--engine klayout`, with only the `klayout` launch stubbed: every
    other subprocess -- git included -- runs for real."""
    import klayout_tools.drc_klayout_engine as engine_module
    from helpers.subprocess_fakes import fake_completed

    real_run = subprocess.run

    def fake_run(cmd, *args, **kwargs):
        report_args = [a for a in cmd if isinstance(a, str) and a.startswith("report=")]
        if not report_args:
            return real_run(cmd, *args, **kwargs)
        Path(report_args[0].split("=", 1)[1]).write_text(
            _KLAYOUT_STUB_RDB, encoding="utf-8"
        )
        return fake_completed()

    monkeypatch.setattr(engine_module.subprocess, "run", fake_run)
    layout = _array_layout(directory / "k.gds")
    deck = directory / "deck.lydrc"
    deck.write_text("# stub deck\n", encoding="utf-8")
    return layout, run_drc_klayout_engine(str(layout), str(deck))["file"]


def _erc(monkeypatch, directory: Path) -> tuple[Path, dict]:
    layout = directory / "basic.gds"
    _basic_fixture(layout)
    spec = directory / "basic.erc.json"
    _basic_spec(spec)
    return layout, run_erc(str(layout), str(spec))["file"]


def _extract(monkeypatch, directory: Path) -> tuple[Path, dict]:
    layout = directory / "inv.gds"
    _make_gf180mcu_inverter_layout().write(str(layout))
    report = run_extract(str(layout), "gf180mcu", output=str(directory / "inv.spice"))
    return layout, report["file"]


def _extract_runset(monkeypatch, directory: Path) -> tuple[Path, dict]:
    """`--engine klayout-runset` behind the fake binary (`tests/
    test_extract_runset.py`'s layer: a real `.lvsdb`, every other
    subprocess passed through)."""
    scratch = directory.parent / "fake-bin"
    scratch.mkdir(exist_ok=True)
    fx.install_fake_klayout(monkeypatch, scratch)
    layout = directory / "l.gds"
    fx.make_gds(str(layout), 1)
    deck = directory / "pdk.lvs"
    deck.write_text("# runset\n")
    report = run_extract(
        str(layout),
        None,
        output=str(directory / "out.spice"),
        engine=extract_runset.RUNSET_ENGINE,
        deck_file=str(deck),
    )
    return layout, report["file"]


def _lvs_runset(monkeypatch, directory: Path) -> tuple[Path, dict]:
    """The `klayout-runset` engine behind its fake binary (issue #2849)."""
    scratch = directory.parent / "fake-bin"
    scratch.mkdir(exist_ok=True)
    fx.install_fake_klayout(monkeypatch, scratch)
    return directory / "l.gds", run_lvs(fx.request(directory, 1))["layout"]


def _lvs_curated_report(directory: Path) -> dict:
    """The default `--engine klayout` report on pre-extracted netlists (no
    KLayout run): both sides sit in `directory`."""
    (directory / "layout.spice").write_text(_SPICE, encoding="utf-8")
    (directory / "ref.spice").write_text(_SPICE, encoding="utf-8")
    request = directory / "request.json"
    request.write_text(
        json.dumps(
            {
                "layout": {"netlist": "layout.spice", "top": "top"},
                "reference": {"netlist": "ref.spice", "top": "top"},
            }
        ),
        encoding="utf-8",
    )
    report = run_lvs(str(request))
    assert report["engine"] == "klayout"
    return report


def _lvs_curated(monkeypatch, directory: Path) -> tuple[Path, dict]:
    """The curated engine, `klt lvs`'s default (`lvs_report.py`): its root
    choice is `common_repo_root`'s (#5631), a different call site from the
    `klayout-runset` engine's, so that engine's fix did not reach it."""
    return directory / "layout.spice", _lvs_curated_report(directory)["layout"]


def _pex(monkeypatch, directory: Path) -> tuple[Path, dict]:
    """The full `klt pex` run in `--measure-command` mode (no simulator):
    every `{path, scope}` field the real report carries is built here."""
    layout, report = _pex_report(monkeypatch, directory)
    return layout, report["layout"]


def _pex_dry_run(monkeypatch, directory: Path) -> tuple[Path, dict]:
    """`klt pex --dry-run`: engine-free, and it makes the full run's own
    root choice for every `{path, scope}` field it echoes."""
    layout = Path(
        _write_gds(_make_sky130_poly_resistor_layout(), directory / "res.gds")
    )
    dut = _write_schematic_dut(directory / "dut.spice")
    testbench = _write_testbench(directory / "tb.spice", dut)
    request = _write_request(directory / "req.json", testbench)
    report = run_pex_dry_run(str(layout), [str(request)], "sky130")
    return layout, report["layout"]


def _pex_report(monkeypatch, directory: Path, **kwargs) -> tuple[Path, dict]:
    layout = Path(
        _write_gds(_make_sky130_poly_resistor_layout(), directory / "res.gds")
    )
    reference = _write_schematic_dut(directory / "dut.spice")
    report = run_pex(
        str(layout),
        [],
        "sky130",
        measure_command=_write_harness(directory),
        reference_netlist=str(reference),
        **kwargs,
    )
    return layout, report


_VERBS: tuple[Callable, ...] = (
    _array_check,
    _drc,
    _drc_klayout,
    _erc,
    _extract,
    _extract_runset,
    _lvs_curated,
    _lvs_runset,
    _pex,
    _pex_dry_run,
)
_IDS = [verb.__name__.lstrip("_") for verb in _VERBS]


# --------------------------------------------------------------------------- #
# the primitive
# --------------------------------------------------------------------------- #


def test_relocated_layout_root_is_the_enclosing_repo(tmp_path):
    """The measured mechanism behind #9457, pinned at the primitive:
    `repo_root_for` finds the unrelated repository above the copy, and a
    path rebased on it keeps the sandbox prefix under `scope: "repo"` --
    which is why no `{path, scope}` emitter may anchor on it."""
    repo, baseline = _relocated(tmp_path)
    layout = _array_layout(baseline / "a.gds")

    root = env_provenance.repo_root_for(layout)

    assert root == str(repo.resolve())
    assert env_provenance.repo_relative_path(layout, repo_root=root) == {
        "path": "loom-nt/h/run/baseline/a.gds",
        "scope": "repo",
    }


def test_checkout_root_for_is_none_for_none():
    assert env_provenance_repo.checkout_root_for(None) is None


def test_checkout_root_for_withdraws_a_relocated_layout(tmp_path):
    """The same anchor as `repo_root_for`, with git's verdict attached: the
    nearest repository is still the root, but it excludes the layout, and
    an output follows the excluded directory (#9460)."""
    repo, baseline = _relocated(tmp_path)
    layout = _array_layout(baseline / "a.gds")

    root = env_provenance_repo.checkout_root_for(layout)

    assert isinstance(root, env_provenance_repo.CheckoutRoot)
    assert root == str(repo.resolve())
    assert root.anchor_excluded()
    assert env_provenance.repo_relative_path(layout, repo_root=root) == _EXTERNAL
    assert env_provenance_repo.output_root(root) is env_provenance_repo.NO_REPO_ROOT


def test_checkout_root_for_keeps_an_ordinary_checkout_s_root(tmp_path):
    """A layout in an ordinary checkout keeps today's root and field: the
    anchor agrees with `repo_root_for`, and an output keeps it too."""
    repo = _repo(tmp_path / "repo")
    (repo / "design").mkdir()
    layout = _array_layout(repo / "design" / "a.gds")

    root = env_provenance_repo.checkout_root_for(layout)

    assert str(root) == env_provenance.repo_root_for(layout) == str(repo.resolve())
    assert not root.anchor_excluded()
    assert env_provenance_repo.output_root(root) == str(repo.resolve())
    assert env_provenance.repo_relative_path(layout, repo_root=root) == {
        "path": "design/a.gds",
        "scope": "repo",
    }
    assert env_provenance_repo.checkout_root_for(_array_layout(repo / "a.gds")) == str(
        repo.resolve()
    )


def test_checkout_root_for_keeps_the_root_git_cannot_answer_for(tmp_path):
    """A `.git` entry with no repository behind it -- the fixture shape
    every other suite relies on: git is never asked, nothing changes."""
    bare = tmp_path / "canary"
    (bare / ".git").mkdir(parents=True)

    assert env_provenance_repo.checkout_root_for(_array_layout(bare / "a.gds")) == str(
        bare.resolve()
    )
    assert run_array_check(str(bare / "a.gds"), cell="BIT", pitch_um=_PITCH, count=4)[
        "file"
    ] == {"path": "a.gds", "scope": "repo"}


def test_checkout_root_for_anchors_on_the_directory_not_the_file(tmp_path):
    """The anchor is the layout's *directory*, as `klt sim`'s is the
    request's (#9454): the exclusion verdict is then asked of the path
    itself, and tracked content is never "ignored"."""
    repo = _repo(tmp_path / "repo", gitignore="design/\n")
    (repo / "design").mkdir()
    layout = _array_layout(repo / "design" / "a.gds")
    _git("-C", str(repo), "add", "-f", "design/a.gds")
    _git("-C", str(repo), "commit", "-qm", "design")

    assert env_provenance_repo.checkout_root_for(layout) == str(repo.resolve())
    assert run_array_check(str(layout), cell="BIT", pitch_um=_PITCH, count=4)[
        "file"
    ] == {"path": "design/a.gds", "scope": "repo"}


def test_ignored_layout_in_an_ordinary_checkout_is_external(tmp_path):
    """The one change of heart in an ordinary checkout, the same one #9460
    made for `klt sim`'s inputs and on purpose: a layout under a directory
    the repository excludes (a generated `build/`) is not content the
    repository vouches for, so the field stops promising in-repo
    resolution."""
    repo = _repo(tmp_path / "repo", gitignore="build/\n")
    (repo / "build").mkdir()
    layout = _array_layout(repo / "build" / "a.gds")

    assert env_provenance_repo.checkout_root_for(layout).anchor_excluded()
    assert (
        run_array_check(str(layout), cell="BIT", pitch_um=_PITCH, count=4)["file"]
        == _EXTERNAL
    )


# --------------------------------------------------------------------------- #
# the verbs
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("verb", _VERBS, ids=_IDS)
def test_input_field_is_external_from_a_relocated_checkout(tmp_path, monkeypatch, verb):
    """The issue's reproduction, one run per emitter site. Before the fix
    each anchored on the enclosing repository, so the field read
    `{"path": "loom-nt/h/run/baseline/<layout>", "scope": "repo"}` -- a
    path that names nothing in the checkout the report is committed into."""
    _repo_, baseline = _relocated(tmp_path)

    _layout, field = verb(monkeypatch, baseline)

    assert field == _EXTERNAL


@pytest.mark.parametrize("verb", _VERBS, ids=_IDS)
def test_input_field_is_unchanged_in_a_plain_checkout(tmp_path, monkeypatch, verb):
    """The guard must not fire on an ordinary checkout: an untracked,
    un-ignored layout (a design just written) keeps the unprefixed
    `scope: "repo"` field byte for byte -- the previous root choice's own
    answer, spelled out."""
    repo = _repo(tmp_path / "repo")
    design = repo / "design"
    design.mkdir()

    layout, field = verb(monkeypatch, design)

    assert field == {"path": f"design/{layout.name}", "scope": "repo"}
    assert field == env_provenance.repo_relative_path(
        layout, repo_root=env_provenance.repo_root_for(layout)
    )


def test_relocated_identity_stays_in_the_content_hash(tmp_path):
    """`external` drops the location, not the identity: the layout's own
    content hash is what a committed report still pins."""
    _repo_, baseline = _relocated(tmp_path)
    layout = _array_layout(baseline / "a.gds")

    report = run_array_check(str(layout), cell="BIT", pitch_um=_PITCH, count=4)

    assert report["file"] == _EXTERNAL
    assert (
        report["provenance"]["input"]["content_hash"]
        == "sha256:" + hashlib.sha256(layout.read_bytes()).hexdigest()
    )


def test_pex_dry_run_echoes_every_input_as_external(tmp_path):
    """The dry run echoes `layout`, `reference_netlist` and each testbench's
    `request` / `schematic_netlist`: all of them sit in the copy."""
    _repo_, baseline = _relocated(tmp_path)
    dut = _write_schematic_dut(baseline / "dut.spice")
    testbench = _write_testbench(baseline / "tb.spice", dut)
    request = _write_request(baseline / "req.json", testbench)
    layout = _write_gds(_make_sky130_poly_resistor_layout(), baseline / "res.gds")

    report = run_pex_dry_run(layout, [str(request)], "sky130")

    assert report["layout"] == _EXTERNAL
    assert report["reference_netlist"] == _EXTERNAL
    assert report["testbenches"][0]["request"] == _EXTERNAL
    assert report["testbenches"][0]["schematic_netlist"] == _EXTERNAL


def test_pex_outputs_follow_the_layout_s_directory(tmp_path, monkeypatch):
    """`klt pex`'s written netlists are outputs (#9460's split): they are
    judged by the layout's directory, not by their own ignore status, so
    the default `.klt/pex/` artifacts directory -- ignored by convention --
    keeps its handle in an ordinary checkout."""
    repo = _repo(tmp_path / "repo", gitignore=".klt/\n")
    design = repo / "design"
    design.mkdir()

    layout, report = _pex_report(
        monkeypatch, design, output=str(design / ".klt" / "pex" / "res.spice")
    )

    assert report["layout"] == {"path": "design/res.gds", "scope": "repo"}
    assert report["reference_netlist"] == {"path": "design/dut.spice", "scope": "repo"}
    assert report["netlist"] == {
        "path": "design/.klt/pex/res.spice",
        "scope": "repo",
    }
    sides = report["measurement"]["sides"]
    assert sides["schematic"]["netlist"] == {
        "path": "design/dut.spice",
        "scope": "repo",
    }
    assert sides["extracted"]["netlist"] == report["netlist"]
    assert layout.is_file()


def test_pex_asks_git_per_input_and_keeps_its_outputs(tmp_path, monkeypatch):
    """A reference netlist the repository ignores (a generated one) is
    `external` while the un-ignored layout beside it stays a `repo` path:
    git's verdict per input. What the run wrote and measured follows the
    layout's directory instead, so that netlist keeps its handle as a
    measurement leg."""
    repo = _repo(tmp_path / "repo", gitignore=".klt/\n*.gen.spice\n")
    design = repo / "design"
    design.mkdir()
    layout = Path(_write_gds(_make_sky130_poly_resistor_layout(), design / "res.gds"))
    reference = design / "dut.gen.spice"
    _write_schematic_dut(reference)

    report = run_pex(
        str(layout),
        [],
        "sky130",
        measure_command=_write_harness(design),
        reference_netlist=str(reference),
    )

    assert report["layout"] == {"path": "design/res.gds", "scope": "repo"}
    assert report["reference_netlist"] == _EXTERNAL
    assert report["netlist"]["scope"] == "repo"
    assert report["measurement"]["sides"]["schematic"]["netlist"] == {
        "path": "design/dut.gen.spice",
        "scope": "repo",
    }
    assert report["measurement"]["sides"]["extracted"]["netlist"] == report["netlist"]


def test_pex_report_is_external_from_a_relocated_checkout(tmp_path, monkeypatch):
    """Nothing a relocated run names resolves in the real checkout: the
    inputs by their own verdict, the outputs because the layout's directory
    -- their anchor -- is excluded."""
    _repo_, baseline = _relocated(tmp_path)

    _layout, report = _pex_report(monkeypatch, baseline)

    assert report["layout"] == _EXTERNAL
    assert report["reference_netlist"] == _EXTERNAL
    assert report["netlist"] == _EXTERNAL
    assert report["measurement"]["sides"]["schematic"]["netlist"] == _EXTERNAL
    assert report["measurement"]["sides"]["extracted"]["netlist"] == _EXTERNAL
    assert report["status"] == "pass"
