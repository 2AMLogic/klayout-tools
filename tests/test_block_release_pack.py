"""``klt release pack`` (issue #12407): what the package holds, that the
streams and renders are what they claim, that the notes say what the packaged
files say, and that the same commit packs to the same bytes. Fixtures are
described in ``tests/helpers/block_release_fixture.py``; the check side is in
``tests/test_block_release_check.py`` and
``tests/test_block_release_check_evidence.py``.
"""

from __future__ import annotations

import gzip
import json

import klayout.db as kdb
import pytest

from helpers.block_release_fixture import (
    BLOCK,
    EXAMPLE,
    TOP,
    WINDOW_EMPTY,
    WINDOW_FILL_CELL,
    WINDOW_FILL_DATATYPE,
    WINDOW_FUNCTIONAL,
    build_block_repo,
    build_fill_layout,
    commit,
    edit_json,
    git,
    grade_at_t1,
    ink,
    pack,
    sha256,
)
from klayout_tools.layout_diff_flat import flattened_report
from klayout_tools.release_notes import PRERELEASE_NOTICE
from klayout_tools.release_package import (
    CHECKSUMS,
    NOTES,
    REQUIRED_FILES,
    parse_checksums,
)

EVIDENCE_FILES = {"drc.json", "lvs.json", "extract.json", "netlist.spice"}


@pytest.fixture
def repo(tmp_path):
    return build_block_repo(tmp_path / "repo")


def _top_cells(path) -> list[str]:
    layout = kdb.Layout()
    layout.read(str(path))
    return [cell.name for cell in layout.top_cells()]


def test_pack_writes_every_file_and_checksums_cover_all_others(
    repo, tmp_path, monkeypatch
):
    out = tmp_path / "pkg"
    report = pack(repo, out, monkeypatch)

    names = {path.name for path in out.iterdir()}
    assert names == set(REQUIRED_FILES) | EVIDENCE_FILES
    listed = parse_checksums((out / CHECKSUMS).read_bytes())
    assert set(listed) == names - {CHECKSUMS}
    assert all(sha256(out / name) == digest for name, digest in listed.items())
    assert report["status"] == "packed" and report["check"]["status"] == "pass"
    assert {entry["file"]: entry["sha256"] for entry in report["files"]} == listed
    assert report["block"] == BLOCK and report["top_cell"] == TOP


def test_packaged_streams_open_with_the_top_cell_and_the_source_geometry(
    repo, tmp_path, monkeypatch
):
    out = tmp_path / "pkg"
    report = pack(repo, out, monkeypatch)
    source = repo / EXAMPLE / "block.gds"

    assert gzip.decompress((out / "layout.gds.gz").read_bytes()) == source.read_bytes()
    assert report["layout_content_hash"] == "sha256:" + sha256(source)
    for name in ("layout.gds.gz", "layout.oas"):
        assert _top_cells(out / name) == [TOP]
        compared = flattened_report(str(source), str(out / name), top=TOP, max_items=5)
        assert compared["equivalent"] is True and compared["layer_count"] > 0
    provenance = json.loads((out / "provenance.json").read_text())
    assert provenance["layout"]["source"] == {
        "file": "layout.gds.gz",
        "format": "gds",
        "packaged_encoding": "gzip",
        "content_hash": "sha256:" + sha256(source),
    }
    conversion = provenance["layout"]["conversions"][0]
    assert conversion["file"] == "layout.oas" and conversion["format"] == "oasis"
    assert conversion["from"] == "sha256:" + sha256(source)


def test_a_gzip_source_is_packaged_verbatim(repo, tmp_path, monkeypatch):
    source = repo / EXAMPLE / "block.gds"
    compressed = repo / EXAMPLE / "block.gds.gz"
    compressed.write_bytes(gzip.compress(source.read_bytes()))
    commit(repo, "compressed")
    out = tmp_path / "pkg"

    report = pack(repo, out, monkeypatch, layout=str(EXAMPLE / "block.gds.gz"))

    assert (out / "layout.gds.gz").read_bytes() == compressed.read_bytes()
    provenance = json.loads((out / "provenance.json").read_text())
    assert provenance["layout"]["source"]["packaged_encoding"] == "identity"
    # The cited reports hashed the plain stream, not this compressed file.
    assert report["layout_content_hash"] == "sha256:" + sha256(compressed)
    assert {f["code"] for f in report["check"]["failures"]} == {
        "layout_evidence_mismatch"
    }


