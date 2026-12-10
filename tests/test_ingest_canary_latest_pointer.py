"""`reports/LATEST` pointer resolution in `scripts/ingest-canary.py`'s
`find_layout_gds` (issue #8586).

The pointer strategy used to walk every `<block>/reports/LATEST` under the
search dir and return the first run that yielded a strict-mode GDS, so a
block whose own pointer named a GDS-less run silently fell through to a
sibling block's run -- on `2AMLogic/sky130-bandgap` a refresh would have
staged `layout/trivial-cell/`'s `trivial_mos_array.gds` as the bandgap's
layout, status `ok`. The first pointer that resolves is now final -- and a
*refresh* tries first the pointer of the component its existing card's
`source.path` records (`scripts/_canary_pointer.py`), because sorted order
alone would make `sky130-sar-adc`'s refresh drop the sequencer layout it
ships: `cdac-array/` (sub-block exports only, no strict pick) sorts ahead of
`sar-sequencer/`. The unit tests build the pointer fixtures synthetically in
`tmp_path`; the live tests ingest the real sky130-bandgap (fresh directory
and shipped card) and sky130-sar-adc (shipped card) at pinned upstream
revisions, so they stay reproducible as the upstream repos move on. Their
`gh api` visibility read is retried on a transient 503/504 (issue #9723; see
`test_ingest_canary_visibility_retry.py`).
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from ingest_canary_helpers import retry_transient_visibility
from klayout_tools._provenance import content_hash
from test_ingest_canary import _SKIP_NO_NETWORK, _make_layout, ic

REPO_ROOT = Path(__file__).parent.parent
SAR_CARD_SOURCE = (
    "layout/sar-sequencer/reports/20261021-104530-ddc1d72/sar_sequencer.gds"
)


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
    the search visits first."""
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


def _card_text(source_path, repo="2AMLogic/some-block") -> str:
    return json.dumps({"source": {"repo": repo, "ref": "old", "path": source_path}})


def _write_card(block_dir: Path, source_path: str, repo: str) -> None:
    """Stage the `output/layout.json` an earlier ingest left for the block --
    only the `source` record a refresh reads."""
    (block_dir / "output").mkdir(parents=True)
    (block_dir / "output" / "layout.json").write_text(_card_text(source_path, repo))


def _sar_repo(tmp_path: Path) -> Path:
    """`sky130-sar-adc`'s shape: `cdac-array/`'s run holds two sub-block
    exports (strict mode picks neither) and sorts ahead of `sar-sequencer/`'s
    run, which holds the real layout. Returns the sequencer's run."""
    layout_dir = tmp_path / "repo" / "layout"
    _make_run(layout_dir, "cdac-array", "cdac_array.gds", "cdac_unit_cell.gds")
    run = _make_run(layout_dir, "sar-sequencer", "sar_sequencer.gds")
    _make_layout().write(str(run / "sar_sequencer.gds"))
    return run


def _build(tmp_path: Path, slug: str) -> dict:
    return ic.build_layout_json(
        tmp_path / "repo",
        repo=f"2AMLogic/{slug}",
        ref="deadbeef",
        slug=slug,
        block_dir=tmp_path / "blocks" / slug,
        dry_run=True,
    )


def test_refresh_keeps_the_component_its_card_records(tmp_path):
    """The existing SAR card names the sequencer, so its refresh follows the
    sequencer's current pointer even though CDAC's GDS-less pointer sorts
    first."""
    run = _sar_repo(tmp_path)
    _write_card(
        tmp_path / "blocks" / "sky130-sar-adc",
        SAR_CARD_SOURCE,
        "2AMLogic/sky130-sar-adc",
    )

    layout = _build(tmp_path, "sky130-sar-adc")

    assert layout["status"] == "ok"
    assert layout["layout_file"] == "sar_sequencer.gds"
    expected = (run / "sar_sequencer.gds").relative_to(tmp_path / "repo")
    assert layout["source"]["path"] == str(expected)


