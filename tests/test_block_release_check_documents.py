"""``klt release check`` on documents that are malformed or disagree about what
the package holds (issue #12407). A mistyped field is a coded failure, never a
traceback, and a file removed or swapped is found from the other documents
after ``SHA256SUMS`` is recomputed.
"""

from __future__ import annotations

import gzip
import json
from pathlib import Path

import pytest

from helpers.block_release_fixture import (
    build_block_repo,
    drop_files,
    edit_json,
    pack,
    rewrite_checksums,
)
from klayout_tools.cli import main
from klayout_tools.release_check import check_package


@pytest.fixture
def package(tmp_path, monkeypatch):
    repo = build_block_repo(tmp_path / "repo")
    out = tmp_path / "pkg"
    assert pack(repo, out, monkeypatch)["check"]["status"] == "pass"
    return out


def _codes(report: dict) -> list[str]:
    return sorted({failure["code"] for failure in report["failures"]})


@pytest.mark.parametrize(
    ("path", "value"),
    [
        ("layout.source", "layout.gds.gz"),
        ("layout.source.content_hash", None),
        ("layout.top_cell", ["current_mirror"]),
        ("pdk.name", ["sky130A"]),
        ("source", "abc"),
        ("netlist", "netlist.spice"),
        ("evidence", [7]),
        ("files", [{"file": ["drc.json"], "role": "drc_report"}]),
    ],
)
def test_a_mistyped_provenance_field_is_a_coded_failure(package, capsys, path, value):
    def change(provenance):
        *parents, last = path.split(".")
        for key in parents:
            provenance = provenance[key]
        provenance[last] = value

    edit_json(package / "provenance.json", change)
    rewrite_checksums(package)

    assert main(["release", "check", str(package), "--format", "json"]) == 3
    report = json.loads(capsys.readouterr().out)
    assert _codes(report) == ["provenance_invalid"]
    assert path in report["failures"][0]["message"]


def test_a_mistyped_field_anywhere_is_reported_not_raised(package, monkeypatch):
    """Every field near the top of every document, replaced by other types."""
    monkeypatch.setattr(
        "klayout_tools.release_check.compare_flattened",
        lambda *args, **kwargs: {"equivalent": True},
    )

    def paths(node, prefix=()):
        items = (
            node.items()
            if isinstance(node, dict)
            else enumerate(node[:3])
            if isinstance(node, list)
            else ()
        )
        for key, child in items:
            yield (*prefix, key)
            if len(prefix) < 2:
                yield from paths(child, (*prefix, key))

    for name in ("provenance.json", "signoff-report.json", "drc.json", "lvs.json"):
        original = (package / name).read_text()
        for path in paths(json.loads(original)):
            for value in (None, "text", ["text"], {"key": 1}):
                document = json.loads(original)
                node = document
                for key in path[:-1]:
                    node = node[key]
                node[path[-1]] = value
                (package / name).write_text(json.dumps(document))
                assert check_package(str(package))["status"] in ("pass", "fail")
        (package / name).write_text(original)


def test_each_stream_must_be_in_the_format_its_name_promises(package):
    """KLayout reads GDSII from ``layout.oas`` without complaint, so equal
    geometry does not show that the package holds an OASIS file."""
    gds = gzip.decompress((package / "layout.gds.gz").read_bytes())
    oasis = (package / "layout.oas").read_bytes()
    (package / "layout.oas").write_bytes(gds)
    rewrite_checksums(package)
    report = check_package(str(package))
    assert _codes(report) == ["layout_format_mismatch"]
    assert report["failures"][0]["file"] == "layout.oas"

    (package / "layout.oas").write_bytes(oasis)
    (package / "layout.gds.gz").write_bytes(gds)
    rewrite_checksums(package)
    assert "layout_format_mismatch" in _codes(check_package(str(package)))


def test_a_prerelease_without_its_checklist_and_evidence_is_caught(package):
    removed = ("drc.json", "lvs.json", "extract.json", "netlist.spice")
    edit_json(package / "signoff-report.json", lambda report: report.pop("items"))
    for name in removed:
        (package / name).unlink()
    rewrite_checksums(package)

    report = check_package(str(package))
    assert {"binding_unverifiable", "document_invalid", "file_missing"} <= set(
        _codes(report)
    )
    missing = {f["file"] for f in report["failures"] if f["code"] == "file_missing"}
    assert missing == set(removed)

    # Editing the provenance to match still leaves no checklist.
    for name in removed:
        (package / name).write_text("")
    drop_files(package, *removed)
    report = check_package(str(package))
    assert _codes(report) == ["binding_unverifiable", "document_invalid"]


def test_counts_that_do_not_match_the_checklist_are_caught(package):
    edit_json(package / "signoff-report.json", lambda r: r.update(t1_met_count=10))
    rewrite_checksums(package)
    report = check_package(str(package))
    assert _codes(report) == ["document_invalid"]
    files = [failure["file"] for failure in report["failures"]]
    assert files == ["signoff-report.json", "provenance.json"]


def test_files_the_provenance_does_not_account_for_are_caught(package):
    def drop_entry(name):
        return lambda p: p.update(files=[e for e in p["files"] if e["file"] != name])

    (package / "notes.txt").write_text("not part of the release\n")
    edit_json(package / "provenance.json", drop_entry("extract.json"))
    rewrite_checksums(package)
    report = check_package(str(package))
    assert _codes(report) == ["inventory_mismatch"]
    assert {f["file"] for f in report["failures"]} == {
        "notes.txt",
        "extract.json",
        "provenance.json",
    }


def test_a_packaged_report_the_signoff_does_not_cite_is_caught(package):
    edit_json(
        package / "provenance.json",
        lambda p: p["evidence"].append(
            {"role": "lvs_report", "file": "lvs.json", "cited_as": "other.json"}
        ),
    )
    rewrite_checksums(package)
    report = check_package(str(package))
    assert _codes(report) == ["inventory_mismatch"]
    assert "'other.json'" in report["failures"][0]["message"]

    edit_json(
        package / "provenance.json",
        lambda p: p["evidence"][-1].update(cited_as=p["evidence"][1]["cited_as"]),
    )
    rewrite_checksums(package)
    report = check_package(str(package))
    assert _codes(report) == ["inventory_mismatch"]
    assert "packages both lvs.json and lvs.json" in report["failures"][0]["message"]


def test_a_netlist_digest_that_is_not_the_files_is_caught(package):
    edit_json(
        package / "provenance.json",
        lambda p: p["netlist"].update(content_hash="sha256:" + "4" * 64),
    )
    rewrite_checksums(package)
    assert _codes(check_package(str(package))) == ["netlist_evidence_mismatch"]


def test_an_unreadable_netlist_is_a_finding(package, monkeypatch, capsys):
    # chmod alone would not exercise the error on a privileged runner.
    original = open

    def deny_netlist(path, *args, **kwargs):
        if Path(path) == package / "netlist.spice":
            raise PermissionError("netlist is unreadable")
        return original(path, *args, **kwargs)

    monkeypatch.setattr("builtins.open", deny_netlist)
    assert main(["release", "check", str(package), "--format", "json"]) == 3
    report = json.loads(capsys.readouterr().out)
    assert "hash_mismatch" in _codes(report)
    assert any(f["file"] == "netlist.spice" for f in report["failures"])
