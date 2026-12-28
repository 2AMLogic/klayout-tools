"""An artifact-anchored `generic` citation refused `unverifiable_provenance`
names the bound artifact and why it could not be re-hashed (issue #9471).

The single-path binding used to render the bare reason with no `detail`, so
"the bound artifact is not committed" (commit it), "it is not on disk here"
(restore it or fix the path) and "the envelope records no hash" (re-produce
the evidence) read identically. The refusal now carries a one-entry
`detail.artifact_binding.members` whose `reason` names the cause -- and,
being a reading of the git index rather than of the working tree, the same
one on the producing host and in a fresh clone (#5857's parity). Set
bindings (`provenance.input.paths`) say the same per member (issue #11247,
`tests/test_signoff_set_member_reason.py`); one hand-written set is checked
here. Lives beside `tests/test_signoff_input_index_basis.py` (at its
size-ratchet ceiling), reusing its checkout helpers.
"""

from __future__ import annotations

import shutil
import subprocess

import pytest

from klayout_tools.cli.color import PLAIN
from klayout_tools.cli.signoff_cmd import _print_tier_report_text
from klayout_tools.signoff import build_tier_report
from klayout_tools.signoff_input_set import member_set_digest
from test_signoff import (
    GENERIC_PASS_ENVELOPE,
    _hash_of,
    _item,
    _manifest,
    _write,
)
from test_signoff_input_index_basis import _git, _git_checkout, _repo_scoped_generic

MEMBER_UNTRACKED = {
    "path": "inv.json",
    "content_hash": "sha256:placeholder",
    "status": "unverifiable",
    "reason": "untracked",
}


def _members(item: dict) -> list[dict]:
    return item["detail"]["artifact_binding"]["members"]


def _anchored(repo, item_id: int, *, path: str, digest: str, repo_root=None):
    """Grade an artifact-anchored `generic` citation of `path` for `item_id`."""
    envelope_path, _ = _repo_scoped_generic(
        repo, path=path, content_hash=digest, item_id=item_id
    )
    manifest = _manifest(
        evidence={str(item_id): {"file": envelope_path, "content_hash": digest}}
    )
    return _item(build_tier_report(manifest, repo_root=repo_root), item_id)


def _untracked_inv(repo):
    """The issue's own fixture: `inv.json` written, never `git add`ed."""
    artifact = repo / "inv.json"
    artifact.write_text('{"ota": "pin-bounded"}\n')
    status = subprocess.run(
        ["git", "-C", str(repo), "status", "--porcelain", "--", "inv.json"],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    ).stdout
    assert status == "?? inv.json\n"
    return _hash_of(artifact)


@pytest.mark.parametrize("item_id", [1, 2, 9, 10])
@pytest.mark.parametrize("explicit_root", [False, True], ids=["found", "flag"])
def test_untracked_bound_artifact_is_named_with_its_cause(
    tmp_path, item_id, explicit_root
):
    """AC: the row keeps its verdict and gains exactly one member naming the
    artifact and `untracked`, discovered or `--repo-root`-named root alike."""
    repo = _git_checkout(tmp_path)
    digest = _untracked_inv(repo)

    item = _anchored(
        repo,
        item_id,
        path="inv.json",
        digest=digest,
        repo_root=str(repo) if explicit_root else None,
    )

    assert item["status"] == "unmet"
    assert item["reason"] == "unverifiable_provenance"
    assert item["citation"] is None
    assert _members(item) == [{**MEMBER_UNTRACKED, "content_hash": digest}]
    assert "git add" in item["detail"]["hint"]


def test_adding_the_artifact_to_the_index_turns_the_same_citation_met(tmp_path):
    """AC: `git add inv.json`, change nothing else -- `met`, `input_verified:
    true`, no `detail`."""
    repo = _git_checkout(tmp_path)
    digest = _untracked_inv(repo)

    before = _anchored(repo, 2, path="inv.json", digest=digest)
    assert _members(before)[0]["reason"] == "untracked"

    _git(repo, "add", "inv.json")

    after = _anchored(repo, 2, path="inv.json", digest=digest)
    assert after["status"] == "met"
    assert after["citation"]["input_verified"] is True
    assert not after.get("detail")


