"""`klt sim --closure-ignored-paths`: name a Git-ignored include (issue #10246).

By default a closure entry the repository excludes is `{"path": null,
"scope": "external"}` (#9454, #9460), so two ignored includes of one deck
differ by digest only and a reader cannot attribute either to a file. The
opt-in records each under `scope: "repo-ignored"` with its repo-relative
path, and `klt sim --check` re-hashes it by name.

Real repositories throughout (the bare `.git`-marked fixture directories
exercise no index), and every `--check` case reads a report the real writer
produced -- the reader never meets a hand-built entry.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from helpers.subprocess_fakes import _stub_subprocess_run
from klayout_tools import env_provenance, sim, sim_batch_complete, sim_staging
from klayout_tools.cli import main, sim_check_cmd
from klayout_tools.sim_batch_netlist import BatchNetlist
from klayout_tools.sim_closure_paths import (
    FLAG,
    SCOPE_REPO_IGNORED,
    default_shape,
    entry_fields,
    ignored_paths_requested,
    recording_ignored_paths,
)
from klayout_tools.sim_environment_report import NetlistDigests
from klayout_tools.sim_errors import SimError
from klayout_tools.sim_report_check import check_sim_report

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="requires git")

_REQUEST = {"netlist": "top.spice", "analysis": {"kind": "tran", "args": "1n 1u"}}
_FIELD = "environment.netlist_closure[{}].sha256"


def _git(*args: str) -> None:
    subprocess.run(["git", *args], check=True, capture_output=True, timeout=60)


def _init(path: Path, gitignore: str) -> Path:
    path.mkdir()
    _git("-C", str(path), "init", "-q")
    _git("-C", str(path), "config", "user.email", "test@example.com")
    _git("-C", str(path), "config", "user.name", "Test")
    (path / ".gitignore").write_text(gitignore)
    return path


def _commit(repo: Path) -> None:
    _git("-C", str(repo), "add", ".")
    _git("-C", str(repo), "commit", "-qm", "tracked")


def _layout(tmp_path: Path, *, outside: bool = True) -> Path:
    """The issue's layout: a tracked `bench/top.spice` including a tracked
    file, two files under the ignored `generated/`, and (with `outside`) one
    file outside the repository. Returns the request."""
    repo = _init(tmp_path / "repo", "generated/\n")
    for name in ("bench", "design", "generated"):
        (repo / name).mkdir()
    (repo / "design" / "tracked.spice").write_text("R1 a b 1k\n")
    (repo / "generated" / "ignored.spice").write_text("R2 a b 2k\n")
    (repo / "generated" / "ignored2.spice").write_text("R3 a b 3k\n")
    includes = [
        "../design/tracked.spice",
        "../generated/ignored.spice",
        "../generated/ignored2.spice",
    ]
    if outside:
        (tmp_path / "outside.spice").write_text("R9 a b 9k\n")
        includes.append(str(tmp_path / "outside.spice"))
    (repo / "bench" / "top.spice").write_text(
        "".join(f".include {name}\n" for name in includes)
    )
    request = repo / "bench" / "request.json"
    request.write_text(json.dumps(_REQUEST))
    _commit(repo)
    return request


def _closure(request: Path, monkeypatch, *, opt_in: bool) -> list[dict]:
    """`environment.netlist_closure` of a real `run_sim` (ngspice stubbed)."""
    _stub_subprocess_run(monkeypatch)
    if not opt_in:
        return sim.run_sim(str(request))["environment"]["netlist_closure"]
    with recording_ignored_paths(True):
        return sim.run_sim(str(request))["environment"]["netlist_closure"]


def _report(request: Path, monkeypatch) -> Path:
    """An opted-in report written beside its request, as it is committed."""
    _stub_subprocess_run(monkeypatch)
    with recording_ignored_paths(True):
        report = sim.run_sim(str(request))
    path = request.parent / "report.json"
    path.write_text(json.dumps(report))
    return path


def _row(result: dict, index: int) -> dict:
    return next(c for c in result["checks"] if c["field"] == _FIELD.format(index))


# --- the writer ---------------------------------------------------------------


def test_default_closure_still_discloses_no_ignored_path(tmp_path, monkeypatch):
    """No opt-in, no change: the three entries git does not carry are the
    path-less `external` shape, indistinguishable but for `sha256`."""
    closure = _closure(_layout(tmp_path), monkeypatch, opt_in=False)

    assert [(e["path"], e["scope"]) for e in closure] == [
        ("bench/top.spice", "repo"),
        ("design/tracked.spice", "repo"),
        (None, "external"),
        (None, "external"),
        (None, "external"),
    ]
    assert all(set(entry) == {"path", "scope", "sha256"} for entry in closure)


def test_opt_in_names_the_ignored_includes(tmp_path, monkeypatch):
    """Order and every digest are the default report's; only the two ignored
    in-repo entries gain a path, under their own scope. The tracked include
    stays `repo`, the file outside the repository stays path-less."""
    request = _layout(tmp_path)
    default = _closure(request, monkeypatch, opt_in=False)

    closure = _closure(request, monkeypatch, opt_in=True)

    assert [e["sha256"] for e in closure] == [e["sha256"] for e in default]
    assert closure[2]["sha256"] == hashlib.sha256(b"R2 a b 2k\n").hexdigest()
    assert closure[3]["sha256"] == hashlib.sha256(b"R3 a b 3k\n").hexdigest()
    assert [(e["path"], e["scope"]) for e in closure] == [
        ("bench/top.spice", "repo"),
        ("design/tracked.spice", "repo"),
        ("generated/ignored.spice", SCOPE_REPO_IGNORED),
        ("generated/ignored2.spice", SCOPE_REPO_IGNORED),
        (None, "external"),
    ]
    assert closure[:2] == default[:2] and closure[4] == default[4]
    assert not any(str(e["path"]).startswith("/") for e in closure)
    assert str(tmp_path) not in json.dumps(closure)


def test_opt_in_changes_nothing_but_the_closure(tmp_path, monkeypatch):
    """The opt-in is scoped to `netlist_closure[]`: the top-level `netlist`
    and every other `{path, scope}` field keep the shared normalizer's answer."""
    repo = _init(tmp_path / "repo", "scratch/\n")
    (repo / "design").mkdir()
    (repo / "design" / "dut.spice").write_text("R1 a b 1k\n")
    _commit(repo)
    (repo / "scratch").mkdir()
    (repo / "scratch" / "top.spice").write_text(".include ../design/dut.spice\n")
    request = repo / "scratch" / "request.json"
    request.write_text(json.dumps(_REQUEST))
    _stub_subprocess_run(monkeypatch)

    with recording_ignored_paths(True):
        report = sim.run_sim(str(request))

    # One rule for every hashed entry: an ignored top deck (entry 0) is named.
    assert [
        (e["path"], e["scope"]) for e in report["environment"]["netlist_closure"]
    ] == [
        ("scratch/top.spice", SCOPE_REPO_IGNORED),
        ("design/dut.spice", "repo"),
    ]
    assert report["netlist"] == {"path": None, "scope": "external"}


