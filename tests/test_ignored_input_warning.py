"""An omitted input location and its recovery command, from request to --check."""

import hashlib
import json
import os

import pytest

from helpers.subprocess_fakes import patch_openroad_run
from klayout_tools import lvs
from klayout_tools.cli import main
from klayout_tools.post_route_sta import PostRouteStaError
from test_lvs_output import _SPICE
from test_post_route_sta import _setup_success_env, _stub_openroad_success
from test_sim_relocated_checkout import _git, _repo

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_EXTERNAL = {"path": None, "scope": "external"}
_LVS_CHECK = "klt lvs --check REPORT --reference PATH"
_STA_CHECK = "klt sta REQUEST --check REPORT"


@pytest.fixture
def repo(tmp_path):
    return _repo(tmp_path / "design", gitignore="scratch/\n.klt/\n")


def _input(repo, kind, name, content):
    if kind == "external":
        # Ignored even in its own repository. Only the report checkout counts.
        directory = _repo(repo.parent / "other", gitignore=f"{name}\n")
    elif kind in ("ignored", "force-added"):
        directory = repo / "scratch"
        directory.mkdir()
    else:
        directory = repo
    path = directory / name
    path.write_text(content)
    if kind == "force-added":
        _git("-C", str(repo), "add", "--force", "--intent-to-add", str(path))
    return path


def _check_warning(stderr, field, command, repo):
    (line,) = [line for line in stderr.splitlines() if field in line]
    assert line.startswith("klt: warning:")
    assert "git-ignored" in line.lower()
    assert "omits" in line and command in line
    assert str(repo) not in line
    return line


def _check(args, capture, code, status):
    assert main([*args, "--format", "json"]) == code
    assert json.loads(capture.readouterr().out)["status"] == status


@pytest.mark.parametrize("kind", ["ignored", "unignored", "force-added", "external"])
def test_lvs_reference_report_and_check(repo, kind, capfd):
    layout = repo / "layout.spice"
    layout.write_text(_SPICE)
    reference = _input(repo, kind, "ref.spice", _SPICE)
    # The request lives outside the design checkout that scopes the report.
    request = repo.parent / "lvs.json"
    request.write_text(
        json.dumps(
            {
                "layout": {"netlist": os.path.relpath(layout, request.parent)},
                "reference": {"netlist": os.path.relpath(reference, request.parent)},
            }
        )
    )
    report_path = repo / "report.json"
    assert main(["lvs", str(request), "--format", "json", "-o", str(report_path)]) == 0
    captured = capfd.readouterr()
    report = json.loads(captured.out)
    assert report == json.loads(report_path.read_text())
    assert report["status"] == "match"
    assert (
        report["environment"]["reference_sha256"]
        == hashlib.sha256(reference.read_bytes()).hexdigest()
    )
    assert report["layout"] == {"scope": "repo", "path": "layout.spice"}
    if kind in ("ignored", "external"):
        assert report["reference"] == _EXTERNAL
    else:
        assert report["reference"] == {
            "scope": "repo",
            "path": reference.relative_to(repo).as_posix(),
        }
    if kind == "ignored":
        _check_warning(captured.err, "request.reference.netlist", _LVS_CHECK, repo)
        check = ["lvs", "--check", str(report_path)]
        _check(check, capfd, 4, "unverifiable")
        check.extend(["--reference", str(reference)])
        _check(check, capfd, 0, "match")
        reference.write_text("* edited reference\n")
        _check(check, capfd, 3, "drifted")
    else:
        assert "request.reference.netlist" not in captured.err


@pytest.mark.parametrize("fmt", ["text", "json"])
@pytest.mark.parametrize(
    ("before", "after"),
    [("", "*.spice\n"), ("*.spice\n", ""), ("*.spice\n", "*.spice\n")],
    ids=["rule-added", "rule-removed", "rule-kept"],
)
def test_lvs_warning_and_report_follow_ignore_rule_during_run(
    repo, before, after, fmt, capfd, monkeypatch
):
    layout = repo / "layout.spice"
    reference = repo / "ref.spice"
    layout.write_text(_SPICE)
    reference.write_text(_SPICE)
    (repo / ".gitignore").write_text(before)
    request = json.dumps(
        {"layout": {"netlist": str(layout)}, "reference": {"netlist": str(reference)}}
    )

    read_reference = lvs.read_reference_netlist

    def read_after_rule_change(*args, **kwargs):
        # LVS runs in a forked worker: only the shared stderr reaches this test.
        os.write(2, b"<rule change>\n")
        (repo / ".gitignore").write_text(after)
        return read_reference(*args, **kwargs)

    monkeypatch.setattr(lvs, "read_reference_netlist", read_after_rule_change)
    report_path = repo / "report.json"
    assert main(["lvs", request, "--format", fmt, "-o", str(report_path)]) == 0
    stderr = capfd.readouterr().err
    report = json.loads(report_path.read_text())
    assert report["status"] == "match"
    for field, name in (("layout", "layout.spice"), ("reference", "ref.spice")):
        assert report[field] == (
            _EXTERNAL if after else {"scope": "repo", "path": name}
        )

    # Text mode warns at preflight, before a later rule change can be seen.
    before_change, _ = stderr.split("<rule change>")
    warned_early = fmt == "text" and bool(before)
    if warned_early or after:
        _check_warning(stderr, "request.reference.netlist", _LVS_CHECK, repo)
    else:
        assert "request.reference.netlist" not in stderr
    assert ("request.reference.netlist" in before_change) == warned_early


