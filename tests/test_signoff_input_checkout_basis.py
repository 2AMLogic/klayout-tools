"""`klt signoff` input artifacts: only the **graded checkout's** git index
speaks (issue #9327, the rule #9292 set for yield samples).

`tests/test_signoff_input_index_basis.py` pins the #5857 contract *inside*
the graded checkout -- a gitignored or never-added input is never read. This
file pins the other half: an input a report names **outside** that checkout
-- most often the legacy absolute host path of issue #2340 -- is asked of no
index. Whether some *unrelated* repository happens to sit above that path is
a property of the grading host, not of the commit, so a fresh clone (no
`.git` above the path) and a developer box (one above it) must render the
same candidates and the same `input_verified`.

It supersedes the #5857 sentence "an absolute echo pointing at another real
checkout's gitignored scratch is dropped by that checkout's index" for paths
outside the graded checkout: that rendering was `null` on a box with the
other repository and `true` on a host without it. Lives beside the #5857
file rather than in it (that file sits just under the size-ratchet limit).
"""

from __future__ import annotations

import json
import sys

import pytest

from klayout_tools.signoff import build_tier_report
from klayout_tools.signoff_artifact import (
    resolve_input_artifact_value,
    unverifiable_input_reason,
)
from test_signoff import DRC_CLEAN_ENVELOPE, _hash_of, _item, _manifest, _write
from test_signoff_input_index_basis import _git, _git_checkout, _repo_scoped_generic
from test_signoff_yield_index_basis import _unrelated_repo

_HOSTS = ("fresh", "devbox")


def _drc_envelope(artifact, content_hash: str) -> dict:
    """A `klt drc` envelope naming ``artifact`` exactly as invoked -- an
    absolute host path of the producing run (issue #2340)."""
    return {
        **DRC_CLEAN_ENVELOPE,
        "file": str(artifact),
        "provenance": {
            **DRC_CLEAN_ENVELOPE["provenance"],
            "input": {"content_hash": content_hash, "role": "layout"},
        },
    }


def _committed_report(repo, artifact, name: str = "drc.json", content_hash=None):
    """A `klt drc` report committed in ``repo``, naming ``artifact`` by its
    absolute path. ``content_hash`` defaults to the artifact's digest."""
    report = _write(
        repo, name, _drc_envelope(artifact, content_hash or _hash_of(artifact))
    )
    _git(repo, "add", name)
    _git(repo, "commit", "-qm", f"evidence {name}")
    return report


def _host_artifact(tmp_path, host: str, *, on_disk: bool = True):
    """``<tmp>/<host>/legacy/design.gds`` -- a path outside the graded
    checkout. The ``devbox`` host has an unrelated repository (with a real
    index) above it that does not track the file; ``fresh`` has no ``.git``
    above it, as on a clean CI runner."""
    artifact = tmp_path / host / "legacy" / "design.gds"
    artifact.parent.mkdir(parents=True)
    if on_disk:
        artifact.write_bytes(b"GDS-LEGACY")
    if host == "devbox":
        _unrelated_repo(tmp_path / host)
    return artifact


def _input_verified(report: str, **kwargs):
    result = build_tier_report(_manifest(evidence={"3": report}), **kwargs)
    return _item(result, 3)["citation"]["input_verified"]


def test_absolute_path_into_another_checkouts_scratch_is_true_by_presence(tmp_path):
    """The #5857 test this supersedes (``..._is_null``), updated on purpose:
    a pre-#2659 absolute echo pointing at gitignored scratch of a
    *different* real checkout lies outside the graded commit, so it is
    ``true`` by presence -- #9292's rule that what lies outside the commit
    is not the commit's business -- rather than dropped by whichever index
    happens to cover it on this host (``null`` here, ``true`` on a host
    without that checkout)."""
    graded = _git_checkout(tmp_path, name="graded")
    other = _git_checkout(tmp_path, name="other")
    (other / "scratch").mkdir()
    artifact = other / "scratch" / "block.gds"
    artifact.write_bytes(b"GDS-OTHER")

    assert _input_verified(_committed_report(graded, artifact)) is True


def test_gitignored_scratch_inside_the_graded_checkout_is_still_null(tmp_path):
    """Nothing changes inside the graded checkout: the same legacy absolute
    shape, naming gitignored scratch *of the graded checkout itself*, is
    dropped by its own index."""
    graded = _git_checkout(tmp_path, name="graded")
    (graded / "scratch").mkdir()
    artifact = graded / "scratch" / "block.gds"
    artifact.write_bytes(b"GDS-GRADED")

    assert _input_verified(_committed_report(graded, artifact)) is None


