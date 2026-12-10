"""`klt extract --subcircuit` reports `subcircuit.path` as a `{path, scope}`
envelope (issue #9639, `schema_version` 7).

`netlist_path` and `abstracted_cells[].lef_path` moved to the envelope with
issue #9595, but the one output path only `--subcircuit` writes was missed:
the sliced deck's `subcircuit.path` stayed a plain absolute host string, so a
`--subcircuit` report still failed `klt env-provenance lint-envelope` and was
not committable without a hand-rolled root-strip. The shape and the mechanism
are its siblings' (`tests/test_extract_netlist_path_envelope.py`, whose
helpers are reused here): an `env_provenance.repo_relative_path` entry
against the checkout containing the input layout, `{"path": null, "scope":
"external"}` outside it.

`run_extract` itself keeps returning the real path -- `tests/test_extract.py`
opens the deck from it -- and `extract_output_paths.scope_output_paths` scopes
a copy where the report is emitted; a consumer of the emitted JSON resolves
`subcircuit.path.path` against the layout's checkout.
"""

from __future__ import annotations

import copy
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_extract as te
import test_extract_batch as teb
import test_extract_netlist_path_envelope as tnpe
from klayout_tools._report_verify import (
    EXTRACT_PATH_ONLY_PATHS,
    strip_path_only_keys,
)
from klayout_tools.cli import main
from klayout_tools.extract import SCHEMA_VERSION, run_extract
from klayout_tools.extract_output_paths import scope_batch_report, scope_output_paths

# pytest finds fixtures by module attribute name.
repo = teb.repo
fake = teb.fake

_CELL = "STAGE"


def _layout(root: Path, rel: str = "layout/digital/block.gds") -> str:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    return te._write_gds_without_timestamps(te._make_subcircuit_slice_layout(), path)


def _subcircuit_argv(gds: str, *extra: str) -> list[str]:
    return [
        "extract",
        gds,
        "--deck",
        "sky130",
        "--top-cell-pins",
        "--subcircuit",
        _CELL,
        *extra,
    ]


# --------------------------------------------------------------------------- #
# the emitted report
# --------------------------------------------------------------------------- #


def test_schema_version_is_8():
    assert SCHEMA_VERSION == 8


def test_the_issues_own_reproduction_is_a_clean_repo_relative_envelope(
    tmp_path, capsys
):
    """The issue's reproduction: the `--subcircuit` fixture inside a
    `.git`-marked directory, run through the real CLI, then
    `lint_envelope_files()` on the emitted report. The one finding it used to
    report (`subcircuit.path`) is gone."""
    root = tnpe._repo(tmp_path / "checkout")
    gds = _layout(root)

    report = tnpe._cli_json(capsys, _subcircuit_argv(gds))
    lint = tnpe._lint(tmp_path, report)

    assert lint["status"] == "clean"
    assert lint["finding_count"] == 0
    assert report["schema_version"] == 8
    assert report["subcircuit"]["path"] == {
        "path": "layout/digital/block.STAGE.spice",
        "scope": "repo",
    }
    assert (root / "layout/digital/block.STAGE.spice").is_file()
    assert str(tmp_path) not in json.dumps(report["subcircuit"])


def test_subcircuit_output_inside_the_repo_is_repo_scoped(tmp_path, capsys):
    root = tnpe._repo(tmp_path / "checkout")
    gds = _layout(root)

    report = tnpe._cli_json(
        capsys,
        _subcircuit_argv(gds, "--subcircuit-output", str(root / "build/stage.cir")),
    )

    assert report["subcircuit"]["path"] == {"path": "build/stage.cir", "scope": "repo"}
    assert tnpe._lint(tmp_path, report)["status"] == "clean"


def test_subcircuit_output_outside_the_checkout_is_external_and_still_hash_bound(
    tmp_path, capsys
):
    root = tnpe._repo(tmp_path / "checkout")
    gds = _layout(root)
    outside = tmp_path / "elsewhere"
    deck = outside / "stage.cir"

    report = tnpe._cli_json(
        capsys, _subcircuit_argv(gds, "--subcircuit-output", str(deck))
    )

    assert report["subcircuit"]["path"] == {"path": None, "scope": "external"}
    assert str(outside) not in json.dumps(report)
    # With no path to follow, the hash is the report's handle on the bytes.
    assert report["subcircuit"]["sha256"] == tnpe._sha256(deck)
    assert tnpe._lint(tmp_path, report)["status"] == "clean"


