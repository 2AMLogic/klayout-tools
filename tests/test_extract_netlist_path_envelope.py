"""`klt extract` reports `netlist_path` and `abstracted_cells[].lef_path` as
`{path, scope}` envelopes (issue #9595, `schema_version` 6).

Until then a default `--spef` report still failed `klt env-provenance
lint-envelope` on `netlist_path`, so it was not committable without a
hand-rolled root-strip. The shape is `spef_path`'s (issue #9586): an
`env_provenance.repo_relative_path` entry against the checkout containing the
input layout, `{"path": null, "scope": "external"}` outside it, and a bare
`null` when there is nothing to point at (`--no-netlist`; the `lef_path` of an
abstracted cell no LEF supplied pins to).

`run_extract` itself keeps returning the real paths -- `klt pex` opens the
netlist -- and `extract_output_paths.scope_output_paths` scopes them where the
report is emitted, so the in-process tests below pin that half of the contract
too. The `tmp_path` seeding in `tests/test_extract.py` is module-local, so every
test builds its own `.git`-marked repo and the repo / external split is under
test control.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_abstract_lef_pin_layer as tal
import test_extract as te
import test_extract_batch as teb
from klayout_tools._report_verify import strip_path_only_keys
from klayout_tools.cli import main
from klayout_tools.env_provenance import lint_envelope_files
from klayout_tools.extract import SCHEMA_VERSION, run_extract
from klayout_tools.extract_output_paths import scope_output_paths

# pytest finds fixtures by module attribute name.
repo = teb.repo
fake = teb.fake


def _repo(root: Path) -> Path:
    (root / ".git").mkdir(parents=True)
    return root


def _layout(root: Path, rel: str = "layout/digital/block.gds") -> str:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    return te._write_gds_without_timestamps(te._make_inverter_layout(), path)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _cli_json(capsys, argv: list[str]) -> dict:
    assert main([*argv, "--format", "json"]) == 0
    return json.loads(capsys.readouterr().out)


def _lint(tmp_path: Path, report: dict) -> dict:
    committed = tmp_path / "committed-report.json"
    committed.write_text(json.dumps(report))
    return lint_envelope_files([str(committed)])


# --------------------------------------------------------------------------- #
# netlist_path in the emitted report
# --------------------------------------------------------------------------- #


def test_schema_version_is_6():
    assert SCHEMA_VERSION == 6


def test_default_output_beside_the_layout_is_a_repo_relative_envelope(tmp_path, capsys):
    root = _repo(tmp_path / "checkout")
    gds = _layout(root)

    report = _cli_json(capsys, ["extract", gds, "--deck", "sky130"])

    assert report["schema_version"] == 6
    assert report["netlist_path"] == {
        "path": "layout/digital/block.spice",
        "scope": "repo",
    }
    assert (root / "layout/digital/block.spice").is_file()
    assert str(tmp_path) not in json.dumps(report["netlist_path"])


def test_the_issues_own_spef_reproduction_is_lint_clean(tmp_path, capsys, monkeypatch):
    """A default `--spef` request, run in-repo from its own directory: the one
    finding `lint-envelope` used to report (`netlist_path`) is gone."""
    root = _repo(tmp_path / "worktree")
    _layout(root)
    directory = root / "layout" / "digital"
    request = directory / "spef_request.json"
    request.write_text(
        json.dumps(
            {
                "schema": "klt.extract.request/1",
                "file": "block.gds",
                "deck": "sky130",
                "parasitics": True,
                "spef": "block.spef",
            }
        )
    )
    monkeypatch.chdir(directory)

    report = _cli_json(capsys, ["extract", request.name])
    lint = _lint(tmp_path, report)

    assert lint["status"] == "clean"
    assert lint["finding_count"] == 0
    assert report["netlist_path"] == {
        "path": "layout/digital/block.spice",
        "scope": "repo",
    }
    assert report["spef_path"] == {"path": "layout/digital/block.spef", "scope": "repo"}


def test_explicit_output_inside_the_repo_is_repo_scoped(tmp_path, capsys):
    root = _repo(tmp_path / "checkout")
    gds = _layout(root)

    report = _cli_json(
        capsys,
        ["extract", gds, "--deck", "sky130", "-o", str(root / "build" / "x.spice")],
    )

    assert report["netlist_path"] == {"path": "build/x.spice", "scope": "repo"}


def test_no_netlist_reports_a_bare_null_not_an_absent_envelope(tmp_path, capsys):
    root = _repo(tmp_path / "checkout")
    gds = _layout(root)

    report = _cli_json(capsys, ["extract", gds, "--deck", "sky130", "--no-netlist"])

    assert report["netlist_path"] is None
    assert report["netlist_sha256"] is None
    assert not list(root.rglob("*.spice"))
    assert _lint(tmp_path, report)["status"] == "clean"


def test_output_outside_the_repo_is_external_and_still_hash_bound(tmp_path, capsys):
    root = _repo(tmp_path / "checkout")
    gds = _layout(root)
    outside = tmp_path / "elsewhere"
    netlist = outside / "x.spice"

    report = _cli_json(capsys, ["extract", gds, "--deck", "sky130", "-o", str(netlist)])

    assert report["netlist_path"] == {"path": None, "scope": "external"}
    assert str(outside) not in json.dumps(report)
    # With no path to follow, the hashes are the report's handle on the bytes.
    assert report["netlist_sha256"] == _sha256(netlist)
    assert report["netlist_normalized_sha256"] is not None
    assert _lint(tmp_path, report)["status"] == "clean"


@pytest.mark.skipif(shutil.which("git") is None, reason="needs the git binary")
def test_netlist_in_a_git_ignored_directory_is_external(tmp_path, capsys):
    """The per-path rule `file`/`spef_path` follow (#9454, #9460): only a real
    repository can answer `git check-ignore`, so this one is `git init`ed."""
    root = tmp_path / "checkout"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    (root / ".gitignore").write_text("scratch/\n")
    gds = _layout(root)

    ignored = _cli_json(
        capsys,
        ["extract", gds, "--deck", "sky130", "-o", str(root / "scratch" / "x.spice")],
    )
    kept = _cli_json(
        capsys,
        ["extract", gds, "--deck", "sky130", "-o", str(root / "out" / "x.spice")],
    )

    assert ignored["netlist_path"] == {"path": None, "scope": "external"}
    assert kept["netlist_path"] == {"path": "out/x.spice", "scope": "repo"}


def test_text_format_renders_the_envelope_not_the_absolute_path(tmp_path, capsys):
    root = _repo(tmp_path / "checkout")
    gds = _layout(root)
    assert main(["extract", gds, "--deck", "sky130", "--format", "text"]) == 0
    inside = capsys.readouterr().out
    assert "netlist_path: layout/digital/block.spice\n" in inside
    assert str(tmp_path) not in inside

    outside = tmp_path / "elsewhere" / "x.spice"
    argv = ["extract", gds, "--deck", "sky130", "-o", str(outside), "--format", "text"]
    assert main(argv) == 0
    external = capsys.readouterr().out
    assert "netlist_path: <outside repo>\n" in external
    assert str(outside) not in external

    argv = ["extract", gds, "--deck", "sky130", "--no-netlist", "--format", "text"]
    assert main(argv) == 0
    assert "netlist_path: None\n" in capsys.readouterr().out


# --------------------------------------------------------------------------- #
# in-process callers keep the real path
# --------------------------------------------------------------------------- #


def test_run_extract_keeps_the_real_path_for_in_process_callers(tmp_path):
    """`klt pex` (`os.path.abspath(report["netlist_path"])`) and every test that
    reads the written netlist chain on this value, so it stays a path."""
    root = _repo(tmp_path / "checkout")
    gds = _layout(root)
    netlist = root / "layout" / "digital" / "block.spice"

    report = run_extract(gds, "sky130", output=str(netlist))

    assert report["netlist_path"] == str(netlist)
    assert os.path.isfile(report["netlist_path"])
    assert report["schema_version"] == 6
    # ...and a library caller committing the dict scopes it the same way the CLI
    # does, from the layout alone.
    assert scope_output_paths(report, gds)["netlist_path"] == {
        "path": "layout/digital/block.spice",
        "scope": "repo",
    }


def test_run_extract_without_an_output_still_names_the_derived_netlist(tmp_path):
    root = _repo(tmp_path / "checkout")
    gds = _layout(root)

    report = run_extract(gds, "sky130")

    assert report["netlist_path"] == str(root / "layout/digital/block.spice")
    assert Path(report["netlist_path"]).is_file()


def test_scope_output_paths_does_not_mutate_its_input(tmp_path):
    root = _repo(tmp_path / "checkout")
    gds = _layout(root)
    report = run_extract(gds, "sky130")
    before = copy.deepcopy(report)

    scoped = scope_output_paths(report, gds)

    assert report == before
    assert scoped is not report
    assert scoped["netlist_path"] != report["netlist_path"]


def test_scope_output_paths_is_idempotent(tmp_path):
    root = _repo(tmp_path / "checkout")
    gds = _layout(root)
    once = scope_output_paths(run_extract(gds, "sky130"), gds)

    assert scope_output_paths(once, gds) == once


def test_scope_output_paths_accepts_a_report_with_neither_field(tmp_path):
    """The runset engine's report has no `abstracted_cells`; an error report or a
    future shape without `netlist_path` must not grow one."""
    gds = _layout(_repo(tmp_path / "checkout"))

    assert scope_output_paths({"status": "extracted"}, gds) == {"status": "extracted"}
    scoped = scope_output_paths({"netlist_path": None, "abstracted_cells": []}, gds)
    assert scoped == {"netlist_path": None, "abstracted_cells": []}


# --------------------------------------------------------------------------- #
# abstracted_cells[].lef_path
# --------------------------------------------------------------------------- #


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
    root = _repo(tmp_path / "checkout")
    gds, lef = _hard_macro(root)

    report = _cli_json(capsys, _abstract_argv(gds, lef, str(root / "hm.spice")))

    (cell,) = report["abstracted_cells"]
    assert cell["resolution_source"] == "lef_abstract"
    assert cell["lef_path"] == {"path": "lef/hardmacro.lef", "scope": "repo"}
    assert report["netlist_path"] == {"path": "hm.spice", "scope": "repo"}
    assert _lint(tmp_path, report)["status"] == "clean"


def test_lef_outside_the_repo_degrades_to_external(tmp_path, capsys):
    root = _repo(tmp_path / "checkout")
    gds, _ = _hard_macro(root)
    outside = tmp_path / "vendor"
    outside.mkdir()
    lef = tal._write_lef(outside / "hardmacro.lef")

    report = _cli_json(capsys, _abstract_argv(gds, lef, str(root / "hm.spice")))

    (cell,) = report["abstracted_cells"]
    assert cell["lef_path"] == {"path": None, "scope": "external"}
    assert str(outside) not in json.dumps(report)


def test_lef_path_is_real_in_process_and_does_not_alias_the_shared_list(tmp_path):
    root = _repo(tmp_path / "checkout")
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
    gds = _layout(_repo(tmp_path / "checkout"))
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


# --------------------------------------------------------------------------- #
# --check / --rerun
# --------------------------------------------------------------------------- #


def _commit_report(root: Path, capsys, gds: str, *extra: str) -> Path:
    out = root / "report.json"
    out.write_text(
        json.dumps(_cli_json(capsys, ["extract", gds, "--deck", "sky130", *extra]))
    )
    return out


def test_rerun_of_a_committed_schema_6_report_matches(tmp_path, capsys):
    root = _repo(tmp_path / "checkout")
    gds = _layout(root)
    committed = _commit_report(root, capsys, gds)
    netlist = root / "layout" / "digital" / "block.spice"
    before = netlist.read_bytes()

    result = _cli_json(capsys, ["extract", "--check", str(committed), "--rerun"])

    assert result["status"] == "match"
    # The replay's own netlist goes to a scratch directory: the committed one is
    # untouched, and the embedded `fresh` reports the committed envelope.
    assert netlist.read_bytes() == before
    assert (
        result["fresh"]["netlist_path"]
        == json.loads(committed.read_text())["netlist_path"]
    )
    assert result["fresh"]["netlist_path"] == {
        "path": "layout/digital/block.spice",
        "scope": "repo",
    }


def test_rerun_of_a_committed_no_netlist_report_stays_census_only(tmp_path, capsys):
    root = _repo(tmp_path / "checkout")
    gds = _layout(root)
    committed = _commit_report(root, capsys, gds, "--no-netlist")

    result = _cli_json(capsys, ["extract", "--check", str(committed), "--rerun"])

    assert result["status"] == "match"
    assert result["fresh"]["netlist_path"] is None
    assert not list(root.rglob("*.spice"))


def test_rerun_of_a_committed_schema_5_report_reports_a_clear_result(tmp_path, capsys):
    """A report committed before the retype keeps its plain absolute string
    (#2073); replaying it neither crashes nor reports `netlist_path` itself as
    drift. The one difference is the schema bump the report predates, named
    as such: `drifted`, exit 3, `schema_version` 5 -> 6 and nothing else."""
    root = _repo(tmp_path / "checkout")
    gds = _layout(root)
    committed = _commit_report(root, capsys, gds)
    legacy = json.loads(committed.read_text())
    legacy["schema_version"] = 5
    legacy["netlist_path"] = str(root / "layout" / "digital" / "block.spice")
    committed.write_text(json.dumps(legacy))

    code = main(["extract", "--check", str(committed), "--rerun", "--format", "json"])
    result = json.loads(capsys.readouterr().out)

    assert code == 3
    assert result["status"] == "drifted"
    assert result["drift"] == [{"field": "schema_version", "committed": 5, "fresh": 6}]
    assert result["fresh"]["netlist_path"] == legacy["netlist_path"]


def test_cheap_check_of_a_committed_schema_6_report_still_verifies(tmp_path, capsys):
    root = _repo(tmp_path / "checkout")
    gds = _layout(root)
    committed = _commit_report(root, capsys, gds)

    result = _cli_json(capsys, ["extract", "--check", str(committed)])

    assert result["status"] == "match"


# --------------------------------------------------------------------------- #
# the path-only registry still covers both fields, in either shape
# --------------------------------------------------------------------------- #


def test_registry_strips_the_scoped_netlist_path_whole(tmp_path):
    a = _repo(tmp_path / "a")
    b = _repo(tmp_path / "nested" / "b")
    reports = []
    for root, rel in ((a, "layout/block.gds"), (b, "inputs/block.gds")):
        gds = _layout(root, rel)
        reports.append(scope_output_paths(run_extract(gds, "sky130"), gds))
    report_a, report_b = reports

    assert report_a["netlist_path"] != report_b["netlist_path"]
    for report, root in ((report_a, a), (report_b, b)):
        assert str(root) not in json.dumps(report["netlist_path"])
        assert "netlist_path" not in strip_path_only_keys(report, "extract")
    # Digest fields are results, not paths: they are not stripped.
    assert report_a["netlist_sha256"] == report_b["netlist_sha256"]
    assert "netlist_sha256" in strip_path_only_keys(report_a, "extract")


# --------------------------------------------------------------------------- #
# --backend batch
# --------------------------------------------------------------------------- #


def test_batch_netlist_inside_the_layouts_checkout_is_repo_relative(
    repo, fake, tmp_path, capsys
):
    out = repo / "layout" / "o.spice"

    assert main(teb._argv(repo, out)) == 0

    report = json.loads(capsys.readouterr().out)
    assert out.read_text(encoding="utf-8") == teb.NETLIST
    assert report["netlist_path"] == {"path": "layout/o.spice", "scope": "repo"}
    assert str(repo) not in json.dumps(report["netlist_path"])


def test_batch_no_netlist_stays_a_bare_null(repo, fake, tmp_path, capsys):
    argv = teb._argv(repo, tmp_path / "unused.spice", "--no-netlist")
    fake.outputs = teb._runner_outputs()
    report_json = json.loads(fake.outputs["report.json"])
    report_json["netlist_path"] = None
    report_json["netlist_sha256"] = None
    fake.outputs["report.json"] = json.dumps(report_json)
    fake.outputs.pop("netlist.spice")

    assert main(argv) == 0

    assert json.loads(capsys.readouterr().out)["netlist_path"] is None


def test_batch_lef_path_is_scoped_against_the_layouts_checkout(
    repo, fake, tmp_path, capsys
):
    report_json = json.loads(fake.outputs["report.json"])
    report_json["abstracted_cells"] = [
        {
            "cell": "mylib__hardmacro",
            "resolution_source": "lef_abstract",
            "lef_path": f"{teb.RUNNER_TREE}/layout/macro.lef",
        },
        {"cell": "x", "resolution_source": "in_cell_labels", "lef_path": None},
    ]
    fake.outputs["report.json"] = json.dumps(report_json)

    assert main(teb._argv(repo, repo / "layout" / "o.spice")) == 0

    cells = json.loads(capsys.readouterr().out)["abstracted_cells"]
    # The runner's scratch root is rewritten to the caller's, then scoped.
    assert cells[0]["lef_path"] == {"path": "layout/macro.lef", "scope": "repo"}
    assert cells[1]["lef_path"] is None


# --------------------------------------------------------------------------- #
# klt pex keeps working on the real path
# --------------------------------------------------------------------------- #


def test_pex_extract_only_still_opens_the_extracted_netlist(tmp_path, capsys):
    """`klt pex` reads `run_extract`'s `netlist_path` as a file twice (the
    extracted leg and the `--device-only-leg` one); a retype of the in-process
    value would raise there, not in `klt extract`'s own report."""
    root = _repo(tmp_path / "checkout")
    gds = _layout(root, "layout/pex.gds")
    spice = root / "layout" / "pex.spice"
    argv = [
        "pex",
        gds,
        "--deck",
        "sky130",
        "--extract-only",
        "-o",
        str(spice),
        "--outdir",
        str(root / "art"),
        "--format",
        "json",
    ]

    code = main(argv)  # extract-only: nothing is checked, so exit 4

    out = capsys.readouterr().out
    assert code == 4, out
    report = json.loads(out)
    assert spice.is_file()
    assert report["netlist"] == {"path": "layout/pex.spice", "scope": "repo"}
    assert report["extraction"]["netlist_sha256"] == _sha256(spice)
