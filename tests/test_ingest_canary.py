"""Tests for `scripts/ingest-canary.py` (issue #62, "block content pipeline").

Two tiers:

- **Unit tests** (always run, no network): the public-repo gate (mocked
  `gh api` calls), the markdown parsers (`parse_spec_summary`,
  `build_signals`'s bullet/table nominal extraction and suite-summary
  rollup) against inline fixture text mirroring the two real canary repos'
  actual record formats, and the forward-compat GDS-found upgrade path
  against a synthetic corpus-style GDS.
- **Integration tests** (`@pytest.mark.skipif`, real network + `gh`):
  the actual public-repo gate against a real private canary, dynamically
  selected at test time from `blocks/README.md`'s "still-private" canary
  list (falling back to a `pytest.skip` -- not a false pass or a failure --
  if every candidate has since gone public), and a full end-to-end ingest
  of both real public canaries (`2AMLogic/gf180-bandgap`,
  `2AMLogic/sky130-bandgap`) -- as of issue #896 both have a real, committed
  layout GDS, so this exercises the `find_layout_gds` -> stage -> render ->
  `"ok"` status path against real data, not just the synthetic fixture in
  `test_gds_found_upgrades_to_ok_status`. Skipped (with a clear reason,
  never silently passing) when `gh`/network access isn't available --
  mirrors `tests/test_gallery_signals.py`'s `HAVE_NGSPICE` skip convention.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import klayout.db as kdb
import pytest

SCRIPTS_DIR = Path(__file__).parent.parent / "scripts"


def _load_ingest_canary():
    spec = importlib.util.spec_from_file_location(
        "ingest_canary", SCRIPTS_DIR / "ingest-canary.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["ingest_canary"] = module
    spec.loader.exec_module(module)
    return module


ic = _load_ingest_canary()


def _have_gh_network() -> bool:
    """True if `gh api` can reach GitHub right now (real network + a `gh`
    binary that is at least unauthenticated-usable for public repo reads)."""
    if shutil.which("gh") is None:
        return False
    try:
        result = subprocess.run(
            ["gh", "api", "repos/2AMLogic/klayout-tools", "--jq", ".visibility"],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (subprocess.TimeoutExpired, OSError):
        return False
    return result.returncode == 0 and result.stdout.strip() == "public"


HAVE_GH_NETWORK = _have_gh_network()
_SKIP_NO_NETWORK = pytest.mark.skipif(
    not HAVE_GH_NETWORK,
    reason="gh CLI + network access to GitHub not available in this environment",
)


@pytest.mark.parametrize(
    "exc",
    [subprocess.TimeoutExpired(cmd="gh", timeout=15), OSError("spawn failed")],
)
def test_have_gh_network_false_on_probe_failure(monkeypatch, exc):
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/gh")

    def _raise(*args, **kwargs):
        raise exc

    monkeypatch.setattr(subprocess, "run", _raise)
    assert _have_gh_network() is False


def test_have_gh_network_true_on_public(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/gh")
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout="public\n", stderr=""),
    )
    assert _have_gh_network() is True


def test_have_gh_network_false_on_nonzero_exit(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/gh")
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(a, 1, stdout="", stderr="err"),
    )
    assert _have_gh_network() is False


# --------------------------------------------------------------------------- #
# Public-repo gate (mocked)
# --------------------------------------------------------------------------- #


def test_assert_public_repo_allows_public(monkeypatch):
    monkeypatch.setattr(ic, "repo_visibility", lambda repo: "public")
    ic.assert_public_repo("2AMLogic/gf180-bandgap")  # does not raise


def test_assert_public_repo_refuses_private(monkeypatch):
    monkeypatch.setattr(ic, "repo_visibility", lambda repo: "private")
    with pytest.raises(ic.IngestError, match='not "public"'):
        ic.assert_public_repo("2AMLogic/gf180-trng")


def test_assert_public_repo_fails_closed_on_api_error(monkeypatch):
    def _raise(repo):
        raise ic.IngestError("gh api failed: 404 Not Found")

    monkeypatch.setattr(ic, "repo_visibility", _raise)
    with pytest.raises(ic.IngestError):
        ic.assert_public_repo("2AMLogic/gf180-trng")


def test_repo_visibility_raises_on_nonzero_exit(monkeypatch):
    class FakeResult:
        returncode = 1
        stdout = ""
        stderr = "gh: not found"

    monkeypatch.setattr(subprocess, "run", lambda *a, **k: FakeResult())
    with pytest.raises(ic.IngestError):
        ic.repo_visibility("2AMLogic/gf180-trng")


def test_ingest_writes_nothing_when_gate_refuses(tmp_path, monkeypatch):
    monkeypatch.setattr(ic, "repo_visibility", lambda repo: "private")
    blocks_dir = tmp_path / "blocks"
    with pytest.raises(ic.IngestError):
        ic.ingest(
            "2AMLogic/gf180-trng",
            blocks_dir=blocks_dir,
            cache_dir=tmp_path / "cache",
        )
    assert not blocks_dir.exists()


# --------------------------------------------------------------------------- #
# `parse_spec_summary`
# --------------------------------------------------------------------------- #

_GF180_README = """\
# gf180-bandgap