@pytest.mark.skipif(shutil.which("git") is None, reason="needs the git binary")
def test_deck_in_a_git_ignored_directory_is_external(tmp_path, capsys):
    """The per-path rule `netlist_path` follows (#9454, #9460): only a real
    repository can answer `git check-ignore`, so this one is `git init`ed."""
    root = tmp_path / "checkout"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    (root / ".gitignore").write_text("scratch/\n")
    gds = _layout(root)

    ignored = tnpe._cli_json(
        capsys,
        _subcircuit_argv(gds, "--subcircuit-output", str(root / "scratch/stage.cir")),
    )
    kept = tnpe._cli_json(
        capsys,
        _subcircuit_argv(gds, "--subcircuit-output", str(root / "out/stage.cir")),
    )

    assert ignored["subcircuit"]["path"] == {"path": None, "scope": "external"}
    assert kept["subcircuit"]["path"] == {"path": "out/stage.cir", "scope": "repo"}


def test_text_format_renders_the_envelope_not_the_absolute_path(tmp_path, capsys):
    root = tnpe._repo(tmp_path / "checkout")
    gds = _layout(root)
    assert main(_subcircuit_argv(gds, "--format", "text")) == 0
    inside = capsys.readouterr().out
    assert "\n  path: layout/digital/block.STAGE.spice\n" in inside
    assert str(tmp_path) not in inside

    outside = tmp_path / "elsewhere" / "stage.cir"
    argv = _subcircuit_argv(
        gds, "--subcircuit-output", str(outside), "--format", "text"
    )
    assert main(argv) == 0
    external = capsys.readouterr().out
    assert "\n  path: <outside repo>\n" in external
    assert str(outside) not in external


# --------------------------------------------------------------------------- #
# in-process callers keep the real path
# --------------------------------------------------------------------------- #


def test_run_extract_keeps_the_real_path_and_scoping_copies_the_block(tmp_path):
    """The tests that open the deck chain on `run_extract`'s value, so it stays
    a path; the emitted copy is a copy, and the block's other fields -- its
    `sha256` above all -- are shared unchanged."""
    root = tnpe._repo(tmp_path / "checkout")
    gds = _layout(root)

    report = run_extract(gds, "sky130", top_cell_pins_only=True, subcircuit_cell=_CELL)

    block = report["subcircuit"]
    assert block["path"] == str(root / "layout/digital/block.STAGE.spice")
    assert Path(block["path"]).is_file()
    assert block["sha256"] == tnpe._sha256(Path(block["path"]))
    before = copy.deepcopy(report)

    scoped = scope_output_paths(report, gds)

    assert report == before
    assert scoped["subcircuit"] is not block
    assert scoped["subcircuit"]["path"] == {
        "path": "layout/digital/block.STAGE.spice",
        "scope": "repo",
    }
    assert scoped["subcircuit"]["sha256"] == block["sha256"]
    assert scope_output_paths(scoped, gds) == scoped


def test_a_report_without_a_subcircuit_path_does_not_grow_one(tmp_path):
    gds = tnpe._layout(tnpe._repo(tmp_path / "checkout"))

    assert "subcircuit" not in scope_output_paths({"status": "extracted"}, gds)
    assert scope_output_paths({"subcircuit": None}, gds) == {"subcircuit": None}
    assert scope_output_paths({"subcircuit": {"cell": "A"}}, gds) == {
        "subcircuit": {"cell": "A"}
    }


# --------------------------------------------------------------------------- #
# the path-only registry strips the scoped path whole; --check still verifies
# --------------------------------------------------------------------------- #