def test_an_oasis_source_is_the_source_and_gds_the_conversion(
    repo, tmp_path, monkeypatch
):
    layout = kdb.Layout()
    layout.read(str(repo / EXAMPLE / "block.gds"))
    layout.write(str(repo / EXAMPLE / "block.oas"))
    commit(repo, "oasis")
    out = tmp_path / "pkg"

    pack(repo, out, monkeypatch, layout=str(EXAMPLE / "block.oas"))

    oasis = repo / EXAMPLE / "block.oas"
    assert (out / "layout.oas").read_bytes() == oasis.read_bytes()
    provenance = json.loads((out / "provenance.json").read_text())
    assert provenance["layout"]["source"]["file"] == "layout.oas"
    assert provenance["layout"]["conversions"][0]["file"] == "layout.gds.gz"
    assert _top_cells(out / "layout.gds.gz") == [TOP]
    compared = flattened_report(
        str(oasis), str(out / "layout.gds.gz"), top=TOP, max_items=5
    )
    assert compared["equivalent"] is True


@pytest.mark.parametrize(
    ("fill", "removed", "kept"),
    [
        ({"fill_cells": ("FILL_*",)}, WINDOW_FILL_CELL, WINDOW_FILL_DATATYPE),
        ({"fill_datatypes": (4,)}, WINDOW_FILL_DATATYPE, WINDOW_FILL_CELL),
    ],
)
def test_views_show_fill_only_where_it_was_not_removed(
    repo, tmp_path, monkeypatch, fill, removed, kept
):
    build_fill_layout(repo / "fill.gds")
    edit_json(repo / EXAMPLE / "manifest.json", lambda m: m.update(evidence={}))
    commit(repo, "fill")
    out = tmp_path / "pkg"

    pack(repo, out, monkeypatch, layout="fill.gds", extract_reports=(), **fill)

    full, no_fill = out / "render-full.png", out / "render-no-fill.png"
    assert "dummy fill removed" in (out / NOTES).read_text()
    # The full physical stream draws the functional geometry and both fills.
    assert ink(full, WINDOW_EMPTY) == 0
    for window in (WINDOW_FUNCTIONAL, WINDOW_FILL_CELL, WINDOW_FILL_DATATYPE):
        assert ink(full, window) > 0
    # Without the selected fill, that fill's place is empty and the rest stays.
    for view in (no_fill, out / "render-overview.png"):
        assert ink(view, WINDOW_EMPTY) == 0 and ink(view, removed) == 0
        assert ink(view, kept) == ink(full, kept)
        assert ink(view, WINDOW_FUNCTIONAL) == ink(full, WINDOW_FUNCTIONAL)
    provenance = json.loads((out / "provenance.json").read_text())
    views = {render["view"]: render for render in provenance["renders"]}
    assert views["full"]["exclude_cells"] == views["full"]["exclude_datatypes"] == []
    assert views["no_fill"]["exclude_cells"] == list(fill.get("fill_cells", ()))
    assert views["no_fill"]["exclude_datatypes"] == list(fill.get("fill_datatypes", ()))


@pytest.mark.parametrize(
    ("selectors", "description"),
    [
        ({}, "no fill selectors given"),
        ({"fill_cells": ("NO_SUCH_*",)}, "identical to full view"),
        ({"fill_datatypes": (65534,)}, "identical to full view"),
    ],
)
def test_identical_views_do_not_claim_fill_was_removed(
    repo, tmp_path, monkeypatch, selectors, description
):
    out = tmp_path / "pkg"
    pack(repo, out, monkeypatch, **selectors)
    assert sha256(out / "render-full.png") == sha256(out / "render-no-fill.png")
    notes = (out / NOTES).read_text()
    assert description in notes and "dummy fill removed" not in notes


