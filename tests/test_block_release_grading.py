"""A release needs the build's full checklist and committed grading inputs."""

from __future__ import annotations

import json
import shutil

import pytest

from helpers.block_release_fixture import (
    EXAMPLE,
    build_block_repo,
    commit,
    edit_json,
    grade_at_t1,
    install_fake_gh,
    pack,
    rewrite_checksums,
    sha256,
)
from klayout_tools.design_evidence_tiers import DEFAULT_DOC_PATH
from klayout_tools.release_check import check_package
from klayout_tools.release_package import NOTES, PROVENANCE, SIGNOFF_REPORT
from klayout_tools.release_remote import check_release, publish_package
from klayout_tools.signoff_attest_stream import build_stream_attestation

SHORT_DOC = """## The ladder
| **T1 — sim-validated** | Designed | Open tools |
## T1 checklist
2. **Layout**
3. **DRC clean**
4. **LVS clean**
"""


def test_a_shorter_checklist_cannot_promote_a_block(tmp_path, monkeypatch):
    """Use the real grader on the same commit in two different checkouts."""
    repo = build_block_repo(tmp_path / "repo")
    monkeypatch.chdir(repo)
    envelope = build_stream_attestation(str(EXAMPLE / "block.gds"))
    (repo / EXAMPLE / "attest.json").write_text(json.dumps(envelope))
    (repo / "short.md").write_text(SHORT_DOC)
    pin = envelope["provenance"]["input"]["content_hash"]
    entry = {"file": str(EXAMPLE / "attest.json"), "content_hash": pin}
    edit_json(
        repo / EXAMPLE / "manifest.json", lambda m: m["evidence"].update({"2": entry})
    )
    commit(repo, "attest the layout and vendor a shorter checklist")
    other = tmp_path / "second"
    shutil.copytree(repo, other)

    out = tmp_path / "pkg"
    monkeypatch.setenv("KLT_TIERS_DOC", str(tmp_path / "unused.md"))
    report = pack(repo, out, monkeypatch, tiers_doc=str(repo / "short.md"))
    signoff = json.loads((out / SIGNOFF_REPORT).read_text())
    assert signoff["tier"] == "T1" and signoff["t1_met_count"] == 3
    assert signoff["t1_item_count"] == 3 < signoff["build_t1_item_count"]
    assert report["source"]["untracked_inputs"] == []
    assert report["release_status"] == "prerelease"
    assert report["check"]["status"] == "pass"
    notes = (out / NOTES).read_text()
    assert "short.md" in notes
    assert str(signoff["build_t1_item_count"]) in notes.splitlines()[2]
    assert "clean checkout" not in notes
    assert "### Not met\n\n- none" not in notes
    assert signoff["source_doc_content_hash"] == "sha256:" + sha256(repo / "short.md")

    monkeypatch.setenv("KLT_TIERS_DOC", str(other / "short.md"))
    second = tmp_path / "pkg2"
    assert pack(other, second, monkeypatch)["release_status"] == "prerelease"
    assert {p.name: p.read_bytes() for p in out.iterdir()} == {
        p.name: p.read_bytes() for p in second.iterdir()
    }
    assert str(tmp_path) not in (out / SIGNOFF_REPORT).read_text() + notes

    forge = install_fake_gh(tmp_path, monkeypatch)
    assert publish_package(str(out), "owner/block", "v1")["prerelease"] is True
    assert forge.release["isPrerelease"] is True
    assert check_release("owner/block", "v1")["status"] == "pass"
    edit_json(out / PROVENANCE, lambda p: p.update(release_status="release"))
    rewrite_checksums(out)
    failures = check_package(str(out))["failures"]
    assert "release_status_mismatch" in {f["code"] for f in failures}