Intro paragraph.

## Target specification (RATIFIED 2026-07-31, see issue #1 and #35)

Some prose about ratification.

| Parameter | Target | Stretch | Corner binding |
|---|---|---|---|
| Output reference | 1.20 V +/-2% untrimmed | +/-0.5% trimmed | temperature extremes |
| Supply | 3.3 V +/-10% | also 5 V flavor | headroom binds at SS |

Rows marked TBD are open items.

## Layout

more stuff
"""

_SKY130_README = """\
# sky130-bandgap

## Target specification (DRAFT — engineering to ratify, see issue #1)

| Parameter | Target | Stretch |
|---|---|---|
| Output reference | 1.20 V +/-1% untrimmed | +/-0.5% with trim |
| Iq | < 50 uA | < 20 uA |

## Environment setup
"""


def test_parse_spec_summary_gf180_shape():
    result = ic.parse_spec_summary(_GF180_README)
    assert result is not None
    assert result["status_note"] == "RATIFIED 2026-07-31, see issue #1 and #35"
    assert len(result["rows"]) == 2
    row = result["rows"][0]
    assert row["parameter"] == "Output reference"
    assert row["target"] == "1.20 V +/-2% untrimmed"
    assert row["corner_binding"] == "temperature extremes"


def test_parse_spec_summary_sky130_shape_no_corner_binding_column():
    result = ic.parse_spec_summary(_SKY130_README)
    assert result is not None
    assert result["status_note"].startswith("DRAFT")
    assert len(result["rows"]) == 2
    assert "corner_binding" not in result["rows"][0]


def test_parse_spec_summary_absent_returns_none():
    assert ic.parse_spec_summary("# no spec section here\n\nJust prose.\n") is None


def test_parse_spec_summary_area_eff_row_parses_unmodified(tmp_path):
    """Issue #1086's AREA-EFF spec-row convention adds a new `parameter`
    value (`"Area-Eff"`), not a new column -- `parse_spec_summary()` reads
    column headers verbatim and doesn't match `parameter` cell values
    against a fixed enum, so this must parse with no code change. Confirms
    the curator's casing note (`"Area"`/`"Area-Eff"`, not `"AREA"`/
    `"AREA-EFF"`, to match the existing row-name convention)."""
    readme = """\
# some-block

## Target specification (RATIFIED 2026-08-17, see issue #1086)

| Parameter | Target |
|---|---|
| Area | < 0.10 mm^2 |
| Area-Eff | utilization >= 0.30; dead margins <= 15 um per edge |
"""
    result = ic.parse_spec_summary(readme)
    assert result is not None
    rows = {row["parameter"]: row for row in result["rows"]}
    assert rows["Area"]["target"] == "< 0.10 mm^2"
    assert rows["Area-Eff"]["target"] == (
        "utilization >= 0.30; dead margins <= 15 um per edge"
    )


# --------------------------------------------------------------------------- #
# `build_signals`: bullet-format record (sky130-bandgap style)
# --------------------------------------------------------------------------- #

_BULLET_RECORD = """\
# Record 20260731-043353-a8c4147

- **Record ID**: 20260731-043353-a8c4147
- **Experiment**: `pnp-characterization` — Substrate PNP VBE
- **Tools**: ngspice-46 : Circuit level simulation program
- **Result**:
  - tt_-40c_3.30v: PASS (veb_small_100n=0.638694V; dvbe_100n=0.00545338V)
  - tt_27c_3.30v: PASS (veb_small_100n=0.48467V; dvbe_100n=0.0143955V)
  - ss_125c_3.30v: PASS (veb_small_100n=0.261922V; dvbe_100n=0.0375146V)
  - corner-sensitivity check on `veb_small_1u`: PASS (spread 0.34, req >= 0.01)
  - **Overall: PASS**
