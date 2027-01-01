"""``klt release check`` on a package directory (issue #12407): each way a
package can fail to be one consistent release is caught, with its own code.
Fixtures are described in ``tests/helpers/block_release_fixture.py``; how the
packaged reports are bound to the packaged layout and netlist is in
``tests/test_block_release_check_evidence.py``, and the published copy is
checked in ``tests/test_block_release_remote.py``.

A package edited after packing usually has its ``SHA256SUMS`` recomputed by
whoever edited it, so the tests that change a file do that too
(``rewrite_checksums``): the check must catch the change from what the files
say about each other, not only from a stale checksum.
"""

from __future__ import annotations

import gzip
import json

import klayout.db as kdb
import pytest

from helpers.block_release_fixture import (
    BLOCK,
    EXAMPLE,
    build_block_repo,
    cite,
    commit,
    edit_json,
    grade_at_t1,
    pack,
    rewrite_checksums,
    sha256,
)
from klayout_tools.release_check import check_package
from klayout_tools.release_package import CHECKSUMS, ReleaseError


@pytest.fixture
def repo(tmp_path):
    return build_block_repo(tmp_path / "repo")


@pytest.fixture
def package(repo, tmp_path, monkeypatch):
    out = tmp_path / "pkg"
    assert pack(repo, out, monkeypatch)["check"]["status"] == "pass"
    return out


def _codes(report: dict) -> list[str]:
    return sorted({failure["code"] for failure in report["failures"]})


def _failure(report: dict, code: str) -> dict:
    return next(f for f in report["failures"] if f["code"] == code)


def test_a_valid_package_passes_and_reports_what_it_is(package, repo):
    report = check_package(str(package), expect_block=BLOCK)

    assert report["status"] == "pass" and report["failures"] == []
    assert report["failure_count"] == 0 and report["remote"] is None
    assert report["block"] == BLOCK and report["release_status"] == "prerelease"
    assert report["layout_content_hash"] == "sha256:" + sha256(
        repo / EXAMPLE / "block.gds"
    )
    assert report["verified_file_count"] == len(list(package.iterdir())) - 1


def test_not_a_directory_is_an_error_not_a_report(tmp_path):
    with pytest.raises(ReleaseError, match="is not a directory"):
        check_package(str(tmp_path / "absent"))


@pytest.mark.parametrize("name", ["render-full.png", "signoff-report.json", "lvs.json"])
def test_a_missing_file_is_caught(package, name):
    (package / name).unlink()

    report = check_package(str(package))

    assert report["status"] == "fail" and "file_missing" in _codes(report)
    assert _failure(report, "file_missing")["file"] == name


def test_a_required_file_dropped_with_its_checksum_entry_is_caught(package):
    (package / "layout.oas").unlink()
    rewrite_checksums(package)

    report = check_package(str(package))

    assert _failure(report, "file_missing")["file"] == "layout.oas"


def test_a_missing_checksum_entry_is_caught(package):
    lines = (package / CHECKSUMS).read_text().splitlines(keepends=True)
    kept = [line for line in lines if not line.endswith("  drc.json\n")]
    assert len(kept) == len(lines) - 1
    (package / CHECKSUMS).write_text("".join(kept))

    report = check_package(str(package))

    assert _codes(report) == ["checksum_entry_missing"]
    assert _failure(report, "checksum_entry_missing")["file"] == "drc.json"


def test_a_file_beside_the_package_without_an_entry_is_caught(package):
    (package / "extra.bin").write_bytes(b"not part of the release")

    assert _codes(check_package(str(package))) == ["checksum_entry_missing"]


def test_a_modified_asset_is_caught(package):
    with open(package / "render-overview.png", "ab") as handle:
        handle.write(b"\0")

    report = check_package(str(package))

    assert _codes(report) == ["hash_mismatch"]
    assert _failure(report, "hash_mismatch")["file"] == "render-overview.png"


def test_missing_or_malformed_checksums_are_caught(package):
    (package / CHECKSUMS).write_text("not a checksum line\n")
    assert "checksums_invalid" in _codes(check_package(str(package)))

    (package / CHECKSUMS).unlink()
    report = check_package(str(package))
    assert _failure(report, "file_missing")["file"] == CHECKSUMS


