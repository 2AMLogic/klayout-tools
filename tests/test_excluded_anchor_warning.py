"""The stderr warning that says output handles were withheld (issue #10993).

`env_provenance_repo.output_root` answers `NO_REPO_ROOT` for a run whose
anchor directory the repository excludes, so every output `{path, scope}`
field reads `{"path": null, "scope": "external"}` -- by design (#9454), but
silently: a runner whose request lived in an ignored `build/` saw its
artifacts written and no handle on any of them. The choke point now says so
on stderr, once per directory, with stdout JSON and exit codes unchanged.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import _warn, env_provenance_repo
from klayout_tools.cli import main
from klayout_tools.cli.output import emit_error, emit_success
from test_request_verbs_relocated_checkout import (
    _EXTERNAL,
    _IDS,
    _VERBS,
    _em,
    _functional_verification,
    _place_and_route,
    _run,
    _sta,
    _synthesize,
)
from test_sim_relocated_checkout import _relocated, _repo
from test_synthesize import _MACRO_MODULE_STATS, _macro_success_env, _stub_yosys_success

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_NO_REPO_ROOT = env_provenance_repo.NO_REPO_ROOT

#: The verbs with an output to withhold; `lef-abstract` echoes an input only.
_OUTPUT_VERBS = (_synthesize, _sta, _place_and_route, _em, _functional_verification)
_OUTPUT_IDS = [verb.__name__.lstrip("_") for verb in _OUTPUT_VERBS]

_SANDBOX_LINE = (
    "klt: warning: this run's anchor directory is git-ignored "
    "(loom-nt/h/run/baseline/), so its output paths are reported as "
    '{"path": null, "scope": "external"}; the files are still written '
    "there, under .klt/<verb>/<run_id>/ or the named outputs.dir"
)


@pytest.fixture(autouse=True)
def _nothing_announced_yet(monkeypatch):
    """The once-per-directory memory never leaks across tests."""
    monkeypatch.setattr(env_provenance_repo, "_announced", set())


def _warning_lines(err: str) -> list[str]:
    return [line for line in err.splitlines() if "klt: warning:" in line]


def _ignored_build_directory(tmp_path) -> tuple:
    """`(repo, build/)`: the issue's layout, `.gitignore` naming `build/`."""
    repo = _repo(tmp_path / "repo", gitignore="build/\n.klt/\n")
    anchor = repo / "build"
    anchor.mkdir()
    return repo, anchor


@pytest.mark.parametrize("verb", _OUTPUT_VERBS, ids=_OUTPUT_IDS)
def test_ignored_request_directory_warns_once_naming_it(
    tmp_path, monkeypatch, capsys, verb
):
    """Warn once for the ignored output directory and flag the ignored STA DEF."""
    _repo_, anchor = _ignored_build_directory(tmp_path)

    fields = _run(verb, monkeypatch, anchor)

    lines = _warning_lines(capsys.readouterr().err)
    (output_warning,) = [
        line for line in lines if "so its output paths are reported as" in line
    ]
    assert "(build/)" in output_warning
    if verb is _sta:
        (def_warning,) = [line for line in lines if line != output_warning]
        assert "request.def names a Git-ignored file" in def_warning
    else:
        assert lines == [output_warning]
    assert all(field == _EXTERNAL for field, _name in fields.values())


@pytest.mark.parametrize("verb", _VERBS, ids=_IDS)
def test_un_excluded_request_directory_is_silent(tmp_path, monkeypatch, capsys, verb):
    """An ordinary checkout whose `.klt/` is ignored by convention: the
    outputs keep their handles, so there is nothing to announce."""
    repo = _repo(tmp_path / "repo", gitignore=".klt/\n")

    _run(verb, monkeypatch, repo)

    assert _warning_lines(capsys.readouterr().err) == []


def test_request_outside_any_repository_is_silent(tmp_path, monkeypatch, capsys):
    """No repository owns the request, so no directory is "excluded": the
    outputs are `external` as ever, with nothing to name."""
    loose = tmp_path / "loose"
    loose.mkdir()

    _inputs, outputs = _synthesize(monkeypatch, loose)

    assert all(field == _EXTERNAL for field, _name in outputs.values())
    assert _warning_lines(capsys.readouterr().err) == []


