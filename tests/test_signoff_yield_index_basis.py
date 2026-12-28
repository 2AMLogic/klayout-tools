"""Yield samples use the git index, including unresolved-path diagnostics (#6139).

Separate from test_signoff_input_index_basis.py to respect its size ratchet.
"""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

from klayout_tools.signoff import build_tier_report
from test_signoff import YIELD_PASS_ENVELOPE, _hash_of, _item, _manifest, _write
from test_signoff_input_index_basis import _git, _git_checkout


@pytest.mark.parametrize("gitignore", ["scratch/\n", ""])
@pytest.mark.parametrize("command_backed", [False, True])
@pytest.mark.parametrize("sample_form", ["file", "symlink", "directory_symlink"])
def test_untracked_yield_samples_render_identically_present_and_absent(
    tmp_path, monkeypatch, gitignore, command_backed, sample_form
):
    repo = _git_checkout(tmp_path, gitignore=gitignore)
    monkeypatch.chdir(repo)
    samples = repo / "scratch" / "samples.json"
    committed = repo / "data" / "samples.json"
    committed.parent.mkdir()
    committed.write_text('{"measurements": []}\n')
    _git(repo, "add", "data/samples.json")
    if sample_form == "directory_symlink":
        alias = samples.parent
        alias.symlink_to("data", target_is_directory=True)
    else:
        samples.parent.mkdir()
        alias = samples
        if sample_form == "symlink":
            alias.symlink_to("../data/samples.json")
        else:
            alias.write_bytes(committed.read_bytes())
    envelope = {**YIELD_PASS_ENVELOPE, "samples": "scratch/samples.json"}
    report = _write(repo, "yield.json", envelope)
    _git(repo, "add", "yield.json")
    _git(repo, "commit", "-qm", "yield evidence without samples")
    evidence = (
        {
            "command": [sys.executable, "-c", f"print({json.dumps(envelope)!r})"],
            "cwd": str(repo),
        }
        if command_backed
        else report
    )
    manifest = _manifest(evidence={"6": evidence})
    if command_backed:
        monkeypatch.chdir(tmp_path)  # Only the producing command runs in repo.

    present = build_tier_report(manifest)
    alias.unlink()
    absent = build_tier_report(manifest)

    assert json.dumps(present, sort_keys=True) == json.dumps(absent, sort_keys=True)
    citation = _item(present, 6)["citation"]
    assert citation["content_hash"] is None
    assert citation["input_verified"] is None
    assert citation["content_hash_unresolved"] == {
        "samples": "scratch/samples.json",
        "searched": [],
    }


def test_yield_samples_require_each_symlink_in_a_tracked_chain(tmp_path, monkeypatch):
    repo = _git_checkout(tmp_path)
    monkeypatch.chdir(repo)
    samples = repo / "samples.json"
    samples.write_text('{"measurements": []}\n')
    (repo / "first.json").symlink_to("second.json")
    (repo / "second.json").symlink_to(samples.name)
    report = _write(
        repo, "yield.json", {**YIELD_PASS_ENVELOPE, "samples": "first.json"}
    )
    manifest = _manifest(evidence={"6": report})
    _git(repo, "add", "samples.json", "first.json", "yield.json")
    assert _item(build_tier_report(manifest), 6)["citation"]["content_hash"] is None
    _git(repo, "add", "second.json")
    assert _item(build_tier_report(manifest), 6)["citation"][
        "content_hash"
    ] == _hash_of(samples)


@pytest.mark.parametrize("tracked_location", ["report", "cwd", "both"])
def test_yield_samples_only_hash_tracked_candidates(
    tmp_path, monkeypatch, tracked_location
):
    repo = _git_checkout(tmp_path)
    monkeypatch.chdir(repo)
    report_dir = repo / "reports"
    report_dir.mkdir()
    report_samples = report_dir / "samples.json"
    report_samples.write_text("report-relative samples\n")
    cwd_samples = repo / "samples.json"
    cwd_samples.write_text("cwd-relative samples\n")
    report = _write(
        report_dir, "yield.json", {**YIELD_PASS_ENVELOPE, "samples": "samples.json"}
    )
    selected = cwd_samples if tracked_location == "cwd" else report_samples
    _git(repo, "add", str(selected))
    if tracked_location == "both":
        _git(repo, "add", str(cwd_samples))
    _git(repo, "add", "reports/yield.json")
    _git(repo, "commit", "-qm", "tracked samples and yield evidence")

    citation = _item(build_tier_report(_manifest(evidence={"6": report})), 6)[
        "citation"
    ]

    assert citation["content_hash"] == _hash_of(selected)
    assert citation["input_verified"] is True
    assert "content_hash_unresolved" not in citation

    # Tracked-but-missing candidates remain in the post-filter diagnostic.
    report_samples.unlink()
    cwd_samples.unlink()
    missing = _item(build_tier_report(_manifest(evidence={"6": report})), 6)["citation"]
    assert missing["content_hash_unresolved"]["searched"] == (
        [str(report_samples), "samples.json"]
        if tracked_location == "both"
        else ["samples.json"]
        if tracked_location == "cwd"
        else [str(report_samples)]
    )