def test_overview_uses_the_showcase_palette_when_a_deck_is_named(
    repo, tmp_path, monkeypatch
):
    plain, styled = tmp_path / "plain", tmp_path / "styled"
    pack(repo, plain, monkeypatch)
    pack(repo, styled, monkeypatch, render_pdk="sky130")

    assert sha256(plain / "render-overview.png") != sha256(
        styled / "render-overview.png"
    )
    assert sha256(plain / "render-full.png") == sha256(styled / "render-full.png")
    provenance = json.loads((styled / "provenance.json").read_text())
    overview = next(r for r in provenance["renders"] if r["view"] == "overview")
    assert (overview["preset"], overview["pdk"]) == ("showcase", "sky130")


def test_notes_match_signoff_results_coverage_and_asset_hashes(
    repo, tmp_path, monkeypatch
):
    out = tmp_path / "pkg"
    pack(repo, out, monkeypatch, asset_base_url="https://forge.example/dl/v1/")
    notes = (out / NOTES).read_text()
    signoff = json.loads((out / "signoff-report.json").read_text())
    rows = [row for row in signoff["items"] if row["tier"] == "T1"]

    met, unmet = notes.split("### Met")[1].split("### Not met")
    unmet = unmet.split("## Known DRC coverage gaps")[0]
    for row in rows:
        label = f"- #{row['id']} {row['title']}"
        if row["status"] == "met":
            assert label in met and label not in unmet
        else:
            assert f"{label} -- `{row['reason']}`" in unmet and label not in met
    assert (
        f"{signoff['t1_met_count']} of {signoff['t1_item_count']} T1 items met" in notes
    )

    coverage = next(row for row in rows if row["id"] == 3)["citation"]["coverage"]
    section = notes.split("## Known DRC coverage gaps")[1].split("## Files")[0]
    assert coverage["rules_skipped"] and coverage["deck_scope"]
    for field, entries in coverage.items():
        assert f"`{field}`" in section
        assert all(f"`{entry}`" in section for entry in entries)
    assert f"`rules_skipped` ({len(coverage['rules_skipped'])})" in section
    assert "`layers_in_stream_without_rules`: none" in section

    listed = parse_checksums((out / CHECKSUMS).read_bytes())
    table = notes.split("## Files")[1]
    for name, digest in listed.items():
        if name != NOTES:
            assert f"| `{name}` |" in table and f"`{digest}` |" in table
    assert "](https://forge.example/dl/v1/render-overview.png)" in notes
    assert f"`sha256:{sha256(repo / EXAMPLE / 'block.gds')}`" in notes


def test_a_block_below_t1_packs_as_a_prerelease_that_never_reads_as_passing(
    repo, tmp_path, monkeypatch
):
    out = tmp_path / "pkg"
    report = pack(repo, out, monkeypatch)
    notes = (out / NOTES).read_text()

    assert report["release_status"] == "prerelease" and report["tier"] is None
    assert [item["id"] for item in report["unmet_items"]] == [
        1,
        2,
        5,
        6,
        7,
        8,
        9,
        10,
        11,
    ]
    assert {item["reason"] for item in report["unmet_items"]} == {"no_evidence"}
    assert json.loads((out / "provenance.json").read_text())["release_status"] == (
        "prerelease"
    )
    assert notes.startswith(f"# {BLOCK} -- pre-release\n\n> {PRERELEASE_NOTICE}")
    assert "this block does not pass T1** (2 of 11 items met)" in notes
    assert "Tier: **none**" in notes and "-- release" not in notes
    for item in report["unmet_items"]:
        assert f"- #{item['id']} {item['title']} -- `no_evidence`" in notes


def test_the_same_commit_packs_to_the_same_bytes_in_two_clean_directories(
    tmp_path, monkeypatch
):
    packages = []
    for name in ("first", "second"):
        repo = build_block_repo(tmp_path / name / "checkout")
        out = tmp_path / name / "out" / "pkg"
        report = pack(repo, out, monkeypatch, render_pdk="sky130")
        packages.append((out, report))
    (first, first_report), (second, second_report) = packages

    assert first_report["source"] == second_report["source"]
    assert first_report["files"] == second_report["files"]
    names = sorted(path.name for path in first.iterdir())
    assert names == sorted(path.name for path in second.iterdir())
    assert NOTES in names and CHECKSUMS in names
    for name in names:
        assert (first / name).read_bytes() == (second / name).read_bytes(), name