def test_output_root_announces_a_directory_once(tmp_path, capsys):
    """A run scopes several output paths, each through a fresh root: still
    one line per directory, named repo-relative -- here the sandbox prefix
    of the relocated layout."""
    repo, baseline = _relocated(tmp_path)
    sibling = repo.joinpath("loom-nt", "other")
    sibling.mkdir()
    output_root = env_provenance_repo.output_root

    roots = [env_provenance_repo.find_checkout_root(baseline) for _ in range(3)]
    assert [output_root(root) for root in roots] == [_NO_REPO_ROOT] * 3
    assert output_root(env_provenance_repo.find_checkout_root(sibling)) is _NO_REPO_ROOT
    assert output_root(env_provenance_repo.find_checkout_root(repo)) == str(
        repo.resolve()
    )
    assert output_root(None) is None
    assert output_root("/plain") == "/plain"

    lines = capsys.readouterr().err.splitlines()
    assert len(lines) == 2
    assert lines[0] == _SANDBOX_LINE
    assert lines[1].startswith("klt: warning: ") and "(loom-nt/other/)" in lines[1]


def test_cli_json_prints_the_warning_ahead_of_an_unchanged_report(
    tmp_path, monkeypatch, capsys
):
    """`klt synthesize --format json build/request.json`, the reproduction:
    exit 0, stdout parses as the report with its handles withheld exactly as
    before, and stderr is the one advisory."""
    _repo_, anchor = _ignored_build_directory(tmp_path)
    request = _macro_success_env(anchor, monkeypatch, macros=[{"lef": "sram_8x8.lef"}])
    _stub_yosys_success(monkeypatch, module_stats=_MACRO_MODULE_STATS)

    exit_code = main(["synthesize", request, "--format", "json"])

    captured = capsys.readouterr()
    assert exit_code == 0
    lines = _warning_lines(captured.err)
    assert captured.err.splitlines() == lines and len(lines) == 1
    assert "(build/)" in lines[0]
    report = json.loads(captured.out)
    assert report["netlist_path"] == _EXTERNAL
    assert report["script_path"] == _EXTERNAL


def test_cli_json_drops_the_warning_ahead_of_the_error_envelope(
    tmp_path, monkeypatch, capsys
):
    """The roots are chosen before the engine is checked, so a run that then
    fails has the warning armed: under `--format json` it is dropped with the
    error (#6935) and stderr stays one JSON document."""
    _repo_, anchor = _ignored_build_directory(tmp_path)
    request = json.loads(
        Path(_macro_success_env(anchor, monkeypatch, macros=[])).read_text()
    )
    request["engine"] = "not-an-engine"
    request_path = anchor / "request.json"
    request_path.write_text(json.dumps(request))

    exit_code = main(["synthesize", str(request_path), "--format", "json"])

    captured = capsys.readouterr()
    assert exit_code == 1 and captured.out == ""
    assert json.loads(captured.err)["error"]["command"] == "synthesize"
    assert len(env_provenance_repo._announced) == 1  # the warning was armed


def test_the_warning_follows_the_shared_json_boundary(tmp_path, capsys):
    """The emitter through `klayout_tools._warn` (#6935): armed, the line is
    dropped by an error envelope and flushed ahead of a report; unarmed
    (text, a library call) it prints as it happens."""
    _repo_, baseline = _relocated(tmp_path)
    checkout = env_provenance_repo.find_checkout_root

    _warn.arm()
    env_provenance_repo.output_root(checkout(baseline))
    assert emit_error("synthesize", "boom", "json") == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert json.loads(captured.err)["error"]["message"] == "boom"

    for armed in (False, True):
        env_provenance_repo._announced.clear()
        _warn.discard()
        if armed:
            _warn.arm()
        env_provenance_repo.output_root(checkout(baseline))
        if armed:
            emit_success(
                {"schema_version": 1, "status": "ok"}, "json", lambda payload: None
            )
        captured = capsys.readouterr()
        assert captured.err == _SANDBOX_LINE + "\n"
        assert (
            json.loads(captured.out)["status"] == "ok" if armed else captured.out == ""
        )
    _warn.discard()
