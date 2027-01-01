"""Every report the grader used is packaged, bound and named in the notes
(issue #12407): each member of a list, the report behind a failed check and
one refused for a stale pin -- not only the first passing one. The reports
here are written by ``klt drc`` and ``klt lvs`` and graded by ``klt signoff``.
"""

from __future__ import annotations

import json
import os

import klayout.db as kdb
import pytest

from helpers.block_release_fixture import (
    EXAMPLE,
    build_block_repo,
    cite,
    commit,
    edit_json,
    pack,
    sha256,
)
from klayout_tools.drc import run_drc
from klayout_tools.lvs import run_lvs
from klayout_tools.release_citations import row_citations
from klayout_tools.release_package import NOTES

OTHER = "another.gds"


@pytest.fixture
def repo(tmp_path):
    return build_block_repo(tmp_path / "repo")


def _codes(report: dict) -> list[str]:
    return sorted({failure["code"] for failure in report["check"]["failures"]})


def _draw(repo, name: str, layer: tuple[int, int], width: int) -> None:
    """The example layout plus one box on ``layer``, as another stream."""
    layout = kdb.Layout()
    layout.read(str(repo / EXAMPLE / "block.gds"))
    layout.top_cell().shapes(layout.layer(*layer)).insert(
        kdb.Box(50000, 50000, 50000 + width, 60000)
    )
    layout.write(str(repo / EXAMPLE / name))


def _drc(repo, monkeypatch, layout: str, report: str) -> dict:
    monkeypatch.chdir(repo)
    result = run_drc(str(EXAMPLE / layout), "sky130")
    (repo / EXAMPLE / report).write_text(json.dumps(result))
    return result


def _lvs(repo, monkeypatch) -> dict:
    """Re-run the example's ``klt lvs`` request and commit the report."""
    monkeypatch.chdir(repo)
    result = run_lvs(str(EXAMPLE / "lvs.request.json"))
    (repo / EXAMPLE / "lvs.json").write_text(json.dumps(result))
    commit(repo, "lvs")
    return result


@pytest.mark.parametrize("first", ["drc.json", "another-drc.json"])
def test_every_member_of_a_passing_list_is_packaged_and_bound(
    repo, tmp_path, monkeypatch, first
):
    _draw(repo, OTHER, (250, 0), 1000)
    assert _drc(repo, monkeypatch, OTHER, "another-drc.json")["status"] == "clean"
    names = ["drc.json", "another-drc.json"]
    cite(repo, 3, first, *(name for name in names if name != first))
    out = tmp_path / "pkg"

    report = pack(repo, out, monkeypatch)

    row = json.loads((out / "signoff-report.json").read_text())["items"][2]
    assert row["status"] == "met" and len(row["citations"]) == 2
    assert (out / "drc.json").is_file() and (out / "drc-2.json").is_file()
    assert _codes(report) == ["layout_evidence_mismatch"]
    notes = (out / NOTES).read_text()
    assert all(f"`{EXAMPLE / name}`, status `clean`" in notes for name in names)


@pytest.mark.parametrize("own_stream", [True, False])
def test_a_failed_drc_report_is_packaged_and_bound(
    repo, tmp_path, monkeypatch, own_stream
):
    _draw(repo, OTHER, (68, 20), 10)
    assert _drc(repo, monkeypatch, OTHER, "bad.json")["status"] == "violations"
    cite(repo, 3, "bad.json")
    out = tmp_path / "pkg"

    layout = OTHER if own_stream else "block.gds"
    report = pack(
        repo,
        out,
        monkeypatch,
        layout=str(EXAMPLE / layout),
        extract_reports=(str(EXAMPLE / "extract.json"),),
    )

    assert report["release_status"] == "prerelease"
    assert (out / "drc.json").read_bytes() == (repo / EXAMPLE / "bad.json").read_bytes()
    # A failing verdict is no obstacle: only evidence for another stream is.
    about_drc = [f for f in report["check"]["failures"] if f["file"] == "drc.json"]
    assert [f["code"] for f in about_drc] == (
        [] if own_stream else ["layout_evidence_mismatch"]
    )
    assert f"`{EXAMPLE / 'bad.json'}`, status `violations`" in (out / NOTES).read_text()


def test_a_list_with_one_failed_member_packages_the_others_too(
    repo, tmp_path, monkeypatch
):
    _draw(repo, OTHER, (68, 20), 10)
    _drc(repo, monkeypatch, OTHER, "bad.json")
    cite(repo, 3, "drc.json", "bad.json")
    out = tmp_path / "pkg"

    report = pack(repo, out, monkeypatch)

    row = json.loads((out / "signoff-report.json").read_text())["items"][2]
    assert row["status"] == "unmet" and row["citation"] is None
    packaged = {(out / name).read_bytes() for name in ("drc.json", "drc-2.json")}
    assert packaged == {
        (repo / EXAMPLE / name).read_bytes() for name in ("drc.json", "bad.json")
    }
    assert _codes(report) == ["layout_evidence_mismatch"]