@pytest.mark.parametrize("explicit_root", [False, True])
def test_yield_samples_in_gitless_tree_still_hash(tmp_path, monkeypatch, explicit_root):
    monkeypatch.chdir(tmp_path)
    samples = tmp_path / "samples.json"
    samples.write_text('{"measurements": []}\n')
    report = _write(
        tmp_path, "yield.json", {**YIELD_PASS_ENVELOPE, "samples": "samples.json"}
    )

    result = build_tier_report(
        _manifest(evidence={"6": report}),
        repo_root=str(tmp_path) if explicit_root else None,
    )

    citation = _item(result, 6)["citation"]
    assert citation["content_hash"] == _hash_of(samples)
    assert citation["input_verified"] is True
    assert "content_hash_unresolved" not in citation


def test_tracked_yield_samples_resolve_from_command_cwd(tmp_path, monkeypatch):
    repo = _git_checkout(tmp_path)
    samples = repo / "samples.json"
    samples.write_text('{"measurements": []}\n')
    _git(repo, "add", "samples.json")
    _git(repo, "commit", "-qm", "samples")
    monkeypatch.chdir(tmp_path)
    envelope = {**YIELD_PASS_ENVELOPE, "samples": "samples.json"}

    result = build_tier_report(
        _manifest(
            evidence={
                "6": {
                    "command": [
                        sys.executable,
                        "-c",
                        f"print({json.dumps(envelope)!r})",
                    ],
                    "cwd": str(repo),
                }
            }
        )
    )

    citation = _item(result, 6)["citation"]
    assert citation["content_hash"] == _hash_of(samples)
    assert citation["input_verified"] is True


def _yield_cli_manifest(root, samples, command_backed):
    envelope = {**YIELD_PASS_ENVELOPE, "samples": samples}
    report = _write(root, "yield.json", envelope)
    evidence = (
        {
            "command": [sys.executable, "-c", f"print({json.dumps(envelope)!r})"],
            "cwd": str(root),
        }
        if command_backed
        else report
    )
    _write(root, "manifest.json", _manifest(evidence={"6": evidence}))


def _render_yield(root):
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "klayout_tools.cli",
            "signoff",
            "--manifest",
            "manifest.json",
            "--format",
            "json",
        ],
        cwd=root,
        capture_output=True,
    )
    # The partial manifest leaves other tier items unmet.
    assert result.returncode == 3, result.stderr.decode()
    return result.stdout


@pytest.mark.parametrize("link", [False, True])
@pytest.mark.parametrize("command_backed", [False, True])
def test_yield_samples_require_indexed_directory_before_parent_step(
    tmp_path, link, command_backed
):
    repo = _git_checkout(tmp_path)
    directory = repo / "scratch"
    directory.mkdir()
    samples = repo / "data.json"
    samples.write_text('{"measurements": []}\n')
    reference = "scratch/../data.json"
    if link:
        (repo / "samples.json").symlink_to(reference)
        reference = "samples.json"
    _yield_cli_manifest(repo, reference, command_backed)
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "commit the evidence and target")

    present = _render_yield(repo)
    directory.rmdir()
    assert _render_yield(repo) == present
    citation = _item(json.loads(present), 6)["citation"]
    assert citation["input_verified"] is None
    assert citation["content_hash_unresolved"] == {"samples": reference, "searched": []}

    # A clone creates scratch/ once a child of that directory is tracked.
    directory.mkdir()
    (directory / "tracked").touch()
    _git(repo, "add", "-f", "scratch/tracked")
    citation = _item(json.loads(_render_yield(repo)), 6)["citation"]
    assert citation["input_verified"] is True
    assert citation["content_hash"] == _hash_of(samples)