def test_lvs_warns_before_inline_extraction(repo, capfd):
    reference = _input(repo, "ignored", "ref.spice", _SPICE)
    layout = repo / "bad.gds"
    layout.write_text("invalid GDS")
    request = json.dumps(
        {
            "layout": {"file": str(layout), "deck": "sky130"},
            "reference": {"netlist": str(reference)},
        }
    )

    assert main(["lvs", request, "--progress", "--format", "text"]) == 1
    err = capfd.readouterr().err
    warning = _check_warning(err, "request.reference.netlist", _LVS_CHECK, repo)
    assert err.index(warning) < err.index("extract_layout started")

    assert main(["lvs", request, "--format", "json"]) == 1
    captured = capfd.readouterr()
    assert captured.out == ""
    assert json.loads(captured.err)["error"]["command"] == "lvs"


@pytest.mark.parametrize(
    ("side", "invalid_path"),
    [
        ("reference", "ref\0.spice"),
        ("reference", "bad\0dir/ref.spice"),
        ("layout", "bad\0dir/layout.spice"),
    ],
)
def test_lvs_invalid_input_path_keeps_json_error(repo, side, invalid_path, capfd):
    netlists = {"layout": "layout.spice", "reference": "ref.spice"}
    for name in netlists.values():
        (repo / name).write_text(_SPICE)
    netlists[side] = invalid_path
    request = repo / "lvs.json"
    request.write_text(
        json.dumps({field: {"netlist": path} for field, path in netlists.items()})
    )

    assert main(["lvs", str(request), "--format", "json"]) == 1
    captured = capfd.readouterr()
    assert captured.out == ""
    error = json.loads(captured.err)["error"]
    assert error["command"] == "lvs"
    assert error["message"] == f"{side} netlist not found: {repo / invalid_path}"


@pytest.mark.parametrize("kind", ["ignored", "unignored", "force-added", "external"])
def test_sta_def_report_and_check(repo, kind, capfd, monkeypatch):
    geometry = _input(repo, kind, "placed.def", "# placed design\n")
    request = _setup_success_env(
        repo, monkeypatch, **{"def": os.path.relpath(geometry, repo)}
    )
    _stub_openroad_success(monkeypatch)
    assert main(["sta", request, "--format", "json"]) == 0
    captured = capfd.readouterr()
    report = json.loads(captured.out)
    assert report["status"] == "ok"
    digest = hashlib.sha256(geometry.read_bytes()).hexdigest()
    assert report["provenance"]["input"]["content_hash"] == f"sha256:{digest}"
    if kind in ("ignored", "external"):
        assert report["def_path"] == _EXTERNAL
    else:
        assert report["def_path"] == {
            "scope": "repo",
            "path": geometry.relative_to(repo).as_posix(),
        }
    if kind == "ignored":
        _check_warning(captured.err, "request.def", _STA_CHECK, repo)
        report_path = repo / "report.json"
        report_path.write_text(captured.out)
        check = ["sta", request, "--check", str(report_path)]
        _check(check, capfd, 0, "match")
        geometry.write_text("# edited DEF\n")
        _check(check, capfd, 3, "drifted")
    else:
        assert "request.def" not in captured.err


@pytest.mark.parametrize("fmt", ["text", "json"])
def test_sta_warning_at_openroad_dispatch(repo, fmt, capfd, monkeypatch):
    geometry = _input(repo, "ignored", "placed.def", "# placed design\n")
    request = _setup_success_env(repo, monkeypatch, **{"def": str(geometry)})
    before_dispatch = []

    def fail_openroad(cmd, **kwargs):
        assert cmd[0] == "openroad"
        before_dispatch.append(capfd.readouterr().err)
        raise PostRouteStaError("engine failed")

    patch_openroad_run(monkeypatch, fail_openroad)
    assert main(["sta", request, "--format", fmt]) == 1
    captured = capfd.readouterr()
    assert captured.out == ""
    (early,) = before_dispatch
    if fmt == "text":
        _check_warning(early, "request.def", _STA_CHECK, repo)
        assert "request.def" not in captured.err
    else:
        assert early == ""
        assert json.loads(captured.err)["error"]["message"] == "engine failed"
