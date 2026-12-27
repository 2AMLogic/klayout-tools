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
    ("kind", "code", "explanation", "override"),
    [
        ("missing", 4, "missing.spice", None),
        ("external", 4, "--netlist", None),
        ("no-netlist", 0, "--no-netlist", None),
        ("legacy", 0, "no netlist_sha256", None),
        # A file the caller named is never left compared against nothing (#10849).
        ("no-netlist", 4, "--no-netlist", "present"),
        ("no-netlist", 4, "--no-netlist", "absent"),
        ("legacy", 4, "no netlist_sha256", "present"),
        ("legacy", 4, "no netlist_sha256", "absent"),
    ],
)
def test_unchecked_netlist_explained_in_both_formats(
    tmp_path, capsys, kind, code, explanation, override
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
    named = None
    if override:
        named = root / "published.spice"
        if override == "present":
            named.write_text("* published netlist\n")
        args += ["--netlist", str(named)]

    assert main([*args, "--format", "json"]) == code
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == ("unverifiable" if code == 4 else "match")
    row = result["checks"][2]
    assert row["status"] == "not_checked"
    assert row["field"] == "netlist_sha256"
    assert row["expected"] == report.get("netlist_sha256")
    assert row["actual"] is None and row["match"] is False
    assert explanation in row["reason"]
    if named is not None:
        assert f"no recorded digest to compare {named} against" in row["reason"]
    assert main([*args, "--format", "text"]) == code
    output = capsys.readouterr().out
    assert "[NOT CHECKED] netlist_sha256" in output
    assert row["reason"] in output

    Path(gds).write_bytes(b"changed layout")
    assert main([*args, "--format", "json"]) == 3
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "drifted"
    assert result["checks"][2] == row


_INPUT_HINT = "supply the layout as the positional <file> beside --check"


@pytest.mark.parametrize("location", ["outside", "unplaced", "moved", "legacy"])
def test_unlocatable_input_says_to_pass_the_layout(
    tmp_path, capsys, monkeypatch, location
):
    """The input row names its override, as the netlist row does (issue #11243).

    ``outside``: the layout sits in no checkout, so ``file`` is ``external``.
    ``unplaced``: ``file`` is repo-scoped, but the report moved out of it.
    ``moved`` and ``legacy``: the layout moved after the report was written.
    """
    root = tmp_path / "checkout"
    if location == "outside":
        root.mkdir()
    else:
        _repo(root)
    gds = _layout(root)
    saved = _commit_report(root, capsys, gds)
    if location == "unplaced":
        saved = saved.rename(tmp_path / "report.json")
    report = json.loads(saved.read_text())
    assert report["file"]["scope"] == ("external" if location == "outside" else "repo")
    if location == "legacy":
        report["file"] = report["file"]["path"]
        saved.write_text(json.dumps(report))
    if location in ("moved", "legacy"):
        gds = str(Path(gds).rename(root / "relocated.gds"))
    recorded = report["provenance"]["input"]["content_hash"]
    monkeypatch.chdir(root if location == "legacy" else tmp_path)
    args = ["extract", "--check", str(saved)]

    assert main([*args, "--format", "json"]) == 4
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "unverifiable"
    row = result["checks"][0]
    assert row["field"] == "provenance.input.content_hash"
    assert row["status"] == "unverifiable"
    assert (row["expected"], row["actual"], row["match"]) == (recorded, None, False)
    assert _INPUT_HINT in row["reason"]
    assert main([*args, "--format", "text"]) == 4
    assert (
        "  [UNVERIFIABLE] provenance.input.content_hash\n"
        f"      reason:   {row['reason']}\n"
    ) in capsys.readouterr().out

    args.append(gds)
    if location in ("outside", "unplaced"):
        netlist = root / "layout" / "digital" / "block.spice"
        args += ["--netlist", str(netlist)]
    assert main([*args, "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["checks"][0] == {
        "field": "provenance.input.content_hash",
        "expected": recorded,
        "actual": recorded,
        "match": True,
    }
    assert main([*args, "--format", "text"]) == 0
    assert _INPUT_HINT not in capsys.readouterr().out


def test_locatable_or_unrecorded_input_carries_no_hint(tmp_path, capsys, monkeypatch):
    root = _repo(tmp_path / "checkout")
    gds = _layout(root)
    saved = _commit_report(root, capsys, gds)
    monkeypatch.chdir(tmp_path)
    args = ["extract", "--check", str(saved), "--format", "json"]

    assert main(args) == 0
    row = json.loads(capsys.readouterr().out)["checks"][0]
    assert row["match"] is True and "reason" not in row
    Path(gds).write_bytes(b"changed layout")
    assert main(args) == 3
    row = json.loads(capsys.readouterr().out)["checks"][0]
    assert row["match"] is False and "reason" not in row

    # A missing explicit input still counts as an override.
    result = extract.check_extract_report(str(saved), input_path="missing.gds")
    row = result["checks"][0]
    assert row["status"] == "unverifiable" and "reason" not in row

    # No recorded hash: no argument could complete the check, so no hint.
    report = json.loads(saved.read_text())
    del report["provenance"]["input"]["content_hash"]
    report["file"] = {"path": None, "scope": "external"}
    saved.write_text(json.dumps(report))
    assert main(args) == 3
    row = json.loads(capsys.readouterr().out)["checks"][0]
    assert row["match"] is False and "reason" not in row


def test_deck_drift_wins_over_an_uncompared_netlist_override(
    tmp_path, capsys, monkeypatch
):
    root = _repo(tmp_path / "checkout")
    saved = _commit_report(root, capsys, _layout(root), "--no-netlist")
    monkeypatch.setattr(extract, "deck_content_hash", lambda name: "sha256:" + "0" * 64)
    args = ["extract", "--check", str(saved), "--netlist", "published.spice"]

    assert main([*args, "--format", "json"]) == 3
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "drifted"
    assert result["checks"][1]["match"] is False
    assert main([*args, "--format", "text"]) == 3
    assert "status: drifted" in capsys.readouterr().out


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
