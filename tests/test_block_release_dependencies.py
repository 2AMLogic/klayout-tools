"""A full release is reproducible from the commit it names (issue #12407).

The block here passes all eleven T1 items under the real ``klt signoff``
grader, so leaving one file out of the commit changes a real grade.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from helpers.block_release_fixture import (
    EXAMPLE,
    build_block_repo,
    commit,
    edit_json,
    pack,
    rewrite_checksums,
    sha256,
)
from klayout_tools import release_pack
from klayout_tools.release_check import check_package
from klayout_tools.release_package import NOTES, PROVENANCE, ReleaseError
from klayout_tools.release_reads import _on_audit, record_reads
from klayout_tools.signoff_attest_stream import build_stream_attestation
from test_signoff import (
    ERC_CLEAN_ENVELOPE,
    ERC_SUPPLY_SPEC,
    _erc_evidence,
    _full_t1_evidence,
)

ERC_SPEC = "evidence/erc-spec.json"
CHARACTERIZATION = "evidence/analog-characterization.json"


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """The example block with repo-relative evidence for every T1 item."""
    root = build_block_repo(tmp_path / "repo")
    monkeypatch.chdir(root)
    evidence_dir = Path("evidence")
    evidence_dir.mkdir()
    layout = str(EXAMPLE / "block.gds")
    attestation = EXAMPLE / "attest.json"
    attestation.write_text(json.dumps(build_stream_attestation(layout)))
    stream = "sha256:" + sha256(Path(layout))
    spec = {
        **ERC_SUPPLY_SPEC,
        "nets": [{"name": n, "kind": "supply"} for n in ("VIN", "VSS")],
        "ties": [{**ERC_SUPPLY_SPEC["ties"][0], "net": "VIN"}],
    }
    provenance = {**ERC_CLEAN_ENVELOPE["provenance"], "input": {"content_hash": stream}}
    erc = _erc_evidence(
        evidence_dir, {**ERC_CLEAN_ENVELOPE, "provenance": provenance}, spec
    )
    evidence = _full_t1_evidence(evidence_dir)

    def cite(manifest):
        evidence["2"] = {"file": str(attestation), "content_hash": stream}
        evidence["3"] = manifest["evidence"]["3"]
        evidence["4"] = manifest["evidence"]["4"]
        evidence["11"] = [erc, evidence["4"]]
        manifest["evidence"] = evidence

    edit_json(root / EXAMPLE / "manifest.json", cite)
    commit(root, "evidence for every item")
    return root


def _clone(repo: Path, target: Path) -> Path:
    subprocess.run(["git", "clone", "-q", str(repo), str(target)], check=True)
    return target


def _untrack(repo: Path, name: str) -> None:
    """Leave ``name`` in the checkout but out of the next commit."""
    (repo / ".gitignore").write_text(name + "\n")
    subprocess.run(["git", "-C", str(repo), "rm", "-q", "--cached", name], check=True)
    commit(repo, "ignore an input")


def test_a_fresh_clone_packs_to_the_same_full_release(repo, tmp_path, monkeypatch):
    report = pack(repo, tmp_path / "pkg", monkeypatch)
    assert report["unmet_items"] == [] and report["t1_met_count"] == 11
    assert report["source"]["untracked_inputs"] == []
    assert report["release_status"] == "release"
    assert report["check"]["status"] == "pass", report["check"]

    clone = _clone(repo, tmp_path / "clone")
    assert pack(clone, tmp_path / "pkg2", monkeypatch)["release_status"] == "release"
    assert {p.name: p.read_bytes() for p in (tmp_path / "pkg").iterdir()} == {
        p.name: p.read_bytes() for p in (tmp_path / "pkg2").iterdir()
    }


def test_a_file_only_the_grader_opens_must_be_in_the_commit(
    repo, tmp_path, monkeypatch
):
    """No citation names the ERC spec: the ERC report points to it."""
    _untrack(repo, ERC_SPEC)
    report = pack(repo, tmp_path / "pkg", monkeypatch)
    assert report["t1_met_count"] == 11 and report["source"]["dirty"] is False
    assert report["source"]["untracked_inputs"] == [ERC_SPEC]
    assert report["release_status"] == "prerelease"
    assert report["check"]["status"] == "pass"

    clone = pack(_clone(repo, tmp_path / "clone"), tmp_path / "pkg2", monkeypatch)
    assert [item["id"] for item in clone["unmet_items"]] == [11]


def test_evidence_from_a_command_does_not_support_a_release(
    repo, tmp_path, monkeypatch
):
    edit_json(
        repo / EXAMPLE / "manifest.json",
        lambda m: m["evidence"].update({"8": {"command": ["cat", CHARACTERIZATION]}}),
    )
    _untrack(repo, CHARACTERIZATION)
    out = tmp_path / "pkg"
    report = pack(repo, out, monkeypatch)
    assert report["t1_met_count"] == 11 and report["source"]["untracked_inputs"] == []
    assert report["release_status"] == "prerelease"
    assert report["check"]["status"] == "pass"
    assert "evidence for #8 comes from a command" in (out / NOTES).read_text()

    edit_json(out / PROVENANCE, lambda p: p.update(release_status="release"))
    rewrite_checksums(out)
    codes = [f["code"] for f in check_package(str(out))["failures"]]
    assert codes == ["release_status_mismatch"]


@pytest.mark.parametrize("committed", [True, False])
def test_an_input_that_changes_while_packing_is_an_error(
    repo, tmp_path, monkeypatch, committed
):
    real = release_pack._renders

    def edit_after_rendering(*args):
        result = real(*args)
        with open(repo / EXAMPLE / "schematic.spice", "a") as handle:
            handle.write("* edited\n")
        if committed:
            commit(repo, "edit the schematic")
        return result

    monkeypatch.setattr(release_pack, "_renders", edit_after_rendering)
    out = tmp_path / "pkg"
    expected = "checkout moved from" if committed else "being built: schematic.spice"
    with pytest.raises(ReleaseError, match=expected):
        pack(repo, out, monkeypatch)
    assert not out.exists()


def test_a_pdk_file_is_not_an_input_unless_the_checkout_is_inside(
    tmp_path, monkeypatch
):
    deck = tmp_path / "pdk" / "deck.lvs"
    deck.parent.mkdir()
    deck.write_text("deck")
    monkeypatch.setenv("PDK_ROOT", str(deck.parent))
    with record_reads() as reads:
        deck.read_text()
    assert reads.files(str(tmp_path / "repo")) == []
    assert reads.files(str(deck.parent / "repo")) == [str(deck)]


def test_only_files_opened_for_reading_inside_the_block_are_recorded(tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    first.write_text("1")
    with record_reads() as reads:
        first.read_text()
        second.write_text("2")
        os.close(os.open(os.devnull, os.O_RDONLY))
        Path(release_pack.__file__).read_text()
        for path in (3, str(tmp_path / "nul\0byte"), b"bytes"):
            _on_audit("open", (path, "r", 0))
    second.read_text()
    _on_audit("open", (str(second), "r", 0))
    assert reads.files(str(tmp_path)) == [str(first)]
    reads.require_unchanged([str(first), str(second)])
    first.unlink()
    with pytest.raises(ReleaseError, match="first"):
        reads.require_unchanged([str(first)])