def test_sandbox_copy_discloses_its_prefix_only_under_the_opt_in(tmp_path, monkeypatch):
    """The #9454 layout -- a `.git`-less checkout copy under a directory the
    enclosing repository ignores. Default: no path at all. Opt-in: the path
    relative to that enclosing repository, sandbox prefix included, under
    `repo-ignored` and never `repo` -- the disclosure the caller asked for."""
    repo = _init(tmp_path / "outer", "loom-nt/\n")
    _commit(repo)
    baseline = repo / "loom-nt" / "h" / "run" / "baseline"
    baseline.mkdir(parents=True)
    (baseline / "shared.spice").write_text("R1 a b 1k\n")
    (baseline / "top.spice").write_text(".include shared.spice\n")
    request = baseline / "request.json"
    request.write_text(json.dumps(_REQUEST))

    default = _closure(request, monkeypatch, opt_in=False)
    closure = _closure(request, monkeypatch, opt_in=True)

    assert [(e["path"], e["scope"]) for e in default] == [(None, "external")] * 2
    assert [(e["path"], e["scope"]) for e in closure] == [
        ("loom-nt/h/run/baseline/top.spice", SCOPE_REPO_IGNORED),
        ("loom-nt/h/run/baseline/shared.spice", SCOPE_REPO_IGNORED),
    ]
    assert [e["sha256"] for e in closure] == [e["sha256"] for e in default]


