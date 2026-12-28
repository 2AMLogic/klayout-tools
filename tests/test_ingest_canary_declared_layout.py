"""Regression cases for declared gallery streams and control layouts."""

import hashlib
import json
import shutil

import pytest

from test_ingest_canary import _make_layout, ic


def _dry_run_layout(repo_dir, monkeypatch):
    monkeypatch.setattr(ic, "repo_description", lambda repo: None)
    return ic.build_layout_json(
        repo_dir,
        repo="org/block",
        ref="abc",
        slug="block",
        block_dir=repo_dir.parent / "blocks",
        dry_run=True,
    )


@pytest.mark.parametrize("suffix", [".gds", ".gds.gz", ".oas"])
def test_records_skip_only_exact_control_stems(tmp_path, monkeypatch, suffix):
    run = tmp_path / "layout/records/20261123-002511-e088346"
    run.mkdir(parents=True)
    for stem in ("layout_smoke", "negative-control"):
        (run / (stem + suffix)).touch()
    assert ic.find_layout_gds(tmp_path) is None
    layout = _dry_run_layout(tmp_path, monkeypatch)
    assert layout["status"] == ic.IN_DESIGN_STATUS
    assert "layout_file" not in layout

    genuine = run / ("toaster_layout_smoke_detector" + suffix)
    genuine.touch()
    assert ic.find_layout_gds(tmp_path) == genuine


@pytest.fixture
def pll_run(tmp_path):
    run = tmp_path / "layout/pll/reports/20261027-pll-dirty"
    run.mkdir(parents=True)
    (run.parent / "LATEST").write_text(run.name + "\n")
    for name in ("vco.gds", "loop_filter.gds"):
        (run / name).touch()
    return run


def test_pointed_run_prefers_routed_then_declared_top(tmp_path, pll_run):
    (pll_run / "other_top.gds").touch()
    (pll_run / "pll_top.gds").touch()
    (pll_run / "build.json").write_text(
        json.dumps({"top": {"gds_path": "pll_top.gds"}})
    )
    assert ic.find_layout_gds(tmp_path) == pll_run / "pll_top.gds"
    routed = pll_run / "pll_routed.gds.gz"
    routed.touch()
    assert ic.find_layout_gds(tmp_path) == routed


def test_component_only_pll_run_stays_in_design(tmp_path, pll_run):
    (pll_run / "build.json").write_text('{"blocks": ["vco", "loop_filter"]}')
    assert ic.find_layout_gds(tmp_path) is None


def test_pointed_run_must_resolve_inside_checkout(tmp_path):
    repo = tmp_path / "repo"
    reports = repo / "layout/pll/reports"
    reports.mkdir(parents=True)
    outside = tmp_path / "other-run"
    outside.mkdir()
    for name in ("pll_top.gds", "component.gds"):
        (outside / name).touch()
    (outside / "build.json").write_text('{"top":{"gds_path":"pll_top.gds"}}')
    (reports / "LATEST").write_text("run")
    (reports / "run").symlink_to(outside, target_is_directory=True)
    assert ic.find_layout_gds(repo) is None


@pytest.mark.parametrize(
    "name",
    [
        None,
        "missing.gds",
        "../outside.gds",
        "linked.gds",
        "nested/pll.gds",
        "negative-control.oas",
    ],
)
def test_pointed_run_without_usable_top(tmp_path, pll_run, name):
    (pll_run / "other_top.gds").touch()
    (pll_run.parent / "outside.gds").touch()
    (pll_run / "linked.gds").symlink_to(pll_run.parent / "outside.gds")
    (pll_run / "nested").mkdir()
    (pll_run / "nested/pll.gds").touch()
    (pll_run / "negative-control.oas").touch()
    if name is not None:
        (pll_run / "build.json").write_text(json.dumps({"top": {"gds_path": name}}))
    assert ic.find_layout_gds(tmp_path) is None