@pytest.mark.parametrize("count", ["missing", None, 10, 12])
def test_check_requires_the_build_count_on_a_release(tmp_path, monkeypatch, count):
    repo = build_block_repo(tmp_path / "repo")
    grade_at_t1(monkeypatch, repo)
    out = tmp_path / "pkg"
    assert pack(repo, out, monkeypatch)["release_status"] == "release"

    def change(report):
        if count == "missing":
            del report["build_t1_item_count"]
        else:
            report["build_t1_item_count"] = count

    edit_json(out / SIGNOFF_REPORT, change)
    rewrite_checksums(out)
    failures = check_package(str(out))["failures"]
    assert "release_status_mismatch" in {f["code"] for f in failures}


def test_an_ignored_grading_input_prevents_a_release(tmp_path, monkeypatch):
    repo = build_block_repo(tmp_path / "repo")
    grade_at_t1(monkeypatch, repo)
    (repo / ".gitignore").write_text("build/\n")
    (repo / "build").mkdir()
    characterization = {
        "schema_version": 1,
        "kind": "generic",
        "status": "pass",
        "summary": "Characterization complete",
    }
    (repo / "build/char.json").write_text(json.dumps(characterization))
    edit_json(
        repo / EXAMPLE / "manifest.json",
        lambda m: m["evidence"].update({"8": "build/char.json"}),
    )
    commit(repo, "cite an ignored report")
    out = tmp_path / "pkg"
    report = pack(repo, out, monkeypatch)
    rows = json.loads((out / SIGNOFF_REPORT).read_text())["items"]
    item = next(row for row in rows if row.get("id") == 8)
    assert item["citation"]["file"] == "build/char.json"
    assert report["source"]["dirty"] is False
    assert report["source"]["untracked_inputs"] == ["build/char.json"]
    assert report["release_status"] == "prerelease"
    assert "build/char.json" in (out / NOTES).read_text()
    assert report["check"]["status"] == "pass"


def test_an_alternate_checklist_with_the_canonical_name_is_disclosed(
    tmp_path, monkeypatch
):
    repo = build_block_repo(tmp_path / "repo")
    grade_at_t1(monkeypatch, repo)
    doc = repo / "docs" / "design-evidence-tiers.md"
    doc.parent.mkdir()
    shutil.copyfile(DEFAULT_DOC_PATH, doc)
    commit(repo, "vendor the full checklist")
    out = tmp_path / "pkg"
    report = pack(repo, out, monkeypatch, tiers_doc="docs/design-evidence-tiers.md")
    assert report["release_status"] == "release"
    assert (
        "alternate checklist `./docs/design-evidence-tiers.md`"
        in (out / NOTES).read_text()
    )


def test_repeating_a_row_cannot_replace_a_missing_item(tmp_path, monkeypatch):
    repo = build_block_repo(tmp_path / "repo")
    grade_at_t1(monkeypatch, repo)
    doc = repo / "repeated.md"
    doc.write_text(SHORT_DOC + "3. **DRC again**\n" * 8)
    commit(repo, "repeat one item to reach eleven rows")
    report = pack(repo, tmp_path / "pkg", monkeypatch, tiers_doc=doc.name)
    assert report["t1_item_count"] == report["t1_met_count"] == 11
    assert report["release_status"] == "prerelease"


@pytest.mark.parametrize("via_env", [False, True])
def test_an_external_full_checklist_is_an_untracked_input(
    tmp_path, monkeypatch, via_env
):
    repo = build_block_repo(tmp_path / "repo")
    grade_at_t1(monkeypatch, repo)
    override = tmp_path / "vendored.md"
    shutil.copyfile(DEFAULT_DOC_PATH, override)
    if via_env:
        monkeypatch.setenv("KLT_TIERS_DOC", str(override))
    out = tmp_path / "pkg"
    report = pack(repo, out, monkeypatch, tiers_doc=None if via_env else str(override))
    assert report["source"]["untracked_inputs"] == ["vendored.md"]
    assert report["release_status"] == "prerelease"
    assert "vendored.md" in (out / NOTES).read_text()
    assert json.loads((out / SIGNOFF_REPORT).read_text())["source_doc"] == "vendored.md"
    assert report["check"]["status"] == "pass"