def test_registry_strips_the_scoped_path_whole_and_keeps_the_digest(tmp_path):
    root = tnpe._repo(tmp_path / "checkout")
    gds = _layout(root)

    scoped = scope_output_paths(
        run_extract(gds, "sky130", top_cell_pins_only=True, subcircuit_cell=_CELL),
        gds,
    )

    stripped = strip_path_only_keys(scoped, "extract")["subcircuit"]
    assert "path" not in stripped
    assert stripped["sha256"] == scoped["subcircuit"]["sha256"]
    assert ("subcircuit", "path") in EXTRACT_PATH_ONLY_PATHS


def test_cheap_check_of_a_committed_subcircuit_report_still_verifies(tmp_path, capsys):
    root = tnpe._repo(tmp_path / "checkout")
    gds = _layout(root)
    committed = root / "report.json"
    committed.write_text(json.dumps(tnpe._cli_json(capsys, _subcircuit_argv(gds))))

    result = tnpe._cli_json(capsys, ["extract", "--check", str(committed)])

    assert result["status"] == "match"


# --------------------------------------------------------------------------- #
# --backend batch
# --------------------------------------------------------------------------- #
#
# `klt extract --backend batch` refuses `subcircuit` before upload (issue
# #9676): the runner does not return the sliced deck, so no CLI run submits a
# `--subcircuit` request or collects a `subcircuit` block. The refusal is pinned
# by `test_extract_batch.py::test_local_only_fields_are_refused_before_any_runner_call`.
# `scope_batch_report` still upgrades a `subcircuit` block that an
# already-collected runner report carries (a runner that sliced a deck for some
# other caller), so the three report shapes it can meet are exercised on it
# directly -- not through the CLI, which would stop at the refusal.


@pytest.mark.parametrize(
    ("runner_version", "plain_path", "emitted_version"),
    [
        (6, True, 7),
        (7, False, 7),
        (8, False, 8),
    ],
    ids=["schema-6-plain-string", "schema-7-envelope", "schema-8-newer-runner"],
)
def test_scope_batch_report_scopes_a_collected_runner_deck_path(
    repo, runner_version, plain_path, emitted_version
):
    root = repo.resolve()
    deck = {"path": "netlist.STAGE.spice", "scope": "repo"}
    collected = {
        "schema_version": runner_version,
        "file": {"path": "layout/top.gds", "scope": "repo"},
        "netlist_path": {"path": "netlist.spice", "scope": "repo"},
        "subcircuit": {
            "cell": _CELL,
            # A schema-6 runner's plain string, already rewritten to this
            # host's checkout (`rewrite_runner_paths`) by the time it is scoped.
            "path": str(root / deck["path"]) if plain_path else dict(deck),
            "sha256": "0" * 64,
        },
    }
    before = copy.deepcopy(collected)

    report = scope_batch_report(collected, str(root / "layout" / "top.gds"))

    assert report["schema_version"] == emitted_version
    assert report["subcircuit"] == {**before["subcircuit"], "path": deck}
    assert str(root) not in json.dumps(report)
    assert collected == before  # a copy, never an in-place rewrite


def test_batch_scopes_legacy_input_paths_before_upgrading_the_report(
    repo, fake, capsys
):
    runner = json.loads(fake.outputs["report.json"])
    runner["schema_version"] = 2
    runner["pdk"] = {"variant": "sky130A", "root": "/opt/pdk/sky130A"}
    fake.outputs["report.json"] = json.dumps(runner)

    assert main(teb._argv(repo, repo / "out.spice")) == 0
    report = json.loads(capsys.readouterr().out)

    assert report["schema_version"] == 7
    assert report["file"] == {"path": "layout/top.gds", "scope": "repo"}
    assert report["pdk"] == {
        "variant": "sky130A",
        "root": {"path": None, "scope": "external"},
    }


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        (
            {"schema_version": 1, "parasitics": {"nets": [{"internal_node": "n"}]}},
            "schema-1 parasitics",
        ),
        ({"schema_version": None}, "missing or invalid extract schema_version"),
    ],
)
def test_batch_refuses_unversionable_reports_before_writing_the_netlist(
    repo, fake, capsys, fields, message
):
    runner = json.loads(fake.outputs["report.json"])
    fake.outputs["report.json"] = json.dumps({**runner, **fields})
    out = repo / "out.spice"

    assert main(teb._argv(repo, out)) == 1
    assert message in teb._error(capsys)["message"]
    assert not out.exists()
