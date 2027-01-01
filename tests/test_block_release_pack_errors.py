"""``klt release pack`` refusals and the choices it makes about inputs
(issue #12407): what cannot be packed is an error with nothing written, and
the netlist, PDK and source commit come from where the docs say. The package
itself is in ``tests/test_block_release_pack.py``.
"""

from __future__ import annotations

import gzip
import json
import shutil

import klayout.db as kdb
import pytest

from helpers.block_release_fixture import (
    EXAMPLE,
    build_block_repo,
    commit,
    edit_json,
    git,
    pack,
    sha256,
)
from klayout_tools.release_package import (
    CHECKSUMS,
    ReleaseError,
    bare_hex,
    cited_files,
    gunzip,
    load_json_bytes,
    parse_checksums,
    read_bytes,
    release_status,
)


@pytest.fixture
def repo(tmp_path):
    return build_block_repo(tmp_path / "repo")


def _refused(repo, tmp_path, monkeypatch, match, **overrides):
    out = overrides.pop("out", tmp_path / "pkg")
    with pytest.raises(ReleaseError, match=match):
        pack(repo, out, monkeypatch, **overrides)
    return out


def test_an_output_that_holds_anything_is_refused_untouched(
    repo, tmp_path, monkeypatch
):
    out = tmp_path / "pkg"
    out.mkdir()
    (out / "leftover").write_text("an earlier run")
    _refused(repo, tmp_path, monkeypatch, "is not empty")
    assert [path.name for path in out.iterdir()] == ["leftover"]

    occupied = tmp_path / "a-file"
    occupied.write_text("not a directory")
    _refused(repo, tmp_path, monkeypatch, "not a usable directory", out=occupied)

    # An existing empty directory is fine, and a refusal creates nothing.
    empty = tmp_path / "empty"
    empty.mkdir()
    assert pack(repo, empty, monkeypatch)["status"] == "packed"
    absent = _refused(
        repo, tmp_path, monkeypatch, "could not read layout", out=tmp_path / "new",
        layout="absent.gds",
    )  # fmt: skip
    assert not absent.exists()


@pytest.mark.parametrize(
    ("content", "match"),
    [
        (b"{not json", "is not valid JSON"),
        (b"[]", "must be a JSON object"),
        (b'{"block": "b", "kind": "no-such-kind"}', "could not grade"),
    ],
)
def test_a_manifest_that_cannot_be_graded_is_refused(
    repo, tmp_path, monkeypatch, content, match
):
    (repo / EXAMPLE / "manifest.json").write_bytes(content)

    _refused(repo, tmp_path, monkeypatch, match)


def test_a_layout_that_is_not_one_packable_stream_is_refused(
    repo, tmp_path, monkeypatch
):
    (repo / "notes.gds").write_text("not a stream")
    _refused(repo, tmp_path, monkeypatch, "is not a GDSII stream", layout="notes.gds")

    layout = kdb.Layout()
    layout.read(str(repo / EXAMPLE / "block.gds"))
    layout.write(str(repo / "block.oas"))
    (repo / "block.oas.gz").write_bytes(
        gzip.compress((repo / "block.oas").read_bytes())
    )
    _refused(repo, tmp_path, monkeypatch, "plain OASIS stream", layout="block.oas.gz")

    layout.create_cell("second_top")
    layout.write(str(repo / "two-tops.gds"))
    _refused(repo, tmp_path, monkeypatch, "2 top cells", layout="two-tops.gds")
    _refused(
        repo, tmp_path, monkeypatch, "cell 'absent' not found",
        layout="two-tops.gds", top="absent",
    )  # fmt: skip
    edit_json(repo / EXAMPLE / "manifest.json", lambda m: m.update(evidence={}))
    commit(repo, "two tops")
    report = pack(
        repo, tmp_path / "pkg", monkeypatch,
        layout="two-tops.gds", top="current_mirror", extract_reports=(),
    )  # fmt: skip
    assert report["top_cell"] == "current_mirror"