@pytest.fixture
def archived_layout(tmp_path):
    repo = tmp_path / "repo"
    archives = repo / "verification/records/librelane-gds-signoff-check/artifacts"
    named = archives / "20261011-144308-e5a0bae/tt_um_2amlogic_protocol_emulator.gds"
    named.parent.mkdir(parents=True)
    _make_layout().write(str(named))
    later = archives / "20261012-later" / named.name
    later.parent.mkdir()
    shutil.copyfile(named, later)
    record = repo / "manifests/evidence/layout-gds.json"
    record.parent.mkdir(parents=True)
    evidence = {
        "status": "pass",
        "provenance": {
            "input": {
                "path": {"scope": "repo", "path": named.relative_to(repo).as_posix()},
                "content_hash": "sha256:"
                + hashlib.sha256(named.read_bytes()).hexdigest(),
            }
        },
    }
    record.write_text(json.dumps(evidence))
    return repo, named, record


def test_evidence_uses_exact_archive_in_gallery_metadata(archived_layout, monkeypatch):
    repo, named, _ = archived_layout
    assert ic.find_layout_gds(repo) == named
    layout = _dry_run_layout(repo, monkeypatch)
    assert layout["status"] == "ok"
    assert layout["source"]["path"] == named.relative_to(repo).as_posix()
    assert layout["layout_file"] == named.name

    conventional = repo / "layout/block/top.gds"
    conventional.parent.mkdir(parents=True)
    conventional.touch()
    assert ic.find_layout_gds(repo) == conventional


def test_unusable_named_file_never_substitutes_later_copy(tmp_path, archived_layout):
    repo, named, _ = archived_layout
    outside = named.rename(tmp_path / "outside.gds")
    assert ic.find_layout_gds(repo) is None
    named.symlink_to(outside)
    assert ic.find_layout_gds(repo) is None
    named.unlink()
    named.write_bytes(b"changed since recording")
    assert ic.find_layout_gds(repo) is None


def test_missing_or_malformed_evidence_record(archived_layout):
    repo, _, record = archived_layout
    record.rename(record.with_name("other.json"))
    assert ic.find_layout_gds(repo) is None
    for malformed in ("{", "[]", '{"status":"pass","provenance":{"input":null}}'):
        record.write_text(malformed)
        assert ic.find_layout_gds(repo) is None


def test_evidence_requires_relative_path(archived_layout):
    repo, named, record = archived_layout
    evidence = json.loads(record.read_text())
    evidence["provenance"]["input"]["path"]["path"] = str(named)
    record.write_text(json.dumps(evidence))
    assert ic.find_layout_gds(repo) is None


@pytest.mark.parametrize(
    ("status", "scope", "filename"),
    [
        ("fail", "repo", "block.gds"),
        ("pass", "external", "block.gds"),
        ("pass", "repo", "layout_smoke.gds"),
        ("pass", "repo", "report.txt"),
    ],
)
def test_evidence_requires_passing_repo_stream(
    archived_layout, status, scope, filename
):
    repo, named, record = archived_layout
    renamed = named.rename(named.with_name(filename))
    evidence = json.loads(record.read_text())
    evidence["status"] = status
    evidence["provenance"]["input"]["path"] = {
        "scope": scope,
        "path": renamed.relative_to(repo).as_posix(),
    }
    record.write_text(json.dumps(evidence))
    assert ic.find_layout_gds(repo) is None


@pytest.mark.parametrize(
    "stream",
    [
        "signoff/t1-physical/control_top/control_top.gds.gz",
        "sim/sg13g2-hbt-characterization/layout-probe/npn_probe.gds",
        "pnr/shuttle/ip/gf180mcu_ws_ip__logo/gds/gf180mcu_ws_ip__logo.gds",
        "layout/analog/pads/records/2026-11-11-835e58e/pad_esd.gds",
        "flow/smoke/records/smoke_counter.gds",
        "rtl/pdk/sky130/macro/sram/sram.gds.gz",
    ],
)
def test_component_only_trees_remain_in_design(tmp_path, stream):
    component = tmp_path / stream
    component.parent.mkdir(parents=True)
    component.touch()
    assert ic.find_layout_gds(tmp_path) is None