@pytest.mark.parametrize("command_backed", [False, True])
def test_unrepresentable_yield_sample_name_keeps_gitless_report(
    tmp_path, command_backed
):
    name = "invalid\0name"
    _yield_cli_manifest(tmp_path, name, command_backed)
    citation = _item(json.loads(_render_yield(tmp_path)), 6)["citation"]
    assert citation["content_hash"] is None
    assert citation["input_verified"] is None
    unresolved = citation["content_hash_unresolved"]
    assert unresolved["samples"] == name
    assert str(tmp_path / name) in unresolved["searched"]


# --------------------------------------------------------------------------- #
# Issue #9292: the graded checkout's own index is the only basis. Whatever
# repository happens to be an ancestor of a path outside that checkout on
# the grading host must not move the render.
# --------------------------------------------------------------------------- #


def _unrelated_repo(root) -> None:
    """An unrelated repository with an index at ``root``. A bare ``git
    init`` has no ``.git/index`` and so answers no trackedness question;
    a real checkout -- the developer box of issue #9292 -- does."""
    root.mkdir(exist_ok=True)
    (root / ".gitignore").write_text("")
    _git(root, "init", "-q")
    _git(root, "add", ".gitignore")


@pytest.mark.parametrize("samples_on_disk", [False, True])
def test_yield_samples_outside_checkout_disclose_the_same_on_every_host(
    tmp_path, monkeypatch, samples_on_disk
):
    """A committed yield report names its samples document by an absolute
    path outside the checkout. A fresh clone has no ``.git`` ancestor above
    that path; a developer box has an unrelated repository there. The two
    renders must agree: the path stays in ``searched`` when it cannot be
    read, and is hashed like any other candidate when it can."""
    repo = _git_checkout(tmp_path)
    samples = tmp_path / "elsewhere" / "samples.json"
    if samples_on_disk:
        samples.parent.mkdir()
        samples.write_text('{"measurements": [], "canary": "outside"}')
    report = _write(
        repo, "yield.json", {**YIELD_PASS_ENVELOPE, "samples": str(samples)}
    )
    _git(repo, "add", "yield.json")
    _git(repo, "commit", "-qm", "yield evidence naming samples outside the checkout")
    monkeypatch.chdir(repo)

    fresh_clone = _item(build_tier_report(_manifest(evidence={"6": report})), 6)
    _unrelated_repo(samples.parent)
    developer_box = _item(build_tier_report(_manifest(evidence={"6": report})), 6)

    assert developer_box == fresh_clone
    citation = fresh_clone["citation"]
    if samples_on_disk:
        assert citation["content_hash"] == _hash_of(samples)
        assert citation["input_verified"] is True
        assert "content_hash_unresolved" not in citation
    else:
        assert citation["content_hash"] is None
        assert citation["input_verified"] is None
        assert citation["content_hash_unresolved"] == {
            "samples": str(samples),
            "searched": [str(samples)],
        }


def _command_backed_yield_entry(samples: str, cwd) -> dict:
    """A command-backed evidence entry whose stdout is a `klt yield` report
    naming ``samples``; ``cwd`` is the checkout its command runs in, or
    ``None`` for this process's own cwd."""
    envelope = {**YIELD_PASS_ENVELOPE, "samples": samples}
    entry = {"command": [sys.executable, "-c", f"print({json.dumps(envelope)!r})"]}
    if cwd is not None:
        entry["cwd"] = str(cwd)
    return entry


def _outside_samples(tmp_path, samples_on_disk: bool):
    samples = tmp_path / "elsewhere" / "samples.json"
    if samples_on_disk:
        samples.parent.mkdir()
        samples.write_text('{"measurements": [], "canary": "outside"}')
    return samples


def _assert_disclosed_alike_on_every_host(manifest, samples):
    fresh_clone = _item(build_tier_report(manifest), 6)
    _unrelated_repo(samples.parent)
    developer_box = _item(build_tier_report(manifest), 6)

    assert developer_box == fresh_clone
    citation = fresh_clone["citation"]
    if samples.exists():
        assert citation["content_hash"] == _hash_of(samples)
        assert citation["input_verified"] is True
        assert "content_hash_unresolved" not in citation
    else:
        assert citation["content_hash"] is None
        assert citation["input_verified"] is None
        assert citation["content_hash_unresolved"] == {
            "samples": str(samples),
            "searched": [str(samples)],
        }