def test_never_committed_artifact_names_untracked_on_a_fresh_clone_too(tmp_path):
    """The `reason` is a reading of the index, not of the working tree: the
    producing host (file present) and a fresh clone (file absent) render the
    same `detail`, as #5857 already guarantees the verdict."""
    repo = _git_checkout(tmp_path)
    digest = _untracked_inv(repo)
    envelope_path, _ = _repo_scoped_generic(
        repo, path="inv.json", content_hash=digest, item_id=2
    )
    _git(repo, "add", "item2.json")
    _git(repo, "commit", "-qm", "evidence only")
    clone = tmp_path / "clone"
    subprocess.run(
        ["git", "clone", "-q", str(repo), str(clone)],
        capture_output=True,
        check=True,
        timeout=60,
    )
    assert not (clone / "inv.json").exists()

    def graded(envelope: str) -> dict:
        return _item(
            build_tier_report(
                _manifest(evidence={"2": {"file": envelope, "content_hash": digest}})
            ),
            2,
        )

    host, fresh = graded(envelope_path), graded(str(clone / "item2.json"))

    assert fresh["reason"] == host["reason"] == "unverifiable_provenance"
    assert fresh["detail"] == host["detail"]
    assert _members(fresh)[0]["reason"] == "untracked"


def test_gitignored_artifact_present_on_disk_is_untracked(tmp_path):
    repo = _git_checkout(tmp_path)
    scratch = repo / "scratch" / "drc"
    scratch.mkdir(parents=True)
    artifact = scratch / "cellA.gds"
    artifact.write_bytes(b"GDS-A")

    item = _anchored(repo, 2, path="scratch/drc/cellA.gds", digest=_hash_of(artifact))

    assert _members(item)[0] == {
        "path": "scratch/drc/cellA.gds",
        "content_hash": _hash_of(artifact),
        "status": "unverifiable",
        "reason": "untracked",
    }


def test_tracked_symlink_to_an_untracked_file_is_untracked(tmp_path):
    """A committed link binds only what it points at: the target the index
    does not track is what was dropped, and the row says so."""
    repo = _git_checkout(tmp_path)
    target = repo / "target.gds"
    target.write_text("GDS-BYTES")
    (repo / "link.gds").symlink_to("target.gds")
    _git(repo, "add", "link.gds")
    _git(repo, "commit", "-qm", "track the link only")

    item = _anchored(repo, 2, path="link.gds", digest=_hash_of(target))

    assert _members(item)[0]["reason"] == "untracked"


def test_tracked_artifact_deleted_from_the_worktree_is_not_found(tmp_path):
    """In the index, absent on disk: nothing was dropped by the index, so the
    cause is the missing file -- `not_found`, never `untracked`."""
    repo = _git_checkout(tmp_path)
    artifact = repo / "ota.gds"
    artifact.write_text("GDS-BYTES")
    digest = _hash_of(artifact)
    envelope_path, _ = _repo_scoped_generic(
        repo, path="ota.gds", content_hash=digest, item_id=2
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "evidence")
    artifact.unlink()

    item = _item(
        build_tier_report(
            _manifest(evidence={"2": {"file": envelope_path, "content_hash": digest}})
        ),
        2,
    )

    assert _members(item)[0] == {
        "path": "ota.gds",
        "content_hash": digest,
        "status": "unverifiable",
        "reason": "not_found",
    }


def _gitless_copy(tmp_path, *, keep_artifact: bool):
    repo = _git_checkout(tmp_path)
    artifact = repo / "ota.gds"
    artifact.write_text("GDS-BYTES")
    digest = _hash_of(artifact)
    envelope_path, _ = _repo_scoped_generic(
        repo, path="ota.gds", content_hash=digest, item_id=2
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "evidence")
    copy = tmp_path / "archive-copy"
    shutil.copytree(repo, copy, ignore=shutil.ignore_patterns(".git"))
    if not keep_artifact:
        (copy / "ota.gds").unlink()
    return copy, copy / "item2.json", digest


def test_gitless_copy_missing_artifact_is_not_found(tmp_path):
    """No index to ask (`--repo-root` over a `.git`-less copy): the filter
    never applied, so an absent artifact is simply not found."""
    copy, _, digest = _gitless_copy(tmp_path, keep_artifact=False)

    item = _anchored(copy, 2, path="ota.gds", digest=digest, repo_root=str(copy))

    assert _members(item)[0]["reason"] == "not_found"


def test_repo_scoped_path_with_no_repo_root_is_unresolvable(tmp_path):
    """A `{path, scope: "repo"}` input over a `.git`-less copy with no
    `--repo-root`: no candidate was ever derived, so no artifact was dropped
    and none is missing -- the scope itself could not be resolved."""
    copy, _, digest = _gitless_copy(tmp_path, keep_artifact=True)

    item = _item(
        build_tier_report(
            _manifest(
                evidence={
                    "2": {"file": str(copy / "item2.json"), "content_hash": digest}
                }
            )
        ),
        2,
    )

    assert item["reason"] == "unverifiable_provenance"
    assert _members(item)[0]["reason"] == "unresolvable_scope"
    assert "--repo-root" in item["detail"]["hint"]


