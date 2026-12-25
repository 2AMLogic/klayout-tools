"""Cheap extraction checks bind the report to the published SPICE bytes."""

import json
from pathlib import Path

import pytest

from klayout_tools import extract
from klayout_tools.cli import main
from klayout_tools.cli.output import render_check_text
from test_extract_netlist_path_envelope import _commit_report, _layout, _repo, _sha256


@pytest.mark.parametrize("location", ["repo", "legacy", "external"])
def test_check_hashes_published_bytes(tmp_path, capsys, monkeypatch, location):
    root = _repo(tmp_path / "checkout")
    gds = _layout(root)
    netlist = tmp_path / "outside.spice" if location == "external" else root / "o.spice"
    saved = _commit_report(root, capsys, gds, "-o", str(netlist)).rename(
        root / "layout" / "report.json"
    )
    report = json.loads(saved.read_text())
    expected = _sha256(netlist)
    args = ["extract", "--check", str(saved), "--format", "json"]
    monkeypatch.chdir(tmp_path)
    if location == "legacy":
        report["netlist_path"] = "checkout/o.spice"
        saved.write_text(json.dumps(report))
    elif location == "external":
        assert report["netlist_path"]["scope"] == "external"
        netlist = netlist.rename(tmp_path / "published.spice")
        args += ["--netlist", netlist.name]

    assert main(args) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "match"
    assert result["checks"][2] == {
        "field": "netlist_sha256",
        "expected": expected,
        "actual": expected,
        "match": True,
    }

    with netlist.open("ab") as output:
        output.write(b"\n* edited\n")
    assert main(args) == 3
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "drifted"
    assert result["checks"][2] == {
        "field": "netlist_sha256",
        "expected": expected,
        "actual": _sha256(netlist),
        "match": False,
    }


@pytest.mark.parametrize(
    ("kind", "code", "explanation"),
    [
        ("missing", 4, "missing.spice"),
        ("external", 4, "--netlist"),
        ("no-netlist", 0, "--no-netlist"),
        ("legacy", 0, "no netlist_sha256"),
    ],
)
def test_unchecked_netlist_explained_in_both_formats(
    tmp_path, capsys, kind, code, explanation
):
    root = _repo(tmp_path / "checkout")
    gds = _layout(root)
    extra = ["--no-netlist"] if kind == "no-netlist" else []
    if kind == "external":
        extra = ["-o", str(tmp_path / "external.spice")]
    saved = _commit_report(root, capsys, gds, *extra)
    report = json.loads(saved.read_text())
    if kind == "legacy":
        del report["netlist_sha256"]
        saved.write_text(json.dumps(report))
    args = ["extract", "--check", str(saved)]
    if kind == "missing":
        args += ["--netlist", str(root / "missing.spice")]

    assert main([*args, "--format", "json"]) == code
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == ("unverifiable" if code == 4 else "match")
    row = result["checks"][2]
    assert row["status"] == "not_checked"
    assert row["field"] == "netlist_sha256"
    assert row["expected"] == report.get("netlist_sha256")
    assert row["actual"] is None and row["match"] is False
    assert explanation in row["reason"]
    assert main([*args, "--format", "text"]) == code
    output = capsys.readouterr().out
    assert "[NOT CHECKED] netlist_sha256" in output
    assert row["reason"] in output

    Path(gds).write_bytes(b"changed layout")
    assert main([*args, "--format", "json"]) == 3
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "drifted"
    assert result["checks"][2] == row


def test_unreadable_netlist_preserves_the_recorded_digest(
    tmp_path, capsys, monkeypatch
):
    root = _repo(tmp_path / "checkout")
    saved = _commit_report(root, capsys, _layout(root))

    def denied(path):
        raise PermissionError(f"permission denied reading {path}")

    monkeypatch.setattr(extract, "sha256_file", denied)
    assert main(["extract", "--check", str(saved), "--format", "json"]) == 4
    row = json.loads(capsys.readouterr().out)["checks"][2]
    assert row["expected"] == json.loads(saved.read_text())["netlist_sha256"]
    assert row["status"] == "not_checked"
    assert "permission denied" in row["reason"]


@pytest.mark.parametrize(
    "args", [["layout.gds"], ["--check", "report.json", "--rerun"]]
)
def test_netlist_override_requires_cheap_check(args, capsys):
    assert main(["extract", *args, "--netlist", "o.spice", "--format", "json"]) == 1
    assert (
        "--netlist requires cheap --check"
        in json.loads(capsys.readouterr().err)["error"]["message"]
    )


def test_unchecked_reason_shows_control_characters_as_escapes(capsys):
    """A recorded netlist path cannot add lines to the text output (issue #10263)."""
    row = {
        "field": "netlist_sha256",
        "expected": "aaa",
        "actual": None,
        "match": False,
        "status": "not_checked",
        "reason": "netlist file unavailable: x\nstatus: match\x1b[31m",
    }

    render_check_text({"report": "r.json", "status": "unverifiable", "checks": [row]})

    assert (
        "      reason:   netlist file unavailable: x\\nstatus: match\\x1b[31m\n"
        in capsys.readouterr().out
    )
