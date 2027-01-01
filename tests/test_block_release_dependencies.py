"""A full release is reproducible from the commit it names (issue #12407).

The block here passes all eleven T1 items under the real ``klt signoff``
grader, so leaving one file out of the commit changes a real grade.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers.block_release_fixture import (
    EXAMPLE,
    build_block_repo,
    commit,
    drop_files,
    edit_json,
    git,
    install_fake_gh,
    pack,
    rewrite_checksums,
    sha256,
)
from klayout_tools import release_pack
from klayout_tools.coverage import build_check_coverage
from klayout_tools.drc import run_drc
from klayout_tools.lvs import run_lvs
from klayout_tools.release_check import check_package
from klayout_tools.release_package import (
    NOTES,
    PROVENANCE,
    SIGNOFF_MANIFEST,
    SIGNOFF_REPORT,
    ReleaseError,
)
from klayout_tools.release_reads import _on_audit, record_reads
from klayout_tools.release_remote import check_release, publish_package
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
    _complete_grade(root)
    return root


def _complete_grade(root):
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


def test_power_parts_preserve_the_failed_erc_citation(repo, tmp_path, monkeypatch):
    coverage = build_check_coverage(checked=['antenna:["gate0","poly"]'])
    coverage["checked"] = {"a": 1}
    edit_json(repo / "evidence/erc.json", lambda erc: erc.update(coverage=coverage))
    commit(repo, "malformed ERC coverage")

    out = tmp_path / "pkg"
    result = pack(repo, out, monkeypatch)
    row = json.loads((out / SIGNOFF_REPORT).read_text())["items"][10]
    assert row["reason"] == "malformed_coverage"
    cited = row["detail"]["cited_evidence"]
    assert cited["kind"] == "erc"
    assert [part["kind"] for part in cited["parts"]] == ["lvs"]
    assert result["check"]["status"] == "pass"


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


def test_an_ignored_link_to_a_committed_report_is_not_in_the_commit(
    repo, tmp_path, monkeypatch
):
    path = repo / CHARACTERIZATION
    path.rename(path.with_name("previous.json"))
    _untrack(repo, CHARACTERIZATION)
    path.symlink_to("previous.json")

    report = pack(repo, tmp_path / "pkg", monkeypatch)
    assert report["t1_met_count"] == 11 and report["source"]["dirty"] is False
    assert report["source"]["untracked_inputs"] == [CHARACTERIZATION]
    assert report["release_status"] == "prerelease"


def test_an_uncommitted_directory_link_cannot_supply_a_grading_input(
    repo, tmp_path, monkeypatch
):
    (repo / "alias").symlink_to("evidence", target_is_directory=True)
    (repo / ".gitignore").write_text("alias\n")
    alias = CHARACTERIZATION.replace("evidence/", "alias/")
    edit_json(
        repo / EXAMPLE / "manifest.json",
        lambda m: m["evidence"].update({"8": alias}),
    )
    commit(repo, "cite through an ignored directory link")
    report = pack(repo, tmp_path / "pkg", monkeypatch)
    assert report["t1_met_count"] == 11
    assert report["source"]["untracked_inputs"] == [alias]
    assert report["release_status"] == "prerelease"


@pytest.mark.parametrize("flag", ["--skip-worktree", "--assume-unchanged"])
@pytest.mark.parametrize("name", [CHARACTERIZATION, ERC_SPEC])
def test_index_flags_cannot_hide_uncommitted_grading_bytes(
    repo, tmp_path, monkeypatch, name, flag
):
    path = repo / name
    passing = path.read_bytes()
    path.write_text("{}")
    commit(repo, "commit a failing input")
    git(repo, "update-index", flag, name)
    path.write_bytes(passing)
    assert git(repo, "status", "--porcelain") == ""

    report = pack(repo, tmp_path / "pkg", monkeypatch)
    assert report["t1_met_count"] == 11
    assert report["source"]["dirty"] is True
    assert report["release_status"] == "prerelease"
    assert report["check"]["status"] == "pass"
    clone = pack(_clone(repo, tmp_path / "clone"), tmp_path / "pkg2", monkeypatch)
    assert clone["t1_met_count"] == 10


def test_an_unreadable_citation_is_portable_between_clean_clones(
    repo, tmp_path, monkeypatch
):
    _untrack(repo, CHARACTERIZATION)
    copies = []
    for name in ("first", "second"):
        out = tmp_path / f"pkg-{name}"
        result = pack(_clone(repo, tmp_path / name), out, monkeypatch)
        assert result["release_status"] == "prerelease"
        assert result["unmet_items"][0]["reason"] == "unreadable_evidence"
        copies.append({p.name: p.read_bytes() for p in out.iterdir()})
    assert copies[0] == copies[1]
    detail = json.loads(copies[0][SIGNOFF_REPORT])["items"][7]["detail"]
    assert detail == {"cwd": ".", "path": CHARACTERIZATION}
    assert all(str(tmp_path).encode() not in data for data in copies[0].values())


@pytest.mark.parametrize("mismatch", [False, True])
def test_an_lvs_report_cited_only_for_item_11_is_packaged_and_bound(
    repo, tmp_path, monkeypatch, mismatch
):
    """An unmet single group, either missing ERC or failing the LVS rule."""
    layout = (EXAMPLE / "layout.spice").read_text()
    change = ("W=4U", "W=8U") if mismatch else ("\nMA ", "\nMC ")
    (EXAMPLE / "second.spice").write_text(layout.replace(*change, 1))
    request = json.loads((EXAMPLE / "lvs.request.json").read_text())
    request["layout"]["netlist"] = "second.spice"
    (EXAMPLE / "second.request.json").write_text(json.dumps(request))
    result = run_lvs(str(EXAMPLE / "second.request.json"))
    assert result["status"] == ("mismatch" if mismatch else "match")
    path = EXAMPLE / "second-lvs.json"
    path.write_text(json.dumps(result))

    def cite(manifest):
        erc = manifest["evidence"]["11"][0]
        manifest["evidence"]["11"] = [erc, str(path)] if mismatch else [str(path)]

    edit_json(EXAMPLE / "manifest.json", cite)
    commit(repo, "cite a second LVS report")
    out = tmp_path / "pkg"
    report = pack(repo, out, monkeypatch)
    assert report["t1_met_count"] == 10
    if mismatch:
        assert report["unmet_items"][0]["reason"] == "lvs_did_not_pass"
    assert (out / "lvs-2.json").read_bytes() == path.read_bytes()
    assert [(f["code"], f["file"]) for f in report["check"]["failures"]] == [
        ("binding_unverifiable", "lvs-2.json")
    ]
    # Supplying the missing link suffices even though item 11 is unmet.
    second = EXAMPLE / "second-extract.json"
    extract = json.loads((EXAMPLE / "extract.json").read_text())
    extract.update(netlist_sha256=sha256(EXAMPLE / "second.spice"))
    second.write_text(json.dumps(extract))
    commit(repo, "add extraction evidence")
    out = tmp_path / "complete"
    extracts = (str(EXAMPLE / "extract.json"), str(second))
    report = pack(repo, out, monkeypatch, extract_reports=extracts)
    assert report["check"]["status"] == "pass"
    assert report["release_status"] == "prerelease"
    drop_files(out, "lvs-2.json")
    assert [f["code"] for f in check_package(str(out))["failures"]] == [
        "evidence_missing"
    ]


def _reject_locally_and_remotely(out, tmp_path, monkeypatch):
    rewrite_checksums(out)
    local = check_package(str(out), expect_pdk="sky130A")
    assert {f["code"] for f in local["failures"]} == {"signoff_citation_mismatch"}
    forge = install_fake_gh(tmp_path, monkeypatch)
    assert (
        publish_package(str(out), "owner/block", "v1")["reason"]
        == "package_check_failed"
    )
    assert forge.release is None
    assets = {p.name: p.read_bytes() for p in out.iterdir()}
    forge.seed_release("v1", local["source_commit"], assets)
    remote = check_release("owner/block", "v1", expect_pdk="sky130A")
    assert remote["failures"] == local["failures"]


def test_two_clean_drc_runs_on_the_same_stream_are_not_interchangeable(
    tmp_path, monkeypatch
):
    repo = build_block_repo(tmp_path / "repo")
    monkeypatch.chdir(repo)
    # Both decks check at least one layer, with different coverage gaps.
    stream = str(EXAMPLE / "block.gds")
    layout = kdb.Layout()
    layout.read(stream)
    layout.top_cell().shapes(layout.layer(34, 0)).insert(
        kdb.Box(50000, 50000, 60000, 60000)
    )
    layout.write(stream)
    sky, gf = (run_drc(stream, deck) for deck in ("sky130", "gf180mcu"))
    assert sky["status"] == gf["status"] == "clean"
    assert sky["coverage"]["layers_in_stream_without_rules"] == ["34/0"]
    (EXAMPLE / "drc.json").write_text(json.dumps(sky))
    digest = "sha256:" + sha256(Path(stream))
    edit_json(
        EXAMPLE / "manifest.json",
        lambda m: m["evidence"]["3"].update(content_hash=digest),
    )
    edit_json(
        EXAMPLE / "extract.json",
        lambda r: r["provenance"]["input"].update(content_hash=digest),
    )
    _complete_grade(repo)
    out = tmp_path / "pkg"
    report = pack(repo, out, monkeypatch, pdk="sky130A")
    assert report["release_status"] == "release" and report["check"]["status"] == "pass"
    (out / "drc.json").write_text(json.dumps(gf))
    _reject_locally_and_remotely(out, tmp_path, monkeypatch)


@pytest.mark.parametrize("item", ["1", "2", "3", "11"])
def test_a_met_rows_manifest_pin_must_match_the_grade(
    repo, tmp_path, monkeypatch, item
):
    out = tmp_path / "pkg"
    assert pack(repo, out, monkeypatch, pdk="sky130A")["release_status"] == "release"

    def repin(manifest):
        entry = manifest["evidence"][item]
        if item == "11":
            entry[1] = {"file": entry[1]}
            entry = entry[1]
        entry["content_hash"] = "sha256:" + "5" * 64

    edit_json(out / SIGNOFF_MANIFEST, repin)
    _reject_locally_and_remotely(out, tmp_path, monkeypatch)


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
    assert reads.files(str(tmp_path)) == [str(deck)]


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
    assert reads.files(str(tmp_path)) == [str(first)]
    with pytest.raises(ReleaseError, match="first"):
        reads.require_unchanged([str(first)])