def test_a_swapped_source_stream_is_caught(package, tmp_path):
    layout = kdb.Layout()
    layout.create_cell("current_mirror").shapes(layout.layer(1, 0)).insert(
        kdb.Box(0, 0, 100, 100)
    )
    layout.write(str(tmp_path / "other.gds"))
    (package / "layout.gds.gz").write_bytes(
        gzip.compress((tmp_path / "other.gds").read_bytes())
    )
    rewrite_checksums(package)

    report = check_package(str(package))

    assert _codes(report) == [
        "layout_conversion_mismatch",
        "layout_evidence_mismatch",
        "layout_hash_mismatch",
    ]


def test_a_conversion_that_is_not_the_source_stream_is_caught(package, tmp_path):
    layout = kdb.Layout()
    layout.read(str(package / "layout.oas"))
    top = layout.cell("current_mirror")
    top.shapes(layout.layer(250, 0)).insert(kdb.Box(0, 0, 100, 100))
    layout.write(str(package / "layout.oas"))
    rewrite_checksums(package)
    report = check_package(str(package))
    assert _codes(report) == ["layout_conversion_mismatch"]
    assert "do not hold the same geometry" in report["failures"][0]["message"]

    layout.rename_cell(top.cell_index(), "renamed")
    layout.write(str(package / "layout.oas"))
    rewrite_checksums(package)
    assert _codes(check_package(str(package))) == ["layout_conversion_mismatch"]


def test_an_unreadable_source_stream_is_caught(package):
    (package / "layout.gds.gz").write_bytes(b"not gzip")
    rewrite_checksums(package)

    assert "layout_hash_mismatch" in _codes(check_package(str(package)))


def test_an_extra_top_cell_in_the_conversion_is_caught(package):
    layout = kdb.Layout()
    layout.read(str(package / "layout.oas"))
    layout.create_cell("SECOND_TOP").shapes(layout.layer(1, 0)).insert(
        kdb.Box(0, 0, 10_000_000, 10_000_000)
    )
    layout.write(str(package / "layout.oas"))
    rewrite_checksums(package)
    report = check_package(str(package))
    assert _codes(report) == ["layout_conversion_mismatch"]
    assert "SECOND_TOP" in report["failures"][0]["message"]


def test_each_top_cell_is_compared_even_when_one_was_selected(
    repo, tmp_path, monkeypatch
):
    layout = kdb.Layout()
    layer = layout.layer(1, 0)
    for name in ("ONE", "TWO"):
        layout.create_cell(name).shapes(layer).insert(kdb.Box(0, 0, 1000, 1000))
    layout.write(str(repo / "pair.gds"))
    edit_json(repo / EXAMPLE / "manifest.json", lambda m: m.update(evidence={}))
    commit(repo, "two overlapping top cells")
    out = tmp_path / "pair"
    report = pack(
        repo, out, monkeypatch, layout="pair.gds", extract_reports=(), top="ONE"
    )
    assert report["check"]["status"] == "pass"

    # The union across both tops is unchanged, only TWO lost geometry.
    layout.cell("TWO").shapes(layer).clear()
    layout.write(str(out / "layout.oas"))
    rewrite_checksums(out)
    checked = check_package(str(out))
    assert _codes(checked) == ["layout_conversion_mismatch"]
    assert "under top cell 'TWO'" in checked["failures"][0]["message"]


@pytest.mark.parametrize(
    ("expected", "code"),
    [
        ({"expect_block": "another-block"}, "block_mismatch"),
        ({"expect_pdk": "gf180mcuD"}, "pdk_mismatch"),
    ],
)
def test_a_package_for_another_block_or_pdk_is_caught(package, expected, code):
    report = check_package(str(package), **expected)

    assert report["status"] == "fail" and _codes(report) == [code]


def test_documents_that_name_different_blocks_are_caught(package):
    edit_json(package / "signoff-manifest.json", lambda m: m.update(block="other"))
    rewrite_checksums(package)

    report = check_package(str(package), expect_block=BLOCK)

    assert _codes(report) == ["block_mismatch"]
    assert report["failures"][0]["file"] == "signoff-manifest.json"


def test_the_pdk_comes_from_the_drc_report(repo, tmp_path, monkeypatch):
    recorded = {"name": "sky130A", "version": "open_pdks 1.0.0"}
    edit_json(
        repo / EXAMPLE / "drc.json",
        lambda report: report["provenance"].update(pdk=recorded),
    )
    commit(repo, "pdk")
    out = tmp_path / "from-report"
    report = pack(repo, out, monkeypatch)
    assert report["pdk"] == {
        "name": "sky130A",
        "revision": "open_pdks 1.0.0",
        "source": "drc_report",
    }
    assert check_package(str(out), expect_pdk="sky130A")["status"] == "pass"

    edit_json(
        out / "drc.json", lambda r: r["provenance"]["pdk"].update(name="gf180mcuD")
    )
    rewrite_checksums(out)
    assert _codes(check_package(str(out), expect_pdk="sky130A")) == ["pdk_mismatch"]

    for override in ({"pdk": "sky130B"}, {"pdk_revision": "r2"}):
        with pytest.raises(ReleaseError, match="PDK"):
            pack(repo, tmp_path / "conflict", monkeypatch, **override)