"""


def test_build_signals_bullet_format(tmp_path):
    exp_dir = tmp_path / "sim" / "pnp-characterization" / "records"
    exp_dir.mkdir(parents=True)
    (exp_dir / "20260731-043353-a8c4147.md").write_text(_BULLET_RECORD)

    signals = ic.build_signals(tmp_path / "sim")
    assert signals is not None
    assert signals["schema_version"] == 1
    assert signals["engine"] == "ngspice"
    assert signals["engine_version"] == "46"
    assert signals["status"] == "pass"
    assert signals["passed"] == 1
    assert signals["failed"] == 0
    assert signals["corner_count"] == 1

    corner = signals["corners"][0]
    assert corner["corner_id"] == "pnp-characterization/tt_27c_3.30v"
    assert corner["status"] == "pass"
    names = {m["name"] for m in corner["measurements"]}
    assert "veb_small_100n" in names
    veb = next(m for m in corner["measurements"] if m["name"] == "veb_small_100n")
    assert veb["value"] == pytest.approx(0.48467)
    assert veb["unit"] == "V"

    # No suite/summaries dir -> falls back to a per-experiment measurement.
    assert signals["measurements"][0]["name"] == "Pnp Characterization"
    assert signals["measurements"][0]["status"] == "pass"


# --------------------------------------------------------------------------- #
# `build_signals`: table-format record + suite summary (gf180-bandgap style)
# --------------------------------------------------------------------------- #

_TABLE_RECORD = """\
# Record 20260801-032252-82ea7db

- **Record ID**: 20260801-032252-82ea7db
- **Tools**: ngspice-46 : Circuit level simulation program
- **Result**:

  | corner-id | vref | tc_ppm | sweep_points | pass/fail |
  |---|---|---|---|---|
  | `tt_-40c_2.97v` | 1.21886 | 103.368 | 166 | FAIL — tc_ppm max=50 (got 103.368) |
  | `tt_27c_3.30v` | 1.22912 | 96.8127 | 166 | FAIL — vref max=1.224 (got 1.22912) |
  | `bjt_ss_125c_2.97v` | 1.2523 | 135.125 | 166 | FAIL — vref max=1.224 (got 1.2523) |

  - **Overall: FAIL**
"""

_SUITE_SUMMARY = """\
# Suite summary 20260801-032248-82ea7db

**NOT simulation-complete**: 6 of 6 claimed spec lines FAIL against the ratified table.

## Per-spec-line verdict

| Spec row | Target | Bench | Worst measured | At corner | Verdict |
|---|---|---|---|---|---|
| Output reference | 1.2V+/-2% | `ovt` | 1.2523 V (lim<=1.224) | `bjt_ss_125c` | FAIL |
| Quiescent current | <50uA | `iq` | 73.9483 uA (lim<=50) | `ff_125c` | FAIL |

## Benches and their evidence