@pytest.mark.parametrize("samples_on_disk", [False, True])
@pytest.mark.parametrize("grader", ["gitless_tree", "another_checkout"])
def test_command_backed_yield_samples_outside_checkout_disclose_the_same_on_every_host(
    tmp_path, monkeypatch, samples_on_disk, grader
):
    """The command-backed counterpart (issue #9309). The checkout being
    graded is the one the entry's command runs in (``spec["cwd"]``); its
    index is the only basis, so a samples path outside it is disclosed alike
    on a fresh clone and on a developer box. The grading process stands
    elsewhere -- in a gitless tree, or in a checkout of its own -- so only
    the recorded ``cwd`` can name the checkout being graded."""
    repo = _git_checkout(tmp_path)
    samples = _outside_samples(tmp_path, samples_on_disk)
    manifest = _manifest(
        evidence={"6": _command_backed_yield_entry(str(samples), repo)}
    )
    if grader == "another_checkout":
        monkeypatch.chdir(_git_checkout(tmp_path, name="other"))
    else:
        monkeypatch.chdir(tmp_path)

    _assert_disclosed_alike_on_every_host(manifest, samples)


def test_command_backed_yield_samples_without_a_cwd_use_the_grading_checkout(
    tmp_path, monkeypatch
):
    """With no ``cwd`` recorded the command runs in this process's own cwd,
    so that directory's checkout is the one being graded -- the anchor
    ``repo_scoped_candidates`` gives a cwd-less command-backed entry's
    ``scope: "repo"`` inputs too (issue #9309)."""
    monkeypatch.chdir(_git_checkout(tmp_path))
    samples = _outside_samples(tmp_path, samples_on_disk=False)
    manifest = _manifest(
        evidence={"6": _command_backed_yield_entry(str(samples), None)}
    )

    _assert_disclosed_alike_on_every_host(manifest, samples)


def test_command_backed_yield_samples_in_a_gitless_cwd_keep_presence_behaviour(
    tmp_path, monkeypatch
):
    """A ``cwd`` with no ``.git`` ancestor names no checkout, exactly as a
    file-backed report with none does: a samples document beside the command
    still hashes, by filesystem presence, as it did before #9309."""
    monkeypatch.chdir(tmp_path)
    cwd = tmp_path / "archive"
    cwd.mkdir()
    samples = cwd / "samples.json"
    samples.write_text('{"measurements": []}\n')
    manifest = _manifest(evidence={"6": _command_backed_yield_entry(samples.name, cwd)})

    citation = _item(build_tier_report(manifest), 6)["citation"]

    assert citation["content_hash"] == _hash_of(samples)
    assert citation["input_verified"] is True


@pytest.mark.parametrize("symlink_tracked", [False, True])
def test_yield_samples_symlink_leaving_the_checkout_is_judged_by_its_own_index(
    tmp_path, monkeypatch, symlink_tracked
):
    """The report-relative candidate is a symlink inside the checkout whose
    target lies outside it. The checkout's index decides the symlink itself
    -- untracked is dropped everywhere, tracked is hashed everywhere -- and
    the repository above the target has no say on either host."""
    repo = _git_checkout(tmp_path, gitignore="")
    samples = tmp_path / "elsewhere" / "samples.json"
    samples.parent.mkdir()
    samples.write_text('{"measurements": [], "canary": "outside"}')
    link = repo / "scratch" / "samples.json"
    link.parent.mkdir()
    link.symlink_to(samples)
    report = _write(
        repo, "yield.json", {**YIELD_PASS_ENVELOPE, "samples": "scratch/samples.json"}
    )
    _git(repo, "add", "yield.json")
    if symlink_tracked:
        _git(repo, "add", "scratch/samples.json")
    _git(repo, "commit", "-qm", "yield evidence through a symlink leaving the checkout")
    monkeypatch.chdir(repo)

    fresh_clone = _item(build_tier_report(_manifest(evidence={"6": report})), 6)
    _unrelated_repo(samples.parent)
    developer_box = _item(build_tier_report(_manifest(evidence={"6": report})), 6)

    assert developer_box == fresh_clone
    citation = fresh_clone["citation"]
    if symlink_tracked:
        assert citation["content_hash"] == _hash_of(samples)
        assert citation["input_verified"] is True
        assert "content_hash_unresolved" not in citation
    else:
        assert citation["content_hash"] is None
        assert citation["input_verified"] is None
        assert citation["content_hash_unresolved"] == {
            "samples": "scratch/samples.json",
            "searched": [],
        }