def test_a_block_graded_at_t1_from_a_clean_commit_is_a_release(
    repo, tmp_path, monkeypatch
):
    grade_at_t1(monkeypatch, repo)
    out = tmp_path / "pkg"

    report = pack(repo, out, monkeypatch)

    assert report["release_status"] == "release" and report["tier"] == "T1"
    assert report["unmet_items"] == [] and report["check"]["status"] == "pass"
    assert (out / "layout-attestation.json").is_file()
    notes = (out / NOTES).read_text()
    assert notes.startswith(f"# {BLOCK} -- release\n")
    assert PRERELEASE_NOTICE not in notes and "### Not met\n\n- none" in notes


def test_a_not_applicable_row_satisfies_t1_without_counting_as_met(
    repo, tmp_path, monkeypatch
):
    grade_at_t1(monkeypatch, repo, item6_not_applicable=True)
    out = tmp_path / "pkg"

    report = pack(repo, out, monkeypatch)

    assert report["check"]["status"] == "pass"
    assert report["release_status"] == "release" and report["unmet_items"] == []
    assert report["t1_met_count"] == 10 and report["t1_item_count"] == 11
    notes = (out / NOTES).read_text()
    assert "10 of 11 T1 items met, 1 not applicable" in notes
    assert "### Not applicable\n\n- #6 " in notes and "(digital)" in notes
    assert "### Not met\n\n- none" in notes


def test_a_t1_block_with_uncommitted_changes_is_still_a_prerelease(
    repo, tmp_path, monkeypatch
):
    grade_at_t1(monkeypatch, repo)
    with open(repo / EXAMPLE / "README.md", "a") as handle:
        handle.write("\nedited after the commit\n")
    out = tmp_path / "pkg"

    report = pack(repo, out, monkeypatch)

    assert report["tier"] == "T1" and report["source"]["dirty"] is True
    assert report["release_status"] == "prerelease"
    notes = (out / NOTES).read_text()
    assert notes.startswith(f"# {BLOCK} -- pre-release\n\n> {PRERELEASE_NOTICE}:**")
    assert "not built from a clean checkout" in notes
    assert "with uncommitted changes to tracked files" in notes


def test_an_input_that_is_not_a_tracked_file_makes_a_prerelease(
    repo, tmp_path, monkeypatch
):
    grade_at_t1(monkeypatch, repo)
    stray = tmp_path / "stray.spice"
    stray.write_bytes((repo / EXAMPLE / "schematic.spice").read_bytes())
    out = tmp_path / "pkg"

    report = pack(repo, out, monkeypatch, netlist=str(stray))

    assert report["source"]["dirty"] is False
    assert report["source"]["untracked_inputs"] == [stray.name]
    assert report["release_status"] == "prerelease"
    assert f"not tracked at this commit: `{stray.name}`" in (out / NOTES).read_text()


def test_an_ignored_lvs_reference_makes_a_prerelease(repo, tmp_path, monkeypatch):
    grade_at_t1(monkeypatch, repo)
    reference = EXAMPLE / "schematic.spice"
    git(repo, "rm", "--cached", str(reference))
    (repo / ".gitignore").write_text("schematic.spice\n")
    commit(repo, "ignore the reference netlist")

    report = pack(repo, tmp_path / "pkg", monkeypatch)

    assert report["source"]["dirty"] is False
    assert report["source"]["untracked_inputs"] == [reference.as_posix()]
    assert report["release_status"] == "prerelease"
    assert report["check"]["status"] == "pass"


def test_external_extract_inputs_leave_no_host_paths_in_the_package(
    repo, tmp_path, monkeypatch
):
    packages = []
    for name in ("host-a", "host-b"):
        extract = tmp_path / name / "extract.json"
        extract.parent.mkdir()
        extract.write_bytes((repo / EXAMPLE / "extract.json").read_bytes())
        out = tmp_path / name / "pkg"
        report = pack(repo, out, monkeypatch, extract_reports=(str(extract),))
        assert report["source"]["untracked_inputs"] == ["extract.json"]
        assert report["check"]["status"] == "pass"
        packages.append({path.name: path.read_bytes() for path in out.iterdir()})
    assert packages[0] == packages[1]
    assert all(str(tmp_path).encode() not in data for data in packages[0].values())
