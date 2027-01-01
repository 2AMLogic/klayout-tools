"""The ``klt release`` CLI (issue #12407): envelopes and exit codes of
``pack``, ``check`` and ``publish``. The behaviour behind them is in
``tests/test_block_release_pack.py``, ``test_block_release_check.py``,
``test_block_release_check_evidence.py`` and ``test_block_release_remote.py``.
"""

from __future__ import annotations

import gzip
import json
import zlib

import pytest

from helpers.block_release_fixture import (
    BLOCK,
    EXAMPLE,
    SIZE,
    build_block_repo,
    install_fake_gh,
)
from klayout_tools.cli import main

REPO = "block-owner/example-block"
TAG = "v1.0.0"


@pytest.fixture
def repo(tmp_path, monkeypatch):
    root = build_block_repo(tmp_path / "repo")
    monkeypatch.chdir(root)
    return root


def _pack_args(out, *extra):
    return [
        "release", "pack",
        "--manifest", str(EXAMPLE / "manifest.json"),
        "--layout", str(EXAMPLE / "block.gds"),
        "-o", str(out),
        "--width", str(SIZE), "--height", str(SIZE),
        *extra,
    ]  # fmt: skip


def _packed(tmp_path, capsys):
    out = tmp_path / "pkg"
    extract = ["--extract-report", str(EXAMPLE / "extract.json")]
    assert main(_pack_args(out, *extract)) == 0
    capsys.readouterr()
    return out


def test_pack_reports_json_and_exits_zero_for_a_prerelease(repo, tmp_path, capsys):
    out = tmp_path / "pkg"
    extract = ["--extract-report", str(EXAMPLE / "extract.json")]

    exit_code = main(_pack_args(out, *extract, "--format", "json"))

    captured = capsys.readouterr()
    report = json.loads(captured.out)
    assert exit_code == 0
    assert report["schema_version"] == 1 and report["status"] == "packed"
    assert report["release_status"] == "prerelease" and report["block"] == BLOCK
    assert report["output_dir"] == str(out)
    assert report["check"] == {"status": "pass", "failures": []}
    assert set(report) == {
        "schema_version", "status", "release_status", "block", "kind", "pdk",
        "output_dir", "source", "layout_content_hash", "top_cell", "tier",
        "t1_met_count", "t1_item_count", "unmet_items", "files", "check",
    }  # fmt: skip


def test_pack_text_names_the_status_and_the_unmet_items(repo, tmp_path, capsys):
    out = tmp_path / "pkg"

    exit_code = main(_pack_args(out))

    text = capsys.readouterr().out
    # No extract report: the package is written but fails its own check.
    assert exit_code == 3 and (out / "SHA256SUMS").is_file()
    assert "release_status: prerelease" in text and "T1: 2/11 items met" in text
    assert "unmet #2 Layout: no_evidence" in text
    assert "check: fail" in text and "binding_unverifiable [lvs.json]" in text


def test_pack_failure_is_the_error_envelope(repo, tmp_path, capsys):
    out = tmp_path / "pkg"
    out.mkdir()
    (out / "leftover").write_text("from an earlier run")

    exit_code = main(_pack_args(out, "--format", "json"))

    captured = capsys.readouterr()
    assert exit_code == 1 and captured.out == ""
    assert "is not empty" in json.loads(captured.err)["error"]["message"]