def test_first_ingest_keeps_the_sorted_first_pointer_rule(tmp_path):
    """No card records a component yet, so the same repo resolves by sorted
    order: `cdac-array/`'s pointer is the first that resolves and is final."""
    _sar_repo(tmp_path)

    layout = _build(tmp_path, "sky130-sar-adc")

    assert layout["status"] == ic.IN_DESIGN_STATUS
    assert "layout_file" not in layout


def test_refresh_of_a_gds_less_component_does_not_borrow_a_sibling(
    tmp_path, monkeypatch
):
    """The bandgap card names `bandgap-core/`, whose current run holds no
    GDS. A sibling that sorts *ahead* of it and has a usable GDS must not be
    borrowed: the recorded component's pointer is authoritative both ways."""
    layout_dir = tmp_path / "repo" / "layout"
    sibling = _make_run(layout_dir, "aaa-trivial-cell", "trivial_mos_array.gds")
    _make_layout().write(str(sibling / "trivial_mos_array.gds"))
    core = _make_run(layout_dir, "bandgap-core")
    _write_card(
        tmp_path / "blocks" / "sky130-bandgap",
        "layout/bandgap-core/reports/20260923-070209-dbd57a9/bandgap_core_routed.gds",
        "2AMLogic/sky130-bandgap",
    )

    monkeypatch.setattr(ic, "repo_visibility", lambda repo: "public")
    monkeypatch.setattr(ic, "repo_description", lambda repo: None)
    monkeypatch.setattr(
        ic, "clone_repo", lambda repo, cache, ref: (layout_dir.parent, ref)
    )
    blocks = tmp_path / "blocks"
    card = blocks / "sky130-bandgap" / "output" / "layout.json"
    for _ in range(2):
        layout = ic.ingest("2AMLogic/sky130-bandgap", blocks_dir=blocks, ref="deadbeef")
        assert json.loads(card.read_text()) == layout
        assert layout["status"] == ic.IN_DESIGN_STATUS
        assert "layout_file" not in layout
        assert layout["source"]["path"] == "."
    assert not list(card.parent.glob("*.gds"))
    _make_layout().write(str(core / "core.gds"))
    restored = ic.ingest("2AMLogic/sky130-bandgap", blocks_dir=blocks, ref="deadbeef")
    assert restored["status"] == "ok"
    assert restored["source"]["path"] == str(
        (core / "core.gds").relative_to(layout_dir.parent)
    )
    assert "component" not in restored["source"]


@pytest.mark.parametrize("component", ["gds/desired", "."])
def test_recorded_run_precedes_a_layout_pointer_in_another_root(tmp_path, component):
    repo = tmp_path / "repo"
    _make_run(repo / "layout", "sibling", "sibling.gds")
    desired = _make_run(repo / component, "", "desired.gds")
    _make_layout().write(str(desired / "desired.gds"))
    slug = "some-block"
    _write_card(
        tmp_path / "blocks" / slug,
        f"{component}/reports/old/desired.gds",
        f"2AMLogic/{slug}",
    )

    card = _build(tmp_path, slug)

    assert card["status"] == "ok"
    assert card["source"]["path"] == str((desired / "desired.gds").relative_to(repo))


@pytest.mark.parametrize("fallback", ["flat", "other-root"])
def test_empty_recorded_run_precedes_all_fallbacks(tmp_path, fallback):
    repo = tmp_path / "repo"
    _make_run(repo / "layout", "bandgap-core")
    if fallback == "flat":
        sibling = repo / "layout" / "aaa-sibling"
        sibling.mkdir()
    else:
        sibling = _make_run(repo / "gds", "aaa-sibling")
    _make_layout().write(str(sibling / "sibling.gds"))
    slug = "some-block"
    _write_card(
        tmp_path / "blocks" / slug,
        "layout/bandgap-core/reports/old/core.gds",
        f"2AMLogic/{slug}",
    )

    card = _build(tmp_path, slug)

    assert card["status"] == ic.IN_DESIGN_STATUS
    assert "layout_file" not in card