def test_a_declaration_supplies_only_missing_pdk_fields(repo, tmp_path, monkeypatch):
    declared = tmp_path / "declared"
    report = pack(repo, declared, monkeypatch, pdk="sky130B", pdk_revision="r2")
    assert report["pdk"] == {"name": "sky130B", "revision": "r2", "source": "declared"}
    assert check_package(str(declared), expect_pdk="sky130B")["status"] == "pass"

    edit_json(
        repo / EXAMPLE / "drc.json",
        lambda r: r["provenance"].update(pdk={"name": "sky130A"}),
    )
    commit(repo, "record only the PDK name")
    supplemented = pack(repo, tmp_path / "supplement", monkeypatch, pdk_revision="r2")
    assert supplemented["check"]["status"] == "pass"
    assert supplemented["pdk"] == {
        "name": "sky130A",
        "revision": "r2",
        "source": "declared",
    }


@pytest.mark.parametrize("field", ["name", "revision"])
@pytest.mark.parametrize("source", ["declared", "drc_report", None])
def test_any_recorded_pdk_field_must_agree_after_rehashing(package, field, source):
    edit_json(
        package / "drc.json",
        lambda r: r["provenance"].update(pdk={"name": "gf180mcuD", "version": "AAAA"}),
    )
    pdk = {"name": "gf180mcuD", "revision": "AAAA", "source": source}
    pdk[field] = "forged"
    edit_json(package / "provenance.json", lambda p: p.update(pdk=pdk))
    rewrite_checksums(package)
    report = check_package(str(package), expect_pdk=pdk["name"])
    assert _codes(report) == ["pdk_mismatch"]
    assert field in report["failures"][0]["message"]


def test_pdk_fields_are_bound_across_all_drc_reports(repo, tmp_path, monkeypatch):
    first = repo / EXAMPLE / "drc.json"
    second = repo / EXAMPLE / "other.json"
    second.write_bytes(first.read_bytes())
    edit_json(first, lambda r: r["provenance"].update(pdk={"name": "sky130A"}))
    edit_json(second, lambda r: r["provenance"].update(pdk={"version": "v1"}))
    cite(repo, 3, first.name, second.name)
    out = tmp_path / "multiple"
    report = pack(repo, out, monkeypatch)
    assert report["check"]["status"] == "pass"
    assert report["pdk"] == {
        "name": "sky130A",
        "revision": "v1",
        "source": "drc_report",
    }

    edit_json(out / "drc-2.json", lambda r: r["provenance"]["pdk"].update(name="wrong"))
    rewrite_checksums(out)
    assert _codes(check_package(str(out))) == ["pdk_mismatch"]


def test_pdk_uses_the_cited_drc_envelope_inside_a_bundle(repo, tmp_path, monkeypatch):
    path = repo / EXAMPLE / "drc.json"
    drc = json.loads(path.read_text())
    drc["provenance"]["pdk"] = {"name": "sky130A", "version": "r1"}
    path.write_text(json.dumps({"nested": drc}))
    edit_json(
        repo / EXAMPLE / "manifest.json",
        lambda m: m["evidence"]["3"].update(pointer="/nested"),
    )
    commit(repo, "cite a nested DRC report")
    out = tmp_path / "nested"
    report = pack(repo, out, monkeypatch)
    assert report["check"]["status"] == "pass"
    assert report["pdk"] == {
        "name": "sky130A",
        "revision": "r1",
        "source": "drc_report",
    }

    edit_json(
        out / "drc.json",
        lambda d: d["nested"]["provenance"]["pdk"].update(version="r2"),
    )
    rewrite_checksums(out)
    assert _codes(check_package(str(out))) == ["pdk_mismatch"]


def test_a_prerelease_relabelled_as_a_release_is_caught(package):
    edit_json(package / "provenance.json", lambda p: p.update(release_status="release"))
    rewrite_checksums(package)

    report = check_package(str(package))

    assert _codes(report) == ["release_status_mismatch"]