def test_entry_fields_leaves_what_git_does_not_ignore_alone(tmp_path):
    """Only a path the repository *excludes* changes: tracked, merely
    untracked, outside the root, and a root git cannot answer for all keep
    the shared normalizer's answer under the opt-in."""
    request = _layout(tmp_path)
    repo = request.parent.parent
    (repo / "design" / "untracked.spice").write_text("R4 a b 4k\n")
    root = env_provenance.find_checkout_root(request.parent)
    marker = tmp_path / "marker"
    (marker / ".git").mkdir(parents=True)  # a `.git` with no repository behind it
    (marker / "generated").mkdir()
    (marker / "generated" / "x.spice").write_text("R5 a b 5k\n")

    with recording_ignored_paths(True):
        tracked = entry_fields(repo / "design" / "tracked.spice", root)
        untracked = entry_fields(repo / "design" / "untracked.spice", root)
        outside = entry_fields(tmp_path / "outside.spice", root)
        ignored = entry_fields(repo / "generated" / "ignored.spice", root)
        no_index = entry_fields(
            marker / "generated" / "x.spice",
            env_provenance.find_checkout_root(marker),
        )
        plain_root = entry_fields(repo / "generated" / "ignored.spice", str(root))

    assert tracked == {"path": "design/tracked.spice", "scope": "repo"}
    assert untracked == {"path": "design/untracked.spice", "scope": "repo"}
    assert outside == {"path": None, "scope": "external"}
    assert ignored == {"path": "generated/ignored.spice", "scope": SCOPE_REPO_IGNORED}
    assert no_index == {"path": "generated/x.spice", "scope": "repo"}
    assert plain_root == {"path": "generated/ignored.spice", "scope": "repo"}
    # ... and without the binding the ignored file is the default shape again.
    assert entry_fields(repo / "generated" / "ignored.spice", root) == {
        "path": None,
        "scope": "external",
    }


@pytest.mark.parametrize("value", ["yes", "true", 1, 0, None])
def test_a_non_boolean_opt_in_is_refused_not_guessed(value):
    with pytest.raises(SimError, match="must be a boolean") as excinfo:
        recording_ignored_paths(value)
    assert FLAG in str(excinfo.value)
    assert ignored_paths_requested() is False


def test_the_binding_ends_with_its_block():
    """Nested and failing blocks restore the previous binding, so one run's
    opt-in never reaches a later run in the same process."""
    assert ignored_paths_requested() is False
    with recording_ignored_paths(True):
        assert ignored_paths_requested() is True
        with recording_ignored_paths(False):
            assert ignored_paths_requested() is False
        assert ignored_paths_requested() is True
    with pytest.raises(RuntimeError), recording_ignored_paths(True):
        raise RuntimeError("boom")
    assert ignored_paths_requested() is False


def test_batch_snapshot_keys_and_resume_identity_ignore_the_opt_in(tmp_path):
    """What a batch job ships, fingerprints and later resumes against is
    digests only: naming the ignored includes changes the report's entries
    and nothing a resume or a staged-bytes check is keyed on."""
    request = _layout(tmp_path, outside=False)
    top = str(request.parent / "top.spice")
    root = env_provenance.find_checkout_root(request.parent)

    default = BatchNetlist.capture(_REQUEST, top, repo_root=root)
    with recording_ignored_paths(True):
        named = BatchNetlist.capture(_REQUEST, top, repo_root=root)

    entries = named.closure["netlist_closure"]
    assert [e["scope"] for e in entries] == [
        "repo",
        "repo",
        SCOPE_REPO_IGNORED,
        SCOPE_REPO_IGNORED,
    ]
    assert default_shape(entries) == default.closure["netlist_closure"]
    assert named.staged_digests() == default.staged_digests()
    assert [e["sha256"] for e in named.closure_key()] == [
        e["sha256"] for e in default.closure_key()
    ]
    assert sim_batch_complete.netlist_identity(
        NetlistDigests(named.sha256, named.closure)
    ) == sim_batch_complete.netlist_identity(
        NetlistDigests(default.sha256, default.closure)
    )