def test_a_failed_lvs_report_is_packaged_with_its_reference(
    repo, tmp_path, monkeypatch
):
    schematic = repo / EXAMPLE / "schematic.spice"
    schematic.write_text(schematic.read_text().replace("W=4U", "W=8U", 1))
    assert _lvs(repo, monkeypatch)["status"] == "mismatch"
    out = tmp_path / "pkg"

    report = pack(repo, out, monkeypatch)

    assert report["check"]["status"] == "pass"
    assert report["release_status"] == "prerelease"
    assert sha256(out / "netlist.spice") == sha256(schematic)
    assert json.loads((out / "lvs.json").read_text())["status"] == "mismatch"


def test_a_report_refused_for_a_stale_pin_is_still_packaged(
    repo, tmp_path, monkeypatch
):
    edit_json(
        repo / EXAMPLE / "manifest.json",
        lambda m: m["evidence"]["3"].update(content_hash="sha256:" + "7" * 64),
    )
    commit(repo, "stale pin")
    out = tmp_path / "pkg"

    report = pack(repo, out, monkeypatch)

    assert report["check"]["status"] == "pass" and (out / "drc.json").is_file()
    assert "not credited (`stale_evidence`)" in (out / NOTES).read_text()


def test_evidence_no_report_was_read_from_does_not_stop_a_prerelease(
    repo, tmp_path, monkeypatch
):
    cite(repo, 3, "absent.json")
    out = tmp_path / "pkg"

    report = pack(repo, out, monkeypatch)

    assert report["check"]["status"] == "pass" and not (out / "drc.json").exists()
    assert "No DRC report is cited" in (out / NOTES).read_text()


def test_a_command_backed_member_of_a_list_is_unverifiable(repo, tmp_path, monkeypatch):
    path = str(EXAMPLE / "drc.json")
    edit_json(
        repo / EXAMPLE / "manifest.json",
        lambda m: m["evidence"].update({"3": [path, {"command": ["cat", path]}]}),
    )
    commit(repo, "command")

    report = pack(repo, tmp_path / "pkg", monkeypatch)

    assert _codes(report) == ["binding_unverifiable"]
    assert len(report["check"]["failures"]) == 1


@pytest.mark.parametrize("recorded", [True, False])
def test_an_lvs_reference_that_includes_another_file_is_unverifiable(
    repo, tmp_path, monkeypatch, recorded
):
    """The report pins both files; the package could carry only the one that
    holds no circuit."""
    example = repo / EXAMPLE
    os.replace(example / "schematic.spice", example / "devices.spice")
    (example / "schematic.spice").write_text('* top\n.include "devices.spice"\n')
    lvs = _lvs(repo, monkeypatch)
    assert lvs["status"] == "match"
    assert len(lvs["environment"]["reference_netlist_closure"]) == 2
    if not recorded:  # a report written before klt lvs recorded the closure
        edit_json(
            example / "lvs.json",
            lambda report: report["environment"].pop("reference_netlist_closure"),
        )
        commit(repo, "older report")

    report = pack(repo, tmp_path / "pkg", monkeypatch)

    assert _codes(report) == ["binding_unverifiable"]
    message = report["check"]["failures"][0]["message"]
    assert "one file does not hold the whole reference netlist" in message
    assert ("devices.spice" in message) is recorded


def test_citations_are_read_through_parts_members_and_partitions():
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

    def files(row, manifest=None, kind=None):
        return [c["file"] for c in row_citations(row, manifest or {}, kind)]

    row = {"id": 4, "status": "met", "citation": citation}
    assert files(row) == ["a.json", "b.json", "c.json", None]
    assert files(row, kind="lvs") == ["b.json", "c.json"]
    assert files({"id": 4}) == [] and files({"citation": {"parts": 3}}) == []

    manifest = {"kind": "mixed-signal", "evidence": {"4": "x", "4.digital": "y"}}
    digital = {"id": 4, "partition": "digital", "reason": "stale_evidence"}
    assert files(digital, manifest, "lvs") == ["y"]
    assert files({**digital, "partition": "analog"}, manifest, "lvs") == ["x"]
    assert files({**digital, "reason": "wrong_kind"}, manifest, "lvs") == []
    # An unmet item 2 claims nothing about the stream.
    assert files({"id": 2, "status": "unmet", "citation": citation}) == []
