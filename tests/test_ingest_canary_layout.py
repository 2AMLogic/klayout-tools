"""Discovery and layout counts for the canary gallery."""

from __future__ import annotations

import gzip
import json
import shutil
from pathlib import Path
from typing import Any

import klayout.db as kdb
import pytest

from ingest_canary_helpers import _entry, _write_manifest, ic

# --------------------------------------------------------------------------- #
# GDS discovery: check-control trees never win (issue #8578)
# --------------------------------------------------------------------------- #


def _write_gds(path: Path, cell: str = "TOP") -> Path:
    layout = kdb.Layout()
    top = layout.create_cell(cell)
    top.shapes(layout.layer(1, 0)).insert(kdb.Box(0, 0, 10, 10))
    path.parent.mkdir(parents=True, exist_ok=True)
    layout.write(str(path))
    return path


def _write_gz_gds(path: Path, cell: str = "TOP") -> Path:
    plain = path.with_suffix("")
    _write_gds(plain, cell)
    path.parent.mkdir(parents=True, exist_ok=True)
    with plain.open("rb") as src, gzip.open(path, "wb") as dst:
        shutil.copyfileobj(src, dst)
    plain.unlink()
    return path


def _rel(found: Path | None, repo: Path) -> str | None:
    return None if found is None else str(found.relative_to(repo))


def test_find_layout_gds_erc_control_loses_to_library_gds(tmp_path):
    """Regression for sg13g2-stdcells (issue #8578): `layout/erc/controls/`
    holds an intentional ERC control, `missing-tie-nwell-inv1.gds`, that
    sorted ahead of the four real library cells under `layout/gds/`, so a
    successful render showed the wrong layout. Asserted by path, not just
    "not None"."""
    repo = tmp_path / "repo"
    _write_gds(
        repo / "layout/erc/controls/missing-tie-nwell-inv1.gds",
        "missing_tie_nwell_inv1",
    )
    _write_gds(repo / "layout/erc/controls/missing-tie-substrate-inv1.gds")
    for cell in ("sg13g2_inv_1", "sg13g2_inv_2", "sg13g2_inv_4", "sg13g2_nand2_1"):
        _write_gds(repo / f"layout/gds/{cell}.gds", cell)
    assert _rel(ic.find_layout_gds(repo), repo) == "layout/gds/sg13g2_inv_1.gds"


def test_find_layout_gds_skips_lvs_device_coverage_fixtures(tmp_path):
    """Regression for sg13g2-mixer (issue #8578): every stream under
    `layout/lvs-device-coverage/<device>/` is an LVS device-coverage fixture.
    The old exclusion list missed this directory, so the gallery rendered
    `cap_cmim.gds` (one device, one cell) as the mixer."""
    repo = tmp_path / "repo"
    for device in ("cap_cmim", "npn13G2", "rppd", "sg13_lv_nmos"):
        _write_gds(repo / f"layout/lvs-device-coverage/{device}/{device}.gds", device)
    _write_gds(repo / "layout/erc-records/npn_probe.gds")
    assert ic.find_layout_gds(repo) is None


def test_find_layout_gds_several_streams_prefers_die_top(tmp_path):
    """gf180-efuse-otp: `die_top.gds` alongside per-block exports and a
    `variant-2x2/` sub-tree -- the die is chosen (alphabetical first among
    non-`_routed` candidates, `die_top` < `efuse_otp_*` < `variant-2x2/`)."""
    repo = tmp_path / "repo"
    for rel in (
        "layout/efuse_otp_ctrl.gds",
        "layout/variant-2x2/efuse_otp_array.gds",
        "layout/die_top.gds",
        "layout/efuse_otp_array.gds",
    ):
        _write_gds(repo / rel)
    assert _rel(ic.find_layout_gds(repo), repo) == "layout/die_top.gds"


def test_find_layout_gds_accepts_gz_only_stream(tmp_path):
    """gf180-antifuse ships `layout/array_32x32/density/array_32x32.gds.gz`:
    a `.gds.gz` is a stream like any other (klayout reads it natively)."""
    repo = tmp_path / "repo"
    _write_gz_gds(repo / "layout/array_32x32/array_32x32.gds.gz")
    assert (
        _rel(ic.find_layout_gds(repo), repo) == "layout/array_32x32/array_32x32.gds.gz"
    )


def test_find_layout_gds_searches_outside_layout_dir(tmp_path):
    """A repo with no `layout/` falls back to `gds/`, then to the repo root
    (`flow/out/core.gds` is two levels down, inside the search bound)."""
    repo = tmp_path / "repo"
    _write_gds(repo / "flow/out/core.gds")
    assert _rel(ic.find_layout_gds(repo), repo) == "flow/out/core.gds"
    _write_gds(repo / "gds/top.gds")
    assert _rel(ic.find_layout_gds(repo), repo) == "gds/top.gds"