@pytest.mark.parametrize("copy_beside_evidence", [False, True])
def test_legacy_absolute_input_path_renders_the_same_on_every_host(
    tmp_path, copy_beside_evidence
):
    """The report's probe, as the parity contract. A committed `klt drc`
    report names its input by a legacy absolute path outside the checkout;
    the recorded digest is that file's. Both hosts keep the as-named
    candidate, so the render is ``true`` -- not ``true`` on a fresh clone
    and ``null`` on a developer box -- with or without a same-named copy
    committed beside the evidence (which then joins the candidates)."""
    graded = _git_checkout(tmp_path, name="graded")
    copy = graded / "design.gds"
    if copy_beside_evidence:
        copy.write_bytes(b"GDS-LEGACY")
        _git(graded, "add", "design.gds")
        _git(graded, "commit", "-qm", "the design, beside its evidence")

    for host in _HOSTS:
        artifact = _host_artifact(tmp_path, host)
        report = _committed_report(graded, artifact, name=f"drc-{host}.json")
        spec = {"kind": "file", "file": report}

        candidates = resolve_input_artifact_value(str(artifact), spec, str(graded))

        assert candidates == [str(artifact)] + (
            [str(copy)] if copy_beside_evidence else []
        )
        assert _input_verified(report) is True


def test_command_backed_legacy_input_path_renders_the_same_on_every_host(
    tmp_path, monkeypatch
):
    """The command-backed counterpart: the graded checkout is the one the
    entry's command runs in (``spec["cwd"]``), as for yield samples (issue
    #9309), so a path outside it is kept on every host."""
    graded = _git_checkout(tmp_path, name="graded")
    monkeypatch.chdir(tmp_path)

    for host in _HOSTS:
        artifact = _host_artifact(tmp_path, host)
        envelope = _drc_envelope(artifact, _hash_of(artifact))
        entry = {
            "command": [sys.executable, "-c", f"print({json.dumps(envelope)!r})"],
            "cwd": str(graded),
        }

        result = build_tier_report(_manifest(evidence={"3": entry}))

        assert _item(result, 3)["citation"]["input_verified"] is True


def test_unverifiable_reason_agrees_with_the_filter_on_every_host(tmp_path):
    """`unverifiable_input_reason` asks the same checkout root the candidate
    filter does. A legacy path outside the graded checkout that is not on
    disk is ``not_found`` on both hosts -- not ``untracked`` on the one
    that has an unrelated repository above it, a remedy ("`git add` and
    commit it") the commit could never act on."""
    graded = _git_checkout(tmp_path, name="graded")
    spec = {"kind": "command", "cwd": str(graded)}

    for host in _HOSTS:
        artifact = _host_artifact(tmp_path, host, on_disk=False)

        reason = unverifiable_input_reason(
            str(artifact), "sha256:" + "0" * 64, spec, None
        )

        assert reason == "not_found"


def test_explicit_repo_root_outside_any_git_names_the_graded_checkout(tmp_path):
    """`--repo-root` over an unpacked archive (no `.git`) is the graded
    checkout: a legacy path outside it renders ``true`` on both hosts."""
    archive = tmp_path / "archive"
    archive.mkdir()

    for host in _HOSTS:
        artifact = _host_artifact(tmp_path, host)
        report = _write(
            archive, f"drc-{host}.json", _drc_envelope(artifact, _hash_of(artifact))
        )

        assert _input_verified(report, repo_root=str(archive)) is True


def test_symlinked_repo_root_still_enters_the_graded_checkout(tmp_path):
    """An explicit ``--repo-root`` spelled through a symlink is the same
    checkout: gitignored scratch inside it stays ``null`` (the root is
    compared as a real path), not ``true`` as if it lay outside."""
    repo = _git_checkout(tmp_path)
    (repo / "scratch").mkdir()
    artifact = repo / "scratch" / "cellA.gds"
    artifact.write_bytes(b"GDS-A")
    envelope_path, recorded = _repo_scoped_generic(
        repo, path="scratch/cellA.gds", content_hash=_hash_of(artifact)
    )
    link = tmp_path / "link"
    link.symlink_to(repo)

    result = build_tier_report(
        _manifest(evidence={"8": {"file": envelope_path, "content_hash": recorded}}),
        repo_root=str(link),
    )

    assert _item(result, 8)["citation"]["input_verified"] is None