| Bench | Corners run | Record | DUT | Runner status |
|---|---|---|---|---|
| `output-voltage-tc` | 81 | x | y | z |
"""


def test_build_signals_table_format_and_suite_summary(tmp_path):
    sim_dir = tmp_path / "sim"
    records_dir = sim_dir / "output-voltage-tc" / "records"
    records_dir.mkdir(parents=True)
    (records_dir / "20260801-032252-82ea7db.md").write_text(_TABLE_RECORD)

    summaries_dir = sim_dir / "suite" / "summaries"
    summaries_dir.mkdir(parents=True)
    (summaries_dir / "20260801-032248-82ea7db.md").write_text(_SUITE_SUMMARY)

    signals = ic.build_signals(sim_dir)
    assert signals is not None
    assert signals["status"] == "fail"
    assert signals["failed"] == 1

    corner = signals["corners"][0]
    assert corner["corner_id"] == "output-voltage-tc/tt_27c_3.30v"
    assert corner["status"] == "fail"
    vref = next(m for m in corner["measurements"] if m["name"] == "vref")
    assert vref["value"] == pytest.approx(1.22912)

    # Suite summary present -> measurements rollup uses it, not the fallback.
    names = [m["name"] for m in signals["measurements"]]
    assert names == ["Output reference", "Quiescent current"]
    m0 = signals["measurements"][0]
    assert m0["status"] == "fail"
    assert m0["worst_case"]["corner_id"] == "bjt_ss_125c"
    assert m0["worst_case"]["value"] == pytest.approx(1.2523)
    assert m0["unit"] == "V"


def test_build_signals_excludes_reference_only_experiments(tmp_path):
    """A record with no `**Overall: ...**` verdict (device-characterization
    reference data) is excluded, not miscoded as pass/fail/error."""
    sim_dir = tmp_path / "sim"
    records_dir = sim_dir / "device-pnp-vbe" / "records"
    records_dir.mkdir(parents=True)
    (records_dir / "20260731-030932-8fb0ea6.md").write_text(
        "# Record\n\n- **Claim**: measured device data, no spec comparison.\n"
        "\n| Corner | T | V |\n|---|---|---|\n| bjt_ss | -40 | 0.79 |\n"
    )
    assert ic.build_signals(sim_dir) is None


def test_build_signals_no_sim_dir_returns_none(tmp_path):
    assert ic.build_signals(tmp_path / "sim") is None


# --------------------------------------------------------------------------- #
# GDS-found upgrade path (forward-compat, synthetic fixture)
# --------------------------------------------------------------------------- #


def _make_layout() -> kdb.Layout:
    layout = kdb.Layout()
    top = layout.create_cell("TOP")
    m1 = layout.layer(1, 0)
    top.shapes(m1).insert(kdb.Box(0, 0, 10, 10))
    return layout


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


def test_gds_found_upgrades_to_ok_status(tmp_path):
    repo_dir = tmp_path / "repo"
    (repo_dir / "layout").mkdir(parents=True)
    _make_layout().write(str(repo_dir / "layout" / "block.gds"))

    block_dir = tmp_path / "blocks" / "some-block"
    layout = ic.build_layout_json(
        repo_dir,
        repo="2AMLogic/some-block",
        ref="deadbeef",
        slug="some-block",
        block_dir=block_dir,
    )
    assert layout["status"] == "ok"
    assert layout["layer_count"] == 1
    assert layout["layout_file"] == "block.gds"
    assert (block_dir / "output" / "block.gds").is_file()

    # Issue #942: a found GDS gets the gallery-thumbnail composite, one
    # entry per non-empty layer (label falls back to `layer_<n>_<n>` since
    # "some-block" doesn't match a recognised PDK slug prefix -- see
    # `infer_layer_names`), and a zoomed "center crop" composite, all
    # rendered and attached (previously only the fixed "overview" key was
    # recorded, "Option A" from #651).
    assert layout["renders"] == {
        "overview": "renders/overview.png",
        "layer_1_0": "renders/1_0.png",
        "center_crop": "renders/center_crop/overview.png",
    }
    assert (block_dir / "output" / "renders" / "overview.png").is_file()
    assert (block_dir / "output" / "renders" / "1_0.png").is_file()
    assert (block_dir / "output" / "renders" / "center_crop" / "overview.png").is_file()


def test_gds_found_dry_run_skips_render(tmp_path):
    """`--dry-run` must not write any files -- including render output."""
    repo_dir = tmp_path / "repo"
    (repo_dir / "layout").mkdir(parents=True)
    _make_layout().write(str(repo_dir / "layout" / "block.gds"))

    block_dir = tmp_path / "blocks" / "some-block"
    layout = ic.build_layout_json(
        repo_dir,
        repo="2AMLogic/some-block",
        ref="deadbeef",
        slug="some-block",
        block_dir=block_dir,
        dry_run=True,
    )
    assert layout["status"] == "ok"
    assert "renders" not in layout
    assert not (block_dir / "output").exists()


def test_render_failure_is_best_effort(tmp_path, monkeypatch):
    """A render failure must not fail the whole ingest or downgrade status
    -- mirrors the DRC/signals fields' opt-in, best-effort treatment."""
    repo_dir = tmp_path / "repo"
    (repo_dir / "layout").mkdir(parents=True)
    _make_layout().write(str(repo_dir / "layout" / "block.gds"))

    def _boom(*args, **kwargs):
        raise ic.RenderError("simulated render failure")

    monkeypatch.setattr(ic, "render_report", _boom)

    block_dir = tmp_path / "blocks" / "some-block"
    layout = ic.build_layout_json(
        repo_dir,
        repo="2AMLogic/some-block",
        ref="deadbeef",
        slug="some-block",
        block_dir=block_dir,
    )
    assert layout["status"] == "ok"
    assert "renders" not in layout


