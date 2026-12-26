"""`klt drc --check --rerun` input resolution outside every git checkout
(issue #11361).

A committed report whose ``file`` is ``scope: "repo"`` with a path, re-run
from a tree with no git repository above it (a source export, a tarball, a
copied directory), used to exit ``1`` with "committed report has no 'file'
field to rerun" -- false: the field and its path were recorded, and it was
the checkout that was missing. ``--rerun`` now names the recorded path and
the missing checkout, and an echo that names no path at all keeps the old
message.

Kept out of ``tests/test_drc.py``: that file sits at its per-file size
ceiling, so the #11361 coverage lands here instead (the helpers it needs
are imported from ``test_drc``, the same cross-module pattern
``test_drc_max_violations.py`` uses).
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from klayout_tools import env_provenance
from klayout_tools.cli import main
from klayout_tools.drc import DrcError, rerun_drc_report, run_drc
from test_drc import _make_violation_layout


def _checkout_root_within(boundary: Path):
    """A stand-in for ``env_provenance.find_repo_root`` that reports a
    checkout only at or under ``boundary``, so a git repository sitting above
    the temporary directory (a ``--basetemp`` inside a clone, a ``$TMPDIR``
    under one) is never picked up and a no-checkout case keeps meaning that
    wherever pytest puts ``tmp_path``."""
    limit = boundary.resolve()
    real_find_repo_root = env_provenance.find_repo_root

    def find_repo_root(start=None):
        root = real_find_repo_root(start)
        return root if root is not None and Path(root).is_relative_to(limit) else None

    return find_repo_root


def _exported_drc_report(tmp_path_factory, monkeypatch) -> Path:
    """The issue's reproduction: a report recorded inside a git repository,
    then kept in a tree whose ``.git`` was moved away (a source export).
    Returns the report's path. Its ``file`` is ``{path: "violation.gds",
    scope: "repo"}`` and the layout is present at that relative path, but no
    checkout contains the report."""
    export = tmp_path_factory.mktemp("outside-any-repo")
    monkeypatch.setattr(env_provenance, "find_repo_root", _checkout_root_within(export))
    tree = export / "tree"
    (tree / ".git").mkdir(parents=True)
    _make_violation_layout().write(str(tree / "violation.gds"))
    report = run_drc(str(tree / "violation.gds"), "sky130")
    assert report["file"] == {"path": "violation.gds", "scope": "repo"}
    report_path = tree / "violation.drc.json"
    report_path.write_text(json.dumps(report), encoding="utf-8")
    shutil.rmtree(tree / ".git")
    assert env_provenance.find_repo_root(tree) is None
    return report_path


def test_rerun_names_a_repo_scoped_file_outside_every_checkout(
    tmp_path_factory, monkeypatch, capsys
):
    """With no checkout to resolve a ``scope: "repo"`` ``file`` against,
    ``--rerun`` says the input cannot be resolved, names the recorded path
    and the missing checkout, and offers a remedy that works -- never the
    false "committed report has no 'file' field to rerun"."""
    report_path = _exported_drc_report(tmp_path_factory, monkeypatch)
    tree = report_path.parent

    with pytest.raises(DrcError) as excinfo:
        rerun_drc_report(str(report_path))

    message = str(excinfo.value)
    assert "cannot resolve the input 'violation.gds'" in message
    assert 'the recorded path is repo-scoped (scope: "repo")' in message
    assert (
        f"no git checkout contains the report's directory ({tree}); run --rerun "
        "on a report kept inside the checkout" in message
    )
    assert "no 'file' field" not in message
    # Outside a checkout an explicit input ends in `drifted` (`file.scope`
    # `repo` vs `external`), so the remedy must not offer the positional.
    assert "<file>" not in message and "positional" not in message

    # Both formats keep the exit-1 error envelope; no traceback.
    assert main(["drc", "--check", str(report_path), "--rerun"]) == 1
    assert capsys.readouterr().err == f"klt drc: {message}\n"
    assert (
        main(["drc", "--check", str(report_path), "--rerun", "--format", "json"]) == 1
    )
    captured = capsys.readouterr()
    assert captured.out == ""
    assert json.loads(captured.err) == {
        "schema_version": 1,
        "error": {"command": "drc", "message": message},
    }

    # The remedy the message names works: the same tree as a checkout again.
    (tree / ".git").mkdir()
    assert rerun_drc_report(str(report_path))["status"] == "match"


@pytest.mark.parametrize(
    "file_value",
    [
        pytest.param(None, id="no-field"),
        pytest.param({"path": None, "scope": "external"}, id="external"),
        pytest.param({"path": None, "scope": "absent"}, id="absent"),
    ],
)
def test_rerun_keeps_the_no_file_message_for_an_echo_without_a_path(
    tmp_path_factory, monkeypatch, file_value
):
    """An echo that names no path at all has nothing to resolve, checkout or
    not: it keeps the "no 'file' field to rerun" error, so the
    unresolvable-input message stays reserved for a recorded path."""
    report_path = _exported_drc_report(tmp_path_factory, monkeypatch)
    report = json.loads(report_path.read_text(encoding="utf-8"))
    if file_value is None:
        del report["file"]
    else:
        report["file"] = file_value
    report_path.write_text(json.dumps(report), encoding="utf-8")

    with pytest.raises(DrcError) as excinfo:
        rerun_drc_report(str(report_path))

    assert str(excinfo.value) == (
        f"committed report has no 'file' field to rerun: {report_path}"
    )