def test_other_closure_callers_are_untouched_without_the_binding(tmp_path):
    """`sim_staging.netlist_closure` also serves `klt lvs`: outside an
    opted-in `klt sim` run it reports an ignored include as before."""
    request = _layout(tmp_path, outside=False)
    root = env_provenance.find_checkout_root(request.parent)

    closure = sim_staging.netlist_closure(
        {}, str(request.parent / "top.spice"), repo_root=root
    )

    assert [e["scope"] for e in closure] == ["repo", "repo", "external", "external"]


# --- klt sim --check ------------------------------------------------------------


def test_check_rehashes_a_present_ignored_include_by_name(tmp_path, monkeypatch):
    """Where the ignored files exist, no `--netlist-at` is needed: each is
    located from its recorded path and matched like a `repo` entry."""
    report = _report(_layout(tmp_path, outside=False), monkeypatch)

    result = check_sim_report(str(report))

    assert (result["status"], result["diagnosis"]) == ("match", "intact")
    assert result["skipped"] == []
    assert _row(result, 2)["match"] is True and _row(result, 3)["match"] is True
    assert _row(result, 2)["actual"] == hashlib.sha256(b"R2 a b 2k\n").hexdigest()


def test_check_reports_an_edited_ignored_include_as_a_mismatch(tmp_path, monkeypatch):
    request = _layout(tmp_path, outside=False)
    report = _report(request, monkeypatch)
    (request.parent.parent / "generated" / "ignored.spice").write_text("R2 a b 22k\n")

    result = check_sim_report(str(report))

    assert result["status"] == "drifted" and result["diagnosis"] == "electrical"
    assert _row(result, 2)["match"] is False and "error" not in _row(result, 2)
    assert _row(result, 3)["match"] is True


def test_check_never_matches_a_clone_without_the_ignored_files(
    tmp_path, monkeypatch, capsys
):
    """A fresh clone has no ignored files. The row is a non-match that names
    the recorded path and how to supply the file -- never `status: match`."""
    request = _layout(tmp_path, outside=False)
    report = _report(request, monkeypatch)
    shutil.rmtree(request.parent.parent / "generated")

    assert main(["sim", "--check", str(report), "--format", "json"]) == 3
    result = json.loads(capsys.readouterr().out)

    assert (result["status"], result["diagnosis"]) == ("drifted", "indeterminate")
    for index, name in (
        (2, "generated/ignored.spice"),
        (3, "generated/ignored2.spice"),
    ):
        row = _row(result, index)
        assert row["match"] is False and row["actual"] is None
        assert "closure file not found" in row["error"]
        assert f"recorded as Git-ignored '{name}'" in row["error"]
        assert "--netlist-at" in row["error"]
    assert _row(result, 1)["match"] is True and "error" not in _row(result, 1)