def test_both_engines_of_a_drc_crosscheck_must_agree_on_the_pdk(package):
    path = package / "drc.json"
    drc = json.loads(path.read_text())
    drc["provenance"]["pdk"] = {"name": "sky130A", "version": "r1"}
    crosscheck = {
        "mode": "crosscheck",
        "status": drc["status"],
        "reports": {"curated": drc, "native": drc},
    }
    path.write_text(json.dumps(crosscheck))
    pdk = {"name": "sky130A", "revision": "r1", "source": "drc_report"}
    edit_json(package / "provenance.json", lambda p: p.update(pdk=pdk))
    rewrite_checksums(package)
    assert check_package(str(package))["status"] == "pass"

    edit_json(
        path,
        lambda r: r["reports"]["native"]["provenance"]["pdk"].update(version="r2"),
    )
    rewrite_checksums(package)
    assert _codes(check_package(str(package))) == ["pdk_mismatch"]


@pytest.mark.parametrize("items", ["unmet", "empty", "missing"])
def test_a_claimed_tier_must_be_supported_by_the_checklist(package, items):
    def claim_tier(report):
        report["tier"] = "T1"
        if items == "empty":
            report["items"] = []
        elif items == "missing":
            del report["items"]

    edit_json(package / "signoff-report.json", claim_tier)
    edit_json(package / "provenance.json", lambda p: p.update(release_status="release"))
    rewrite_checksums(package)

    report = check_package(str(package))

    assert report["status"] == "fail"
    assert "release_status_mismatch" in _codes(report)


@pytest.mark.parametrize("missing", [2, 3, 4])
def test_a_tier_requires_the_layout_drc_and_lvs_rows(
    repo, tmp_path, monkeypatch, missing
):
    grade_at_t1(monkeypatch, repo)
    out = tmp_path / "pkg"
    assert pack(repo, out, monkeypatch)["check"]["status"] == "pass"

    def drop_row(report):
        report["items"] = [
            row
            for row in report["items"]
            if not (row["tier"] == "T1" and row["id"] == missing)
        ]
        report["t1_item_count"] -= 1
        report["t1_met_count"] -= 1

    edit_json(out / "signoff-report.json", drop_row)
    rewrite_checksums(out)
    report = check_package(str(out))
    assert report["status"] == "fail"
    assert f"T1 item {missing}" in _failure(report, "binding_unverifiable")["message"]


def test_a_missing_binding_in_one_partition_fails_even_on_a_prerelease(
    repo, tmp_path, monkeypatch
):
    grade_at_t1(monkeypatch, repo)
    with open(repo / EXAMPLE / "README.md", "a") as handle:
        handle.write("local changes\n")
    out = tmp_path / "pkg"
    assert pack(repo, out, monkeypatch)["release_status"] == "prerelease"

    def drop_digital_lvs(report):
        items = [
            {**row, "partition": partition}
            for row in report["items"]
            if row["tier"] == "T1"
            for partition in ("analog", "digital")
            if (row["id"], partition) != (4, "digital")
        ]
        report.update(
            kind="mixed-signal",
            items=items,
            t1_item_count=len(items),
            t1_met_count=len(items),
        )

    edit_json(out / "signoff-report.json", drop_digital_lvs)
    signoff = json.loads((out / "signoff-report.json").read_text())
    counts = {key: signoff[key] for key in ("t1_item_count", "t1_met_count")}
    edit_json(out / "provenance.json", lambda p: p["signoff"].update(counts))
    rewrite_checksums(out)
    report = check_package(str(out))
    assert _codes(report) == ["binding_unverifiable"]
    assert "T1 item 4 (digital)" in report["failures"][0]["message"]


@pytest.mark.parametrize(
    ("name", "content", "code"),
    [
        ("provenance.json", b"[]", "document_invalid"),
        ("provenance.json", b'{"schema": "other/1"}', "provenance_invalid"),
        ("signoff-report.json", b"{not json", "document_invalid"),
    ],
)
def test_an_unreadable_document_is_caught(package, name, content, code):
    (package / name).write_bytes(content)
    rewrite_checksums(package)

    report = check_package(str(package))

    assert report["status"] == "fail" and code in _codes(report)


def test_a_provenance_without_a_source_commit_is_caught(package):
    edit_json(package / "provenance.json", lambda p: p["source"].pop("commit"))
    rewrite_checksums(package)

    report = check_package(str(package))
    assert "source.commit" in _failure(report, "provenance_invalid")["message"]


def test_a_provenance_without_a_source_stream_is_caught(package):
    edit_json(package / "provenance.json", lambda p: p["layout"].pop("source"))
    rewrite_checksums(package)

    assert "provenance_invalid" in _codes(check_package(str(package)))