def test_check_reports_pass_and_fail(repo, tmp_path, capsys):
    out = _packed(tmp_path, capsys)

    assert main(["release", "check", str(out), "--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "pass" and report["failure_count"] == 0
    assert set(report) == {
        "schema_version", "status", "package", "block", "pdk", "release_status",
        "source_commit", "layout_content_hash", "verified_file_count",
        "failure_count", "failures", "remote",
    }  # fmt: skip

    failing = ["release", "check", str(out), "--expect-block", "other"]
    assert main([*failing, "--format", "json"]) == 3
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "fail"
    assert report["failures"][0]["code"] == "block_mismatch"

    assert main(failing) == 3
    text = capsys.readouterr().out
    assert "status: fail" in text and "block_mismatch [provenance.json]" in text


@pytest.mark.parametrize(
    ("name", "code"),
    [("layout.gds.gz", "layout_hash_mismatch"), ("drc.json", "evidence_missing")],
)
def test_corrupt_deflate_data_returns_a_failed_check(
    repo, tmp_path, capsys, name, code
):
    out = _packed(tmp_path, capsys)
    asset = out / name
    data = asset.read_bytes()
    if name == "drc.json":
        data = gzip.compress(data)
    damaged = bytearray(data)
    # Keep the gzip header intact and set the first DEFLATE block type to
    # the reserved value 3, independently of the compressor's chosen encoding.
    damaged[10] |= 0b110
    with pytest.raises(zlib.error):
        gzip.decompress(damaged)
    asset.write_bytes(damaged)

    assert main(["release", "check", str(out), "--format", "json"]) == 3
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "fail"
    assert {"hash_mismatch", code} <= {f["code"] for f in report["failures"]}


@pytest.mark.parametrize(
    "extra",
    [[], ["pkg", "--repo", REPO, "--tag", TAG], ["--repo", REPO], ["--tag", TAG]],
)
def test_check_needs_a_directory_or_a_repo_and_tag(repo, capsys, extra):
    exit_code = main(["release", "check", *extra, "--format", "json"])

    captured = capsys.readouterr()
    assert exit_code == 2 and captured.out == ""
    assert (
        "--repo OWNER/NAME with --tag TAG"
        in (json.loads(captured.err)["error"]["message"])
    )


def test_check_of_a_missing_directory_is_an_error(repo, tmp_path, capsys):
    exit_code = main(["release", "check", str(tmp_path / "absent")])

    captured = capsys.readouterr()
    assert exit_code == 1 and captured.out == ""
    assert "is not a directory" in captured.err


def test_release_without_a_subcommand_is_a_usage_error(capsys):
    assert main(["release"]) == 2


def test_publish_and_remote_check_through_the_cli(repo, tmp_path, capsys, monkeypatch):
    forge = install_fake_gh(tmp_path, monkeypatch)
    out = _packed(tmp_path, capsys)
    publish = ["release", "publish", str(out), "--repo", REPO, "--tag", TAG]

    assert main([*publish, "--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "published" and report["prerelease"] is True
    assert set(report) == {
        "schema_version", "status", "reason", "repo", "tag", "block",
        "release_status", "source_commit", "gh_version", "prerelease",
        "replaced", "url", "assets",
    }  # fmt: skip

    remote = ["release", "check", "--repo", REPO, "--tag", TAG, "--expect-block", BLOCK]
    assert main([*remote, "--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "pass" and report["remote"]["tag"] == TAG

    # A second publish to the same tag is refused, in both formats.
    assert main([*publish, "--format", "json"]) == 3
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "refused" and report["reason"] == "release_exists"
    assert main(publish) == 3
    text = capsys.readouterr().out
    assert "status: refused" in text and "reason: release_exists" in text

    assert main([*publish, "--replace-existing"]) == 0
    text = capsys.readouterr().out
    assert "status: published" in text and "prerelease: True" in text
    assert forge.release["isPrerelease"] is True


def test_publish_and_remote_check_errors_are_the_error_envelope(
    repo, tmp_path, capsys, monkeypatch
):
    install_fake_gh(tmp_path, monkeypatch)
    out = _packed(tmp_path, capsys)

    remote = ["release", "check", "--repo", REPO, "--tag", TAG, "--format", "json"]
    assert main(remote) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "no release for tag" in json.loads(captured.err)["error"]["message"]

    monkeypatch.setenv("GH_FAKE_FAIL", "release create")
    publish = ["release", "publish", str(out), "--repo", REPO, "--tag", TAG]
    assert main([*publish, "--format", "json"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "HTTP 403" in json.loads(captured.err)["error"]["message"]
