"""``--backend batch`` refuses a Magic layout before any upload (issue #10749).

The runner reads the layout with its own ``klt``, which may predate the
refusal and report a wrongly scaled layout as ``clean``. So each packager
refuses on this host, and the fake fleet receives no call. The repositories
and fake runners are the ones each backend's own tests use.
"""

# ruff: noqa: F401, F811 (shared fixtures, named again as parameters)

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools._magic_input import magic_input_message
from klayout_tools.cli import main
from test_drc_batch import _argv as drc_argv
from test_drc_batch import fake as drc_fake
from test_drc_batch import repo as drc_repo
from test_extract_batch import _argv as extract_argv
from test_extract_batch import _git
from test_extract_batch import fake as extract_fake
from test_extract_batch import no_local_extract as no_local_extract
from test_extract_batch import repo as extract_repo
from test_lvs_batch import _batch as lvs_argv
from test_lvs_batch import _doc as lvs_doc
from test_lvs_batch import fake as lvs_fake
from test_lvs_batch import repo as lvs_repo
from test_magic_input import _magic_options, _thin, _written
from test_place_and_route_batch import fake as par_fake
from test_place_and_route_batch_macro_inputs import _prepare


def _tracked_magic(repo: Path, rel: str) -> Path:
    """The issue's 0.05 um strip, written at ``lambda`` 0.01 and committed
    to the index, so nothing but the Magic refusal stands in its way."""
    path = repo / rel
    path.write_bytes(_written(_thin(), _magic_options(), name="THIN"))
    _git(repo, "add", rel)
    return path


def _assert_refused(capsys, path: Path) -> None:
    captured = capsys.readouterr()
    assert captured.out == ""
    assert json.loads(captured.err)["error"]["message"] == magic_input_message(
        str(path)
    )


@pytest.mark.parametrize("rel", ["layout/THIN.mag", "layout/THIN.gds"])
def test_drc_batch_refuses_a_magic_layout(drc_repo, drc_fake, capsys, rel):
    path = _tracked_magic(drc_repo, rel)

    assert main(drc_argv(path, "--backend", "batch", "--format", "json")) == 1

    _assert_refused(capsys, path)
    assert drc_fake.calls == []


def test_drc_batch_refuses_a_magic_negative_control(drc_repo, drc_fake, capsys):
    control = _tracked_magic(drc_repo, "layout/THIN.mag")
    argv = drc_argv(
        drc_repo / "layout" / "reference.gds",
        *("--negative-control", str(control)),
        *("--backend", "batch", "--format", "json"),
    )

    assert main(argv) == 1

    _assert_refused(capsys, control)
    assert drc_fake.calls == []


def test_extract_batch_refuses_a_magic_layout(
    extract_repo, extract_fake, no_local_extract, tmp_path, capsys
):
    path = _tracked_magic(extract_repo, "layout/THIN.mag")
    output = tmp_path / "o.spice"
    argv = extract_argv(extract_repo, output)
    argv[1] = str(path)

    assert main(argv) == 1

    _assert_refused(capsys, path)
    assert extract_fake.calls == []
    assert not output.exists()


def test_lvs_batch_refuses_a_magic_layout(lvs_repo, lvs_fake, capsys):
    path = _tracked_magic(lvs_repo, "THIN.mag")
    request = json.loads(lvs_doc(lvs_repo).read_text())
    request["layout"]["file"] = path.name
    lvs_doc(lvs_repo).write_text(json.dumps(request))

    assert main(lvs_argv(lvs_repo)) == 1

    _assert_refused(capsys, path)
    assert lvs_fake.calls == []


@pytest.mark.usefixtures("real_build_identity_git")
@pytest.mark.parametrize("mode", ["single", "rebuild", "async"])
def test_place_and_route_batch_refuses_a_magic_macro_view(
    par_fake, monkeypatch, capsys, mode
):
    args, files = _prepare(par_fake, monkeypatch, "lib", mode)
    files["gds"].write_bytes(_written(_thin(), _magic_options(), name="THIN"))

    assert main(args + (["--submit-only"] if mode == "async" else [])) == 1

    error = json.loads(capsys.readouterr().err)["error"]
    assert "is a Magic layout" in error["message"]
    assert par_fake.launched == []
    assert not list(par_fake.keep_dir.iterdir())