@pytest.mark.parametrize("pointer_text", [None, "20260101-000000-missing"])
def test_preferred_pointer_that_does_not_resolve_is_skipped(tmp_path, pointer_text):
    """`prefer` only reorders: a recorded component that is gone (no pointer)
    or whose pointer names a missing run says nothing about the block, so the
    usual order resolves."""
    layout_dir = tmp_path / "repo" / "layout"
    if pointer_text is not None:
        _write_latest_pointer(layout_dir / "gone" / "reports", pointer_text)
    valid_run = _make_run(layout_dir, "zzz-valid", "block.gds")

    found = ic.find_layout_gds(tmp_path / "repo", prefer=layout_dir / "gone")

    assert found == valid_run / "block.gds"


def test_preferred_pointer_outranks_the_root_pointer(tmp_path):
    layout_dir = tmp_path / "repo" / "layout"
    _make_run(layout_dir, "", "top.gds")
    run = _make_run(layout_dir, "bandgap-core", "bandgap_core_routed.gds")

    found = ic.find_layout_gds(tmp_path / "repo", prefer=layout_dir / "bandgap-core")

    assert found == run / "bandgap_core_routed.gds"


@pytest.mark.parametrize(
    ("card", "component"),
    [
        (_card_text(SAR_CARD_SOURCE), "layout/sar-sequencer"),
        (_card_text("layout/reports/20260811/top.gds"), "layout"),
        (_card_text("reports/20260811/top.gds"), ""),
        (_card_text("."), None),  # a sim-evidence card
        (_card_text("layout/bandgap_top/bandgap_top.gds"), None),  # flat shape
        (_card_text(SAR_CARD_SOURCE, repo="2AMLogic/another-repo"), None),
        (_card_text(3), None),
        (json.dumps({"slug": "some-block"}), None),
        ("[]", None),
        ("not json", None),
        (None, None),  # no card at all
    ],
)
def test_recorded_component(tmp_path, card, component):
    block_dir = tmp_path / "blocks" / "some-block"
    if card is not None:
        (block_dir / "output").mkdir(parents=True)
        (block_dir / "output" / "layout.json").write_text(card)
    repo_dir = tmp_path / "repo"

    found = ic.recorded_component(repo_dir, block_dir, "2AMLogic/some-block")

    assert found == (None if component is None else repo_dir / component)


def test_resolved_gds_less_run_precedes_the_layout_evidence_archive(tmp_path):
    """The passing-evidence archive is the last resort when no pointer
    resolves. A pointer that resolves to a run with no stream is already the
    block's answer, so the archive is not borrowed for it."""
    repo = tmp_path / "repo"
    pointer = _make_run(repo / "layout", "bandgap-core").parent / "LATEST"
    archive = repo / "verification/records/gds-signoff/artifacts/20261011-a/top.gds"
    archive.parent.mkdir(parents=True)
    _make_layout().write(str(archive))
    evidence = repo / "manifests/evidence/layout-gds.json"
    evidence.parent.mkdir(parents=True)
    evidence.write_text(
        json.dumps(
            {
                "status": "pass",
                "provenance": {
                    "input": {
                        "path": {
                            "scope": "repo",
                            "path": archive.relative_to(repo).as_posix(),
                        },
                        "content_hash": content_hash(str(archive)),
                    }
                },
            }
        )
    )

    assert ic.find_layout_gds(repo) is None
    pointer.unlink()
    assert ic.find_layout_gds(repo) == archive