def test_the_netlist_is_the_lvs_reference_unless_one_is_given(
    repo, tmp_path, monkeypatch
):
    reference = repo / EXAMPLE / "schematic.spice"
    found = pack(repo, tmp_path / "found", monkeypatch)
    assert sha256(tmp_path / "found" / "netlist.spice") == sha256(reference)
    assert found["check"]["status"] == "pass"

    shutil.copy(reference, repo / "ref.cir")
    commit(repo, "copy")
    given = pack(repo, tmp_path / "given", monkeypatch, netlist="ref.cir")
    assert sha256(tmp_path / "given" / "netlist.cir") == sha256(reference)
    assert given["check"]["status"] == "pass"

    # A reference the checkout cannot resolve needs --netlist.
    edit_json(
        repo / EXAMPLE / "lvs.json",
        lambda report: report.update(reference={"path": "s.spice", "scope": "home"}),
    )
    _refused(repo, tmp_path, monkeypatch, "pass --netlist")
    edit_json(repo / EXAMPLE / "lvs.json", lambda report: report.pop("reference"))
    _refused(repo, tmp_path, monkeypatch, "pass --netlist")
    edit_json(
        repo / EXAMPLE / "lvs.json",
        lambda report: report.update(reference=str(EXAMPLE / "schematic.spice")),
    )
    plain = pack(repo, tmp_path / "plain", monkeypatch)
    assert sha256(tmp_path / "plain" / "netlist.spice") == sha256(reference)
    assert plain["source"]["dirty"] is True


def test_a_block_without_lvs_evidence_packs_without_a_netlist(
    repo, tmp_path, monkeypatch
):
    edit_json(repo / EXAMPLE / "manifest.json", lambda m: m["evidence"].pop("4"))
    commit(repo, "no lvs")
    out = tmp_path / "pkg"

    report = pack(repo, out, monkeypatch, extract_reports=())

    assert report["check"]["status"] == "pass" and report["t1_met_count"] == 1
    provenance = json.loads((out / "provenance.json").read_text())
    assert provenance["netlist"] is None
    assert not list(out.glob("netlist*")) and not (out / "lvs.json").exists()


def test_a_gzip_compressed_report_keeps_its_suffix(repo, tmp_path, monkeypatch):
    report = repo / EXAMPLE / "drc.json"
    (repo / EXAMPLE / "drc.json.gz").write_bytes(gzip.compress(report.read_bytes()))
    edit_json(
        repo / EXAMPLE / "manifest.json",
        lambda m: m["evidence"]["3"].update(file=str(EXAMPLE / "drc.json.gz")),
    )
    commit(repo, "compressed report")
    out = tmp_path / "pkg"

    packed = pack(repo, out, monkeypatch)

    assert (out / "drc.json.gz").read_bytes() == (
        repo / EXAMPLE / "drc.json.gz"
    ).read_bytes()
    assert packed["check"]["status"] == "pass"


def test_the_source_commit_comes_from_git_or_is_declared(repo, tmp_path, monkeypatch):
    head = git(repo, "rev-parse", "HEAD")
    assert pack(repo, tmp_path / "a", monkeypatch)["source"] == {
        "commit": head,
        "origin": "git",
        "dirty": False,
        "untracked_inputs": [],
    }
    assert (
        pack(repo, tmp_path / "b", monkeypatch, source_commit=head)["source"]["origin"]
        == "git"
    )
    _refused(
        repo,
        tmp_path,
        monkeypatch,
        "is not the checkout's HEAD",
        source_commit="f" * 40,
    )
    _refused(
        repo, tmp_path, monkeypatch, "must be a full commit id", source_commit="abc"
    )
    _refused(repo, tmp_path, monkeypatch, "is not a directory", repo_root="absent")

    # A tree that is not a git checkout needs the commit named, and a package
    # built from it is a pre-release whatever the block's grade.
    export = tmp_path / "export"
    shutil.copytree(repo, export, ignore=shutil.ignore_patterns(".git"))
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    _refused(export, tmp_path, monkeypatch, "pass --source-commit", repo_root=".")
    declared = pack(
        export, tmp_path / "c", monkeypatch, repo_root=".", source_commit=head
    )
    assert declared["source"] == {
        "commit": head,
        "origin": "declared",
        "dirty": None,
        "untracked_inputs": None,
    }
    assert declared["release_status"] == "prerelease"
    assert declared["check"]["status"] == "pass"
    notes = (tmp_path / "c" / "RELEASE_NOTES.md").read_text()
    assert "(declared; the files were not read from a git checkout)" in notes