def test_check_root_and_netlist_at_apply_as_for_a_repo_entry(tmp_path, monkeypatch):
    """`--root` re-anchors a `repo-ignored` entry like a `repo` one;
    `--netlist-at` names its file and still compares the recorded digest."""
    request = _layout(tmp_path, outside=False)
    repo = request.parent.parent
    report = _report(request, monkeypatch)
    relocated = tmp_path / "relocated"  # a plain copy: no `.git` at all
    shutil.copytree(repo, relocated, ignore=shutil.ignore_patterns(".git"))
    detached = tmp_path / "evidence.json"
    detached.write_text(report.read_text())

    unanchored = check_sim_report(str(detached))
    rooted = check_sim_report(str(detached), root=str(relocated))

    assert unanchored["status"] == "drifted" and len(unanchored["skipped"]) == 4
    assert f"scope '{SCOPE_REPO_IGNORED}'" in unanchored["skipped"][2]["reason"]
    assert (rooted["status"], rooted["diagnosis"]) == ("match", "intact")

    snapshots = [tmp_path / "a.spice", tmp_path / "b.spice"]
    for snapshot, name in zip(
        snapshots, ("ignored.spice", "ignored2.spice"), strict=True
    ):
        shutil.move(repo / "generated" / name, snapshot)
    named = check_sim_report(
        str(report), netlist_at={2: str(snapshots[0]), 3: str(snapshots[1])}
    )
    swapped = check_sim_report(
        str(report), netlist_at={2: str(snapshots[1]), 3: str(snapshots[0])}
    )

    assert (named["status"], named["diagnosis"]) == ("match", "intact")
    assert swapped["status"] == "drifted"
    assert not _row(swapped, 2)["match"] and not _row(swapped, 3)["match"]


# --- the CLI surface -------------------------------------------------------------


def test_cli_flag_names_the_includes_and_does_not_outlive_the_run(
    tmp_path, monkeypatch, capsys
):
    request = _layout(tmp_path)
    _stub_subprocess_run(monkeypatch)

    main(["sim", str(request), "--format", "json"])
    default = json.loads(capsys.readouterr().out)["environment"]["netlist_closure"]
    main(["sim", str(request), FLAG, "--format", "json"])
    named = json.loads(capsys.readouterr().out)["environment"]["netlist_closure"]

    assert [e["scope"] for e in default].count("external") == 3
    assert [e["path"] for e in named[2:4]] == [
        "generated/ignored.spice",
        "generated/ignored2.spice",
    ]
    assert default_shape(named) == default
    assert ignored_paths_requested() is False


@pytest.mark.parametrize(
    ("extra", "named"),
    [
        (["--check", "report.json"], "--check"),
        (["--regrade", "report.json"], "--regrade"),
        (["--batch-set", "a.json", "b.json"], "--batch-set"),
        (["request.json", "--op-lint"], "--op-lint"),
        (["--job-status", "job-1"], "--job-status"),
        (["--job-status", ""], "--job-status"),
        (["--cancel", "job-1"], "--cancel"),
        (["--list-jobs"], "--list-jobs"),
    ],
)
def test_cli_refuses_the_flag_where_no_closure_is_captured(extra, named, capsys):
    """A mode that writes no closure of its own cannot honour the opt-in, so
    it is a usage error naming both flags -- never silently ignored."""
    assert main(["sim", *extra, FLAG, "--format", "json"]) == 2
    error = json.loads(capsys.readouterr().err)["error"]["message"]
    assert FLAG in error and named in error


@pytest.mark.parametrize(
    "body",
    [
        {"decks": [{"id": "d0", "deck": "top.spice"}]},
        {"commands": [{"id": "c0", "argv": ["true"]}]},
    ],
)
def test_cli_refuses_the_flag_on_a_list_request(tmp_path, body, capsys):
    """Deck- and command-list reports record no `netlist_closure`."""
    (tmp_path / "top.spice").write_text("V1 a 0 1\n.end\n")
    request = tmp_path / "request.json"
    request.write_text(json.dumps(body))

    assert main(["sim", str(request), FLAG, "--format", "json"]) == 1
    error = json.loads(capsys.readouterr().err)["error"]["message"]
    assert FLAG in error and "corner requests" in error
    assert ignored_paths_requested() is False


def test_cli_refuses_a_non_boolean_opt_in_value(capsys):
    """A caller driving the command with its own namespace cannot switch the
    disclosure on with a truthy non-boolean."""
    args = argparse.Namespace(
        check=None, regrade=None, root=None, netlist_at=None, format="json",
        request="request.json", closure_ignored_paths="yes",
    )  # fmt: skip

    assert sim_check_cmd.run(args) == 2
    error = json.loads(capsys.readouterr().err)["error"]["message"]
    assert "must be a boolean" in error and FLAG in error