# --------------------------------------------------------------------------- #
# With/without-layout counts line (issue #8578)
# --------------------------------------------------------------------------- #


def _write_block(blocks: Path, slug: str, **fields: Any) -> None:
    out = blocks / slug / "output"
    out.mkdir(parents=True)
    (out / "layout.json").write_text(json.dumps({"slug": slug, **fields}))


@pytest.mark.parametrize(
    ("directory", "eligible"),
    [
        ("output-stage", True),
        ("lvs-clean", True),
        ("gds", True),
        ("fixtures", False),
        ("drc", False),
        ("lvs", False),
        ("erc", False),
        ("controls", False),
        ("renders", False),
        ("output", False),
        ("lvs-device-coverage", False),
        ("lvs-recheck", False),
        ("lvs-records", False),
        ("erc-reports", False),
        ("erc-records", False),
    ],
)
def test_directory_names_in_discovery_and_inventory(tmp_path, directory, eligible):
    repo = tmp_path / "repo"
    relative = f"layout/{directory}/top.gds"
    stream = _write_gds(repo / relative)
    assert ic.find_layout_gds(repo) == (stream if eligible else None)

    blocks = tmp_path / "blocks"
    _write_block(blocks, "block", layout_file="top.gds", source={"path": relative})
    assert ic.layout_counts(blocks, [_entry("block")]) == (
        (1, 0) if eligible else (0, 1)
    )


@pytest.mark.parametrize("name", ["layout_smoke.gds.gz", "negative-control.oas"])
def test_inventory_excludes_control_by_recorded_source_name(tmp_path, name):
    source = {"path": f"layout/records/run/{name}"}
    _write_block(tmp_path, "block", layout_file="staged.gds", source=source)
    assert ic.layout_counts(tmp_path, [_entry("block")]) == (0, 1)


def test_layout_counts_control_path_is_without_and_pointer_run_is_with(tmp_path):
    """The counts rule: the card names a stream (`source.path`, or
    `layout_file` in older metadata) not reached through an excluded
    directory -- so a block staged from a check-control tree before the
    selector fix counts as without, not with. The one
    directory allowed in a staged source is `reports/` because pointed
    layouts such as sky130-bandgap are staged from those runs. Unreadable
    JSON is without."""
    blocks = tmp_path / "blocks"
    _write_block(
        blocks, "gf180-buck", layout_file="buck.gds", source={"path": "layout/buck.gds"}
    )
    _write_block(
        blocks,
        "sky130-bandgap",
        layout_file="bandgap_core_routed.gds",
        source={
            "path": (
                "layout/bandgap-core/reports/20260923-070209-dbd57a9/"
                "bandgap_core_routed.gds"
            )
        },
    )
    _write_block(
        blocks, "sky130_fd_sc_hd__inv_1", layout_file="sky130_fd_sc_hd__inv_1.gds"
    )
    _write_block(
        blocks,
        "sg13g2-stdcells",
        layout_file="missing-tie-nwell-inv1.gds",
        source={"path": "layout/erc/controls/missing-tie-nwell-inv1.gds"},
    )
    _write_block(
        blocks,
        "sg13g2-mixer",
        layout_file="cap_cmim.gds",
        source={"path": "layout/lvs-device-coverage/cap_cmim/cap_cmim.gds"},
    )
    _write_block(blocks, "sky130-npu", source={"path": "."}, status=ic.IN_DESIGN_STATUS)
    broken = blocks / "broken" / "output"
    broken.mkdir(parents=True)
    (broken / "layout.json").write_text("{not json")
    slugs = [
        "gf180-buck",
        "sky130-bandgap",
        "sky130_fd_sc_hd__inv_1",
        "sg13g2-stdcells",
        "sg13g2-mixer",
        "sky130-npu",
        "broken",
        "never-ingested",
    ]
    _write_block(blocks, "outside-manifest", layout_file="unlisted.gds")
    assert ic.layout_counts(blocks, [_entry(slug) for slug in slugs]) == (3, 5)


def test_check_manifest_prints_layout_counts(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(ic, "list_public_repos", lambda *a: ["sky130-a", "sky130-new"])
    blocks = tmp_path / "blocks"
    _write_block(
        blocks, "sky130-a", layout_file="a.gds", source={"path": "layout/a.gds"}
    )
    _write_block(blocks, "sky130-b", source={"path": "."})
    manifest = _write_manifest(tmp_path, [_entry("sky130-a"), _entry("sky130-new")])
    assert (
        ic.main(
            [
                "--check-manifest",
                "--manifest",
                str(manifest),
                "--blocks-dir",
                str(blocks),
            ]
        )
        == 0
    )
    assert "ingest-canary: with layout: 1, without layout: 1" in capsys.readouterr().out