def test_explicit_pdk_is_recorded_verbatim(tmp_path):
    """Issue #1285: `--pdk` is the authoritative source when the operator
    supplies it -- it must win over the slug guess, which would say
    `sky130` for this slug."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()

    layout = ic.build_layout_json(
        repo_dir,
        repo="2AMLogic/sky130-bandgap",
        ref="deadbeef",
        slug="sky130-bandgap",
        block_dir=tmp_path / "blocks" / "sky130-bandgap",
        pdk="gf180mcu",
    )
    assert layout["pdk"] == "gf180mcu"


def test_pdk_falls_back_to_the_slug_guess(tmp_path):
    """Without `--pdk`, the same conservative `<pdk>-<name>` slug guess
    that already labels canary renders supplies the field."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()

    layout = ic.build_layout_json(
        repo_dir,
        repo="2AMLogic/gf180-bandgap",
        ref="deadbeef",
        slug="gf180-bandgap",
        block_dir=tmp_path / "blocks" / "gf180-bandgap",
    )
    assert layout["pdk"] == "gf180mcu"


def test_pdk_omitted_when_unguessable(tmp_path):
    """No field rather than a wrong one: an unrecognised slug prefix and
    no `--pdk` leaves `pdk` out entirely, so the site keeps its own
    fallback behaviour instead of being handed a guess."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()

    layout = ic.build_layout_json(
        repo_dir,
        repo="2AMLogic/some-block",
        ref="deadbeef",
        slug="some-block",
        block_dir=tmp_path / "blocks" / "some-block",
    )
    assert "pdk" not in layout


def test_unknown_explicit_pdk_is_rejected(tmp_path):
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()

    with pytest.raises(ic.IngestError, match="unknown pdk"):
        ic.build_layout_json(
            repo_dir,
            repo="2AMLogic/some-block",
            ref="deadbeef",
            slug="some-block",
            block_dir=tmp_path / "blocks" / "some-block",
            pdk="not-a-real-pdk",
        )


def test_no_gds_yields_in_design_status(tmp_path):
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    block_dir = tmp_path / "blocks" / "some-block"
    layout = ic.build_layout_json(
        repo_dir,
        repo="2AMLogic/some-block",
        ref="deadbeef",
        slug="some-block",
        block_dir=block_dir,
    )
    assert layout["status"] == ic.IN_DESIGN_STATUS
    assert "layout_file" not in layout
    assert layout["source"] == {
        "repo": "2AMLogic/some-block",
        "ref": "deadbeef",
        "path": ".",
    }
    assert layout["downloadable"] is True


# --------------------------------------------------------------------------- #
# clone_repo transient-network retry (mocked)
# --------------------------------------------------------------------------- #


def _cp(returncode, stderr="", stdout=""):
    return subprocess.CompletedProcess([], returncode, stdout=stdout, stderr=stderr)


def test_clone_repo_retries_transient_clone_failure(tmp_path, monkeypatch):
    clones = []
    sleeps = []

    def fake_run(cmd, **kwargs):
        if cmd[:2] == ["git", "clone"]:
            clones.append(cmd)
            dest = Path(cmd[-1])
            # A real failed clone can leave a partial dir; a retry must find it gone.
            assert not dest.exists()
            dest.mkdir(parents=True)
            if len(clones) == 1:
                return _cp(128, "fatal: Failure when receiving data from the peer")
            return _cp(0)
        if "rev-parse" in cmd:
            return _cp(0, stdout="abc123\n")
        return _cp(0)

    monkeypatch.setattr(ic.subprocess, "run", fake_run)
    monkeypatch.setattr(ic, "_sleep", sleeps.append)
    repo_dir, sha = ic.clone_repo("2AMLogic/x", tmp_path / "cache", None)
    assert repo_dir == tmp_path / "cache" / "x"
    assert sha == "abc123"
    assert len(clones) == 2
    assert len(sleeps) == 1


def test_clone_repo_raises_after_all_attempts_fail(tmp_path, monkeypatch):
    clones = []

    def fake_run(cmd, **kwargs):
        clones.append(cmd)
        return _cp(128, "fatal: repository not found")

    monkeypatch.setattr(ic.subprocess, "run", fake_run)
    monkeypatch.setattr(ic, "_sleep", lambda s: None)
    with pytest.raises(
        ic.IngestError,
        match=r"git clone failed for 2AMLogic/x: fatal: repository not found",
    ):
        ic.clone_repo("2AMLogic/x", tmp_path / "cache", None)
    assert len(clones) == ic.GIT_NETWORK_ATTEMPTS


def test_clone_repo_retries_fetch_on_cached_path(tmp_path, monkeypatch):
    (tmp_path / "cache" / "x").mkdir(parents=True)
    fetches = []

    def fake_run(cmd, **kwargs):
        if "fetch" in cmd:
            fetches.append(cmd)
            return _cp(1, "transient") if len(fetches) == 1 else _cp(0)
        if "rev-parse" in cmd:
            return _cp(0, stdout="def456\n")
        return _cp(0)

    monkeypatch.setattr(ic.subprocess, "run", fake_run)
    monkeypatch.setattr(ic, "_sleep", lambda s: None)
    _, sha = ic.clone_repo("2AMLogic/x", tmp_path / "cache", None)
    assert sha == "def456"
    assert len(fetches) == 2


# --------------------------------------------------------------------------- #
# Integration: real network + gh CLI
# --------------------------------------------------------------------------- #


# Candidates for the "real private canary" integration fixture below, per
# `blocks/README.md`'s "still-private canaries" list. Deliberately not a
# single hardcoded repo: any one of these graduates to public on its own
# lifecycle schedule (that is the point of the pipeline), so this test picks
# whichever candidate is *actually* still private right now rather than
# hard-depending on one repo's mutable visibility state (see #489).
_PRIVATE_CANARY_CANDIDATES = (
    "2AMLogic/gf180-trng",
    "2AMLogic/gf180-sar-adc",
    "2AMLogic/gf180-pll",
    "2AMLogic/gf180-temp-por",
    "2AMLogic/gf180-ldo",
)


def _try_repo_visibility(repo: str) -> str | None:
    """`ic.repo_visibility(repo)`, or `None` on any failure (e.g. no access).

    Used only to *select* a fixture repo from a candidate list -- an API
    error for one candidate (permissions, rate limit, etc.) should not fail
    the whole test, just rule that candidate out.
    """
    try:
        return ic.repo_visibility(repo)
    except ic.IngestError:
        return None


@_SKIP_NO_NETWORK
def test_gate_refuses_real_private_canary(tmp_path):
    repo = next(
        (r for r in _PRIVATE_CANARY_CANDIDATES if _try_repo_visibility(r) == "private"),
        None,
    )
    if repo is None:
        pytest.skip(
            "no candidate in _PRIVATE_CANARY_CANDIDATES is currently private "
            "(all have gone public) -- see #489; this is a fixture-"
            "availability gap, not a gate-logic failure, and does not "
            "exercise the real-network private-repo path right now"
        )

    blocks_dir = tmp_path / "blocks"
    with pytest.raises(ic.IngestError, match=re.escape(repo.split("/")[-1])):
        ic.ingest(
            repo,
            blocks_dir=blocks_dir,
            cache_dir=tmp_path / "cache",
        )
    assert not blocks_dir.exists()


@_SKIP_NO_NETWORK
@pytest.mark.parametrize("repo", ["2AMLogic/gf180-bandgap", "2AMLogic/sky130-bandgap"])
def test_full_ingest_real_public_canary_with_layout(tmp_path, repo):
    """Both wave-1 canaries have a real, committed layout GDS as of issue
    #896 -- this exercises `find_layout_gds` -> stage -> render against
    each repo's actual current directory shape (sky130-bandgap's
    `reports/LATEST` pointer, gf180-bandgap's flatter `layout/<block>/`),
    not just the synthetic fixture in `test_gds_found_upgrades_to_ok_status`.
    """
    blocks_dir = tmp_path / "blocks"
    layout = ic.ingest(repo, blocks_dir=blocks_dir, cache_dir=tmp_path / "cache")

    slug = repo.split("/")[-1]
    out_path = blocks_dir / slug / "output" / "layout.json"
    assert out_path.is_file()
    on_disk = json.loads(out_path.read_text())
    assert on_disk == layout

    assert layout["schema_version"] == 1
    assert layout["slug"] == slug
    assert layout["source"]["repo"] == repo
    assert len(layout["source"]["ref"]) == 40  # a full git sha
    assert layout["downloadable"] is True
    # Both wave-1 canaries ship a Target specification table.
    assert "spec_summary" in layout
    assert layout["spec_summary"]["rows"]

    # Both wave-1 canaries have a real routed/composed layout committed as
    # of issue #896 -- this is the "ok"/"partial" metrics path, not the
    # pre-layout sim-evidence-card path.
    assert layout["status"] in ("ok", "partial")
    assert layout["layer_count"] > 0
    assert layout["layout_file"]
    staged_gds = blocks_dir / slug / "output" / layout["layout_file"]
    assert staged_gds.is_file()
    # Issue #942: the overview composite, at least one per-layer render
    # (labeled with a human-readable name -- never the bare `67_20`-style
    # filename stem, see the module's `_render_label`), and a zoomed
    # "center crop" composite (issue #673's `--bbox`) are all attached.
    renders = layout["renders"]
    assert renders["overview"] == "renders/overview.png"
    assert (blocks_dir / slug / "output" / "renders" / "overview.png").is_file()
    per_layer = {
        k: v for k, v in renders.items() if k not in ("overview", "center_crop")
    }
    assert per_layer
    assert not any(re.fullmatch(r"\d+_\d+", key) for key in per_layer)
    assert renders["center_crop"] == "renders/center_crop/overview.png"
    assert (
        blocks_dir / slug / "output" / "renders" / "center_crop" / "overview.png"
    ).is_file()
    # source.path records exactly which file within the source repo this
    # came from, not just "somewhere in the repo".
    assert layout["source"]["path"].endswith(layout["layout_file"])


# --------------------------------------------------------------------------- #
# Manifest mode (issue #4565)
# --------------------------------------------------------------------------- #


def _write_manifest(tmp_path, entries):
    path = tmp_path / "canaries.json"
    path.write_text(json.dumps(entries))
    return path


def _entry(name, ref=None):
    return {"repo": f"2AMLogic/{name}", "slug": name, "pdk": "sky130", "ref": ref}


def _fake_ingest(failing=()):
    calls = []

    def fake(repo, **kwargs):
        calls.append((repo, kwargs))
        if repo in failing:
            raise ic.IngestError(f"{repo} is not public")
        return {"slug": kwargs["slug"], "status": "ok"}

    return fake, calls


def test_manifest_all_ok(tmp_path, monkeypatch, capsys):
    fake, calls = _fake_ingest()
    monkeypatch.setattr(ic, "ingest", fake)
    manifest = _write_manifest(
        tmp_path, [_entry("sky130-a"), _entry("sky130-b", "abc")]
    )
    assert ic.main(["--manifest", str(manifest), "--dry-run"]) == 0
    assert [c[0] for c in calls] == ["2AMLogic/sky130-a", "2AMLogic/sky130-b"]
    assert calls[1][1]["ref"] == "abc"
    assert calls[1][1]["pdk"] == "sky130"
    assert "sky130-a: would write" in capsys.readouterr().out


def test_manifest_one_private_does_not_stop_others(tmp_path, monkeypatch, capsys):
    fake, calls = _fake_ingest(failing={"2AMLogic/sky130-a"})
    monkeypatch.setattr(ic, "ingest", fake)
    manifest = _write_manifest(tmp_path, [_entry("sky130-a"), _entry("sky130-b")])
    assert ic.main(["--manifest", str(manifest), "--dry-run"]) == 1
    assert len(calls) == 2
    captured = capsys.readouterr()
    assert "sky130-a: FAILED" in captured.err
    assert "sky130-b: would write" in captured.out


def test_manifest_gate_refusal_is_reported_and_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(ic, "repo_visibility", lambda repo: "private")
    blocks_dir = tmp_path / "blocks"
    manifest = _write_manifest(tmp_path, [_entry("sky130-a")])
    rc = ic.main(
        [
            "--manifest",
            str(manifest),
            "--blocks-dir",
            str(blocks_dir),
            "--cache-dir",
            str(tmp_path / "cache"),
        ]
    )
    assert rc == 1
    assert not blocks_dir.exists()


def test_manifest_one_failing_unexpected_ingest_error(tmp_path, monkeypatch):
    def fake(repo, **kwargs):
        if repo.endswith("sky130-b"):
            raise ic.IngestError("clone failed")
        return {"slug": kwargs["slug"], "status": "ok"}

    monkeypatch.setattr(ic, "ingest", fake)
    manifest = _write_manifest(tmp_path, [_entry("sky130-a"), _entry("sky130-b")])
    results = ic.ingest_manifest(ic.load_manifest(manifest))
    assert [r[2] for r in results] == [None, "clone failed"]


def test_manifest_empty_is_ok(tmp_path):
    manifest = _write_manifest(tmp_path, [])
    assert ic.main(["--manifest", str(manifest), "--dry-run"]) == 0


def test_manifest_duplicate_slugs_rejected(tmp_path):
    manifest = _write_manifest(tmp_path, [_entry("sky130-a"), _entry("sky130-a")])
    with pytest.raises(ic.IngestError, match="duplicate slug"):
        ic.load_manifest(manifest)
    assert ic.main(["--manifest", str(manifest)]) == 1


def test_manifest_malformed_rejected(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("{}")
    with pytest.raises(ic.IngestError):
        ic.load_manifest(bad)
    with pytest.raises(ic.IngestError):
        ic.load_manifest(tmp_path / "missing.json")


def test_repo_and_manifest_are_exclusive(tmp_path):
    manifest = _write_manifest(tmp_path, [])
    with pytest.raises(SystemExit):
        ic.main(["--manifest", str(manifest), "--repo", "2AMLogic/x"])
    with pytest.raises(SystemExit):
        ic.main([])


def test_shipped_manifest_is_valid_and_forge_derived():
    entries = ic.load_manifest(
        Path(__file__).parent.parent / "blocks" / "canaries.json"
    )
    slugs = [e["slug"] for e in entries]
    assert {"gf180-bandgap", "sky130-bandgap"} <= set(slugs)
    assert slugs == sorted(slugs)
    for e in entries:
        assert e["repo"] == f"2AMLogic/{e['slug']}"
        assert e["slug"].startswith(tuple(ic.CANARY_PDK_PREFIXES))


def test_rewrite_over_unchanged_content_keeps_file(tmp_path, monkeypatch):
    """Idempotency: only `generated_at` differs -> file left untouched."""
    monkeypatch.setattr(ic, "assert_public_repo", lambda repo: None)
    monkeypatch.setattr(ic, "clone_repo", lambda repo, cache, ref: (tmp_path, "sha1"))
    stamp = iter(["t1", "t2"])
    monkeypatch.setattr(
        ic,
        "build_layout_json",
        lambda *a, **k: {"slug": "x", "status": "ok", "generated_at": next(stamp)},
    )
    blocks = tmp_path / "blocks"
    ic.ingest("2AMLogic/x", blocks_dir=blocks, cache_dir=tmp_path / "c")
    before = (blocks / "x/output/layout.json").read_text()
    ic.ingest("2AMLogic/x", blocks_dir=blocks, cache_dir=tmp_path / "c")
    assert (blocks / "x/output/layout.json").read_text() == before


# --------------------------------------------------------------------------- #
# Manifest drift check / sync (issue #4642)
# --------------------------------------------------------------------------- #


def test_check_manifest_clean(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(ic, "list_public_repos", lambda *a: ["sky130-a", "docs"])
    manifest = _write_manifest(tmp_path, [_entry("sky130-a")])
    assert ic.main(["--check-manifest", "--manifest", str(manifest)]) == 0


def test_check_manifest_missing_public_canary(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(ic, "list_public_repos", lambda *a: ["sky130-a", "sky130-b"])
    manifest = _write_manifest(tmp_path, [_entry("sky130-a")])
    assert ic.main(["--check-manifest", "--manifest", str(manifest)]) == 1
    assert "2AMLogic/sky130-b is not in the manifest" in capsys.readouterr().err


def test_check_manifest_listed_repo_no_longer_public(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(ic, "list_public_repos", lambda *a: ["sky130-a"])
    manifest = _write_manifest(tmp_path, [_entry("sky130-a"), _entry("sky130-b")])
    assert ic.main(["--check-manifest", "--manifest", str(manifest)]) == 1
    assert "2AMLogic/sky130-b is no longer public" in capsys.readouterr().err


def test_check_manifest_forge_failure_is_not_a_pass(tmp_path, monkeypatch):
    def boom(*a):
        raise ic.IngestError("gh failed")

    monkeypatch.setattr(ic, "list_public_repos", boom)
    manifest = _write_manifest(tmp_path, [_entry("sky130-a")])
    assert ic.main(["--check-manifest", "--manifest", str(manifest)]) == 1


def test_sync_manifest_keeps_pins_and_maps_pdk(tmp_path, monkeypatch):
    monkeypatch.setattr(
        ic,
        "list_public_repos",
        lambda *a: ["sky130-a", "asap7-x", "gf180-y", "sg13cmos5l-z", "other"],
    )
    manifest = _write_manifest(tmp_path, [_entry("sky130-a", "abc")])
    assert ic.main(["--sync-manifest", "--manifest", str(manifest)]) == 0
    got = {e["slug"]: e for e in json.loads(manifest.read_text())}
    assert set(got) == {"sky130-a", "asap7-x", "gf180-y", "sg13cmos5l-z"}
    assert got["sky130-a"]["ref"] == "abc"
    assert got["gf180-y"]["pdk"] == "gf180mcu"
    assert got["asap7-x"]["pdk"] is None