def test_bound_path_that_is_not_a_readable_file_is_unreadable(tmp_path):
    repo = _git_checkout(tmp_path)
    (repo / "docs").mkdir()
    (repo / "docs" / "a.md").write_text("tracked child\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "docs")
    digest = "sha256:" + "0" * 64

    item = _anchored(repo, 2, path="docs", digest=digest)

    assert _members(item)[0] == {
        "path": "docs",
        "content_hash": digest,
        "status": "unverifiable",
        "reason": "unreadable",
    }


def _pinned(repo, input_block: dict, *, digest: str):
    """Grade an item-2 citation whose `provenance.input` is `input_block`."""
    envelope = {
        **GENERIC_PASS_ENVELOPE,
        "t1_item": 2,
        "summary": "audited artifact for T1 item 2",
        "source": "ota.gds",
        "provenance": {
            "klt_version": "0.5.0",
            "klayout_version": "0.30.10",
            "pdk": None,
            "deck": None,
            "input": input_block,
        },
    }
    envelope_path = _write(repo, "item2.json", envelope)
    return _item(
        build_tier_report(
            _manifest(evidence={"2": {"file": envelope_path, "content_hash": digest}})
        ),
        2,
    )


def test_empty_recorded_hash_is_named(tmp_path):
    """The one no-provenance shape that reaches the anchored refusal -- an
    empty-string hash, which the pin compares equal to itself."""
    repo = _git_checkout(tmp_path)
    artifact = repo / "ota.gds"
    artifact.write_text("GDS-BYTES")

    item = _pinned(
        repo,
        {"content_hash": "", "path": {"path": "ota.gds", "scope": "repo"}},
        digest="",
    )

    assert item["reason"] == "unverifiable_provenance"
    assert _members(item)[0] == {
        "path": "ota.gds",
        "content_hash": "",
        "status": "unverifiable",
        "reason": "no_recorded_hash",
    }


def test_absent_recorded_hash_is_refused_before_the_binding(tmp_path):
    """An envelope that names the artifact but records no hash never reaches
    the artifact: the pin itself is unverifiable, and that -- not a member
    row -- is what the `detail` says."""
    repo = _git_checkout(tmp_path)
    artifact = repo / "ota.gds"
    artifact.write_text("GDS-BYTES")
    artifact_hash = _hash_of(artifact)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "evidence")

    item = _pinned(
        repo, {"path": {"path": "ota.gds", "scope": "repo"}}, digest=artifact_hash
    )

    assert item["reason"] == "unverifiable_provenance"
    assert item["detail"]["content_hash_pin"] == "unverifiable"
    assert "artifact_binding" not in item["detail"]


def test_set_member_gains_its_cause_and_hint(tmp_path):
    """A set binding (`provenance.input.paths`) says the same per member
    (issue #11247 -- in full in `tests/test_signoff_set_member_reason.py`):
    the gitignored member reads `untracked`, and the hint names the remedy."""
    repo = _git_checkout(tmp_path)
    (repo / "scratch").mkdir()
    (repo / "scratch" / "notes.txt").write_text("audit notes\n")
    notes = {
        "path": {"path": "scratch/notes.txt", "scope": "repo"},
        "content_hash": _hash_of(repo / "scratch" / "notes.txt"),
    }
    combined = member_set_digest([(notes["path"], notes["content_hash"])])

    item = _pinned(repo, {"content_hash": combined, "paths": [notes]}, digest=combined)

    assert item["reason"] == "unverifiable_provenance"
    assert _members(item) == [
        {**notes, "status": "unverifiable", "reason": "untracked"}
    ]
    assert "git add" in item["detail"]["hint"]


def test_text_row_names_the_artifact_and_why_it_was_dropped(tmp_path, capsys):
    repo = _git_checkout(tmp_path)
    digest = _untracked_inv(repo)
    envelope_path, _ = _repo_scoped_generic(
        repo, path="inv.json", content_hash=digest, item_id=2
    )
    result = build_tier_report(
        _manifest(evidence={"2": {"file": envelope_path, "content_hash": digest}})
    )

    _print_tier_report_text(result, PLAIN)

    assert (
        "        member inv.json: unverifiable (untracked)"
        in capsys.readouterr().out.splitlines()
    )