# Immutable upstream revisions the live tests pin. In sky130-bandgap's, the
# `layout/bandgap-core/` run is GDS-less while the later-sorted
# `layout/trivial-cell/` run holds `trivial_mos_array.gds` (the #8586 shape);
# in sky130-sar-adc's, `layout/cdac-array/`'s run holds only sub-block
# exports and sorts ahead of `layout/sar-sequencer/`'s layout.
BANDGAP_GDS_LESS_REF = "5ad773ef1af68f55f5084412b6b672cd036bebe6"
SAR_CDAC_FIRST_REF = "a0a8c201b9b940f5f5bc66b3602ef346cc7a57c7"


@pytest.fixture(scope="module")
def canary_cache(tmp_path_factory):
    """One clone cache for the live tests (a fetch, not a re-clone, after the
    first)."""
    return tmp_path_factory.mktemp("canary-cache")


def _stage_shipped_card(blocks_dir: Path, slug: str) -> None:
    """Copy the card this repo ships for `slug` into a scratch blocks dir."""
    output = blocks_dir / slug / "output"
    output.mkdir(parents=True)
    shutil.copy(REPO_ROOT / "blocks" / slug / "output" / "layout.json", output)


@pytest.fixture
def transient_visibility_retry(monkeypatch):
    """The live cases re-read a visibility `gh api` refused with a transient
    `(HTTP 503)` / `(HTTP 504)` instead of failing the leg (issue #9723).
    `scripts/ingest-canary.py`'s own gate stays single-read: the retry exists
    only where a test asks for it."""
    monkeypatch.setattr(
        ic, "repo_visibility", retry_transient_visibility(ic.repo_visibility)
    )


@_SKIP_NO_NETWORK
@pytest.mark.parametrize("shipped_card", [False, True], ids=["fresh", "refresh"])
def test_live_sky130_bandgap_gds_less_pointer_is_not_borrowed(
    tmp_path, canary_cache, shipped_card, transient_visibility_retry
):
    """The live filed case: at `BANDGAP_GDS_LESS_REF`, sky130-bandgap's own
    run (`layout/bandgap-core/reports/LATEST` -> `20261124-181030-d436ab4c`)
    is GDS-less while the later-sorted `layout/trivial-cell/` pointer names a
    run holding `trivial_mos_array.gds`. Both a fresh directory and a refresh
    of the shipped card (which records `bandgap-core`) must give the honest
    pre-layout card with no GDS staged; before #8586 this ingest rendered the
    MOS array as the bandgap with status `ok`."""
    blocks_dir = tmp_path / "blocks"
    if shipped_card:
        _stage_shipped_card(blocks_dir, "sky130-bandgap")
    layout = ic.ingest(
        "2AMLogic/sky130-bandgap",
        ref=BANDGAP_GDS_LESS_REF,
        blocks_dir=blocks_dir,
        cache_dir=canary_cache,
    )

    assert layout["status"] == ic.IN_DESIGN_STATUS
    assert "layout_file" not in layout
    assert layout["source"]["path"] == "."
    assert not list((blocks_dir / "sky130-bandgap" / "output").glob("*.gds"))


@_SKIP_NO_NETWORK
def test_live_sky130_sar_adc_refresh_keeps_the_sequencer(
    tmp_path, canary_cache, transient_visibility_retry
):
    """The shipped SAR card records the sequencer; at `SAR_CDAC_FIRST_REF` the
    earlier-sorting CDAC run has no strict pick, yet a refresh still stages
    the sequencer's own 19-cell, 34-layer `sar_sequencer.gds`."""
    blocks_dir = tmp_path / "blocks"
    _stage_shipped_card(blocks_dir, "sky130-sar-adc")
    layout = ic.ingest(
        "2AMLogic/sky130-sar-adc",
        ref=SAR_CDAC_FIRST_REF,
        blocks_dir=blocks_dir,
        cache_dir=canary_cache,
        dry_run=True,
    )

    assert layout["status"] == "ok"
    assert layout["layout_file"] == "sar_sequencer.gds"
    assert (layout["cell_count"], layout["layer_count"]) == (19, 34)
    assert layout["source"]["path"] == SAR_CARD_SOURCE
