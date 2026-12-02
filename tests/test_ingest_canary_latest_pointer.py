"""`reports/LATEST` pointer resolution in `scripts/ingest-canary.py`'s
`find_layout_gds` (issue #8586).

The pointer strategy used to walk every `<block>/reports/LATEST` under the
search dir and return the first run that yielded a strict-mode GDS, so a
block whose own pointer named a GDS-less run silently fell through to a
sibling block's run -- on `2AMLogic/sky130-bandgap` a refresh would have
staged `layout/trivial-cell/`'s `trivial_mos_array.gds` as the bandgap's
layout, status `ok`. The first pointer that resolves is now final. The
unit tests build the pointer fixtures synthetically in `tmp_path`; the
last one runs the real sky130-bandgap ingest, whose live shape is the
filed case.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from test_ingest_canary import _SKIP_NO_NETWORK, _make_layout, ic


def _write_latest_pointer(reports_dir: Path, run_name: str) -> Path:
    """Create `reports_dir/LATEST` naming `run_name` -- sky130-bandgap's
    plain-text pointer convention (not a symlink)."""
    reports_dir.mkdir(parents=True, exist_ok=True)
    pointer = reports_dir / "LATEST"
    pointer.write_text(run_name + "\n")
    return pointer


def _make_run(layout_dir: Path, block: str, *gds_names: str) -> Path:
    """Create `layout_dir/<block>/reports/<run>/` holding (empty)
    `gds_names`, with the block's `LATEST` pointer naming it. `block=""` is
    the `d/reports/LATEST` case. Sorted block names decide which pointer
    `_find_via_latest_pointer` visits first."""
    run = layout_dir / block / "reports" / "20260811-221633-a0ee5e7"
    run.mkdir(parents=True)
    for name in gds_names:
        (run / name).touch()
    _write_latest_pointer(run.parent, run.name)
    return run


def test_gds_less_first_pointer_does_not_fall_through_to_sibling(tmp_path):
    """The first (sorted) pointer names an existing run holding no GDS; the
    second a sibling block's run with a usable GDS. The first resolvable
    pointer is final, so the block's answer is `None` -- never the sibling's
    layout."""
    layout_dir = tmp_path / "repo" / "layout"
    _make_run(layout_dir, "bandgap-core")
    _make_run(layout_dir, "trivial-cell", "trivial_mos_array.gds")

    assert ic.find_layout_gds(tmp_path / "repo") is None


def test_gds_less_first_pointer_yields_in_design_status(tmp_path):
    """End to end: the filed sky130-bandgap shape produces the pre-layout
    card (`IN_DESIGN_STATUS`, nothing staged), not an `ok` card rendering a
    sibling block's layout."""
    layout_dir = tmp_path / "repo" / "layout"
    _make_run(layout_dir, "bandgap-core")
    sibling_run = _make_run(layout_dir, "trivial-cell", "trivial_mos_array.gds")
    _make_layout().write(str(sibling_run / "trivial_mos_array.gds"))

    block_dir = tmp_path / "blocks" / "sky130-bandgap"
    layout = ic.build_layout_json(
        tmp_path / "repo",
        repo="2AMLogic/sky130-bandgap",
        ref="deadbeef",
        slug="sky130-bandgap",
        block_dir=block_dir,
    )
    assert layout["status"] == ic.IN_DESIGN_STATUS
    assert "layout_file" not in layout
    assert layout["source"]["path"] == "."
    assert not (block_dir / "output").exists()


def test_inner_only_first_pointer_is_final(tmp_path):
    """Strict mode refuses a lone `*_inner.gds`; that refusal is the block's
    answer (`None`), not a reason to continue on to a sibling's pointer."""
    layout_dir = tmp_path / "repo" / "layout"
    _make_run(layout_dir, "bandgap-core", "bandgap_core_inner.gds")
    _make_run(layout_dir, "trivial-cell", "trivial_mos_array.gds")

    assert ic.find_layout_gds(tmp_path / "repo") is None


@pytest.mark.parametrize("pointer_text", ["", "20260101-000000-missing"])
def test_unresolvable_pointer_is_skipped(tmp_path, pointer_text):
    """An empty pointer, or one naming a missing run directory, says nothing
    about the block -- it is still skipped so a later valid pointer
    resolves (pins the pre-#8586 behaviour)."""
    layout_dir = tmp_path / "repo" / "layout"
    _write_latest_pointer(layout_dir / "aaa-stale" / "reports", pointer_text)
    valid_run = _make_run(layout_dir, "zzz-valid", "block.gds")

    assert ic.find_layout_gds(tmp_path / "repo") == valid_run / "block.gds"


def test_single_pointer_run_prefers_routed_gds(tmp_path):
    """The single-pointer sky130-bandgap shape: a run holding a sub-block
    export alongside the assembled block still resolves to the `*_routed*`
    file (which sorts *after* the sub-block, so this pins the preference,
    not alphabetical order)."""
    layout_dir = tmp_path / "repo" / "layout"
    run = _make_run(
        layout_dir, "bandgap-core", "amp_input_pair.gds", "bandgap_core_routed.gds"
    )

    assert ic.find_layout_gds(tmp_path / "repo") == run / "bandgap_core_routed.gds"


@pytest.mark.parametrize("root_has_gds", [True, False])
def test_root_pointer_precedes_block_pointers(tmp_path, root_has_gds):
    """`d/reports/LATEST` is tried before any `d/<block>/reports/LATEST`, and
    once it resolves to an existing run it is final -- whether or not that
    run holds a usable GDS."""
    layout_dir = tmp_path / "repo" / "layout"
    root_gds = ("top.gds",) if root_has_gds else ()
    root_run = _make_run(layout_dir, "", *root_gds)
    _make_run(layout_dir, "bandgap-core", "bandgap_core_routed.gds")

    expected = root_run / "top.gds" if root_has_gds else None
    assert ic.find_layout_gds(tmp_path / "repo") == expected


@_SKIP_NO_NETWORK
def test_live_sky130_bandgap_gds_less_pointer_is_not_borrowed(tmp_path):
    """The live filed case: `2AMLogic/sky130-bandgap`'s own current run
    (`layout/bandgap-core/reports/LATEST` -> `20261124-181030-d436ab4c`) is
    GDS-less while the later-sorted `layout/trivial-cell/` pointer names a
    run holding `trivial_mos_array.gds` (as of #8586, 2026-12-02). The card
    must be the honest pre-layout one with no GDS staged; before #8586 this
    ingest rendered the MOS array as the bandgap with status `ok`. When the
    bandgap core gains a GDS-bearing run again, flip this to the `"ok"` path
    and refresh `blocks/sky130-bandgap/output/layout.json`."""
    blocks_dir = tmp_path / "blocks"
    layout = ic.ingest(
        "2AMLogic/sky130-bandgap", blocks_dir=blocks_dir, cache_dir=tmp_path / "cache"
    )

    assert layout["status"] == ic.IN_DESIGN_STATUS
    assert "layout_file" not in layout
    assert layout["source"]["path"] == "."
    assert not list((blocks_dir / "sky130-bandgap" / "output").glob("*.gds"))