def test_release_status_needs_a_tier_and_a_committed_source():
    committed = {"origin": "git", "dirty": False, "untracked_inputs": []}
    rows = [{"tier": "T1", "id": item, "status": "met"} for item in (2, 3, 4)]
    passed = {"tier": "T1", "items": rows}
    assert release_status(passed, committed) == "release"
    assert release_status({"tier": "T1"}, committed) == "prerelease"
    assert release_status({**passed, "tier": None}, committed) == "prerelease"
    assert release_status(None, committed) == "prerelease"
    for change in (
        {"dirty": True},
        {"dirty": None},
        {"origin": "declared"},
        {"untracked_inputs": ["x"]},
    ):
        assert release_status(passed, {**committed, **change}) == "prerelease"
    assert release_status(passed, None) == "prerelease"
    for counts in (
        {"t1_item_count": 4},
        {"t1_met_count": 2},
        {"t1_not_applicable_count": 1},
    ):
        assert release_status({**passed, **counts}, committed) == "prerelease"
    rows[1]["status"] = "not_applicable"  # Cannot waive DRC.
    assert release_status(passed, committed) == "prerelease"
    rows[1]["status"] = "met_by_composition"
    assert release_status(passed, committed) == "prerelease"


def test_checksum_files_are_parsed_strictly():
    digest = "0" * 64
    assert parse_checksums(f"{digest}  a.json\n".encode()) == {"a.json": digest}
    for text in (
        f"{digest} a.json\n",
        f"{digest}  dir/a.json\n",
        f"{digest}  ..\n",
        f"{digest}  a.json\n{digest}  a.json\n",
        f"{digest.upper().replace('0', 'A')}  a.json\n",
    ):
        with pytest.raises(ReleaseError, match=f"{CHECKSUMS} line"):
            parse_checksums(text.encode())
    with pytest.raises(ReleaseError, match="not UTF-8"):
        parse_checksums(b"\xff\xfe")


def test_byte_helpers_refuse_what_they_cannot_read(tmp_path):
    assert bare_hex("sha256:" + "A" * 64) == "a" * 64
    assert bare_hex("a" * 64) == "a" * 64
    assert bare_hex("sha256:short") is None and bare_hex(None) is None
    with pytest.raises(ReleaseError, match="could not read thing"):
        read_bytes(str(tmp_path / "absent"), "thing")
    with pytest.raises(ReleaseError, match="not a readable gzip stream"):
        gunzip(b"\x1f\x8bnot really", "thing")
    assert load_json_bytes(gzip.compress(b'{"a": 1}'), "thing") == {"a": 1}
    with pytest.raises(ReleaseError, match="is not valid JSON"):
        load_json_bytes(b"\xff", "thing")


def test_citations_are_read_through_parts_and_members():
    citation = {
        "file": "a.json",
        "kind": "erc",
        "parts": [
            {"file": "a.json", "kind": "erc"},
            {"file": "b.json", "kind": "lvs"},
            "not an entry",
        ],
        "members": [{"file": "c.json", "kind": "lvs"}, {"command": "klt lvs"}],
    }
    assert cited_files(citation, None) == ["a.json", "b.json", "c.json"]
    assert cited_files(citation, "lvs") == ["b.json", "c.json"]
    assert cited_files(None, "lvs") == [] and cited_files({"parts": 3}, None) == []
