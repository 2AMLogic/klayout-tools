"""What pins a release-sourced layout (issue #12446): a digest committed at
the pinned ref, for one stream that is the block's.

Over the fixtures in `tests/ingest_canary_release_helpers.py`; the failing
cases run through `--manifest`, where the block keeps its previous output,
the block after it still refreshes and the command exits non-zero.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from ingest_canary_helpers import cr, ic
from ingest_canary_release_helpers import (
    MANIFEST,
    REPO,
    RUN,
    Forge,
    assert_card_from_release,
    asset,
    build,
    card,
    commit,
    entry,
    gds_bytes,
    git,
    manifest,
    previous_output,
    put,
    run_manifest,
    sha256,
    snapshot,
)


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    monkeypatch.setattr(ic, "repo_description", lambda repo: None)


@pytest.fixture
def repos(tmp_path: Path) -> dict[str, Path]:
    """The block under test, and a tree-sourced one refreshed after it."""
    put(tmp_path / "next", "layout/next.gds", gds_bytes(tmp_path, "NEXT"))
    return {"sky130-stored": tmp_path / "stored", "sky130-next": tmp_path / "next"}


@pytest.fixture
def block(tmp_path: Path) -> Path:
    return tmp_path / "blocks" / "sky130-stored"


def assert_block_fails(tmp_path, monkeypatch, capsys, repos, block, message):
    before = snapshot(block)
    capsys.readouterr()
    assert run_manifest(tmp_path, monkeypatch, repos) == 1
    out, err = capsys.readouterr()
    assert "sky130-stored: FAILED" in err and message in err
    assert "1/2 entries failed" in err and "sky130-next: ok (status='ok')" in out
    assert snapshot(block) == before
    assert (tmp_path / "blocks/sky130-next/output/next.gds").is_file()


# --- the digest comes from the pinned commit --------------------------------


@pytest.fixture
def cached(tmp_path, monkeypatch):
    """A cached clone of a local origin whose manifest stores `layout/top.gds`,
    refreshed by the real `clone_repo` (only the fetch URL is local)."""
    origin, cache = tmp_path / "origin", tmp_path / "cache"
    committed = gds_bytes(tmp_path, "COMMITTED")
    manifest(origin, MANIFEST, [entry("layout/top.gds", committed)])
    commit(origin)
    clone = cache / REPO.split("/")[1]
    cache.mkdir()
    subprocess.run(["git", "clone", "-q", str(origin), str(clone)], check=True)
    monkeypatch.setattr(ic, "assert_public_repo", lambda repo: None)
    return origin, clone, committed


def _ingest(tmp_path: Path) -> dict:
    return ic.ingest(REPO, blocks_dir=tmp_path / "blocks", cache_dir=tmp_path / "cache")


def test_a_modified_manifest_in_the_cache_is_not_the_pin(cached, tmp_path, monkeypatch):
    """The local edit's digest matches an asset and the committed one does
    not, then the other way round. Only the committed digest counts, and the
    edit is still there afterwards."""
    _, clone, committed = cached
    local = gds_bytes(tmp_path, "LOCAL")
    manifest(clone, MANIFEST, [entry("layout/top.gds", local)])
    edited = (clone / MANIFEST).read_bytes()

    Forge(monkeypatch, asset("v1", "top.gds", local, id=1), served={1: local})
    with pytest.raises(ic.IngestError, match=sha256(committed)[:12]):
        _ingest(tmp_path)
    assert not (tmp_path / "blocks").exists()

    release = asset("v1", "top.gds", committed, id=1)
    Forge(monkeypatch, release, served={1: committed})
    record = _ingest(tmp_path)
    assert_card_from_release(record, committed, release.url)
    assert record["source"]["ref"] == git(clone, "rev-parse", "HEAD")
    assert (clone / MANIFEST).read_bytes() == edited


def test_an_untracked_manifest_in_the_cache_pins_nothing(cached, tmp_path, monkeypatch):
    origin, clone, _ = cached
    (origin / MANIFEST).unlink()
    commit(origin)
    local = gds_bytes(tmp_path, "LOCAL")
    manifest(clone, "local.manifest.json", [entry("layout/top.gds", local)])
    forge = Forge(monkeypatch, asset("v1", "top.gds", local, id=1), served={1: local})

    record = _ingest(tmp_path)

    assert record["status"] == ic.IN_DESIGN_STATUS
    assert record["source"]["ref"] == git(origin, "rev-parse", "HEAD")
    assert forge.listed_calls == []
    assert (clone / "local.manifest.json").is_file()


def test_a_local_copy_does_not_stand_in_for_the_stored_stream(
    cached, tmp_path, monkeypatch
):
    """An untracked `layout/top.gds` in the cache is not the commit's."""
    _, clone, committed = cached
    put(clone, "layout/top.gds", gds_bytes(tmp_path, "LOCAL"))
    release = asset("v1", "top.gds", committed, id=1)
    Forge(monkeypatch, release, served={1: committed})

    assert_card_from_release(_ingest(tmp_path), committed, release.url)


def test_a_committed_layout_missing_from_the_cache_is_not_stored(tmp_path):
    """The commit holds the stream; the cached clone has lost the file."""
    data = gds_bytes(tmp_path, "TOP")
    repo_dir = tmp_path / "repo"
    put(repo_dir, "layout/top.gds", data)
    manifest(repo_dir, MANIFEST, [entry("layout/top.gds", data)])
    ref = commit(repo_dir)
    (repo_dir / "layout" / "top.gds").unlink()

    assert cr.stored_layouts(repo_dir, ref, None) == {}


def test_an_unreadable_commit_fails_the_block(tmp_path):
    commit(tmp_path)
    with pytest.raises(ic.IngestError, match="could not read the pinned commit"):
        cr.stored_layouts(tmp_path, "c" * 40, None)


# --- the digest is valid ----------------------------------------------------


@pytest.mark.parametrize("digest", [None, "not-hex", 7, "A" * 64])
@pytest.mark.parametrize("tree", [None, "layout/helper.gds"])
def test_an_entry_that_lost_its_digest_fails_its_block(
    tmp_path, monkeypatch, capsys, repos, block, digest, tree
):
    """The card came from the release; the same entry then carries no valid
    sha256 while the asset stays published."""
    repo_dir = repos["sky130-stored"]
    data = gds_bytes(tmp_path, "TOP")
    stored = entry("layout/top.gds", data)
    manifest(repo_dir, MANIFEST, [stored])
    release = asset("v1", "top.gds", data, id=1)
    forge = Forge(monkeypatch, release, served={1: data})
    assert run_manifest(tmp_path, monkeypatch, repos) == 0
    record = json.loads((block / "output" / "layout.json").read_text())
    assert_card_from_release(record, data, release.url)

    del stored["sha256"]
    if digest is not None:
        stored["sha256"] = digest
    manifest(repo_dir, MANIFEST, [stored])
    if tree:
        put(repo_dir, tree, gds_bytes(tmp_path, "HELPER"))

    message = "no manifest entry for it records a valid sha256"
    assert_block_fails(tmp_path, monkeypatch, capsys, repos, block, message)
    assert forge.downloads == [release]


def test_a_released_entry_without_a_digest_fails_a_first_ingest(
    tmp_path, monkeypatch, capsys, repos, block
):
    data = gds_bytes(tmp_path, "TOP")
    put(repos["sky130-stored"], "layout/helper.gds", data)
    manifest(repos["sky130-stored"], MANIFEST, [{"name": "layout/top.gds"}])
    Forge(monkeypatch, asset("v1", "top.gds", data, id=1), served={1: data})

    message = "stored layout layout/top.gds"
    assert_block_fails(tmp_path, monkeypatch, capsys, repos, block, message)


def test_an_entry_without_a_digest_or_a_release_changes_nothing(
    tmp_path, monkeypatch, block
):
    repo_dir = tmp_path / "repo"
    data = gds_bytes(tmp_path, "AMP")
    put(repo_dir, "layout/amp.gds", data)
    manifest(repo_dir, MANIFEST, [{"name": "layout/top.gds", "sha256": "not-hex"}])
    Forge(monkeypatch)

    assert build(repo_dir, block)["layout_file"] == "amp.gds"


# --- one stream is the block's ----------------------------------------------


def test_equally_routed_streams_fail_unless_the_card_names_one(
    tmp_path, monkeypatch, capsys, repos, block
):
    """Two routed streams share a basename, a digest and the one asset. Path
    order settles such a tie in the tree, not among releases."""
    data = gds_bytes(tmp_path, "CORE")
    names = ["layout/a/core_routed.gds", "layout/b/core_routed.gds"]
    manifest(repos["sky130-stored"], MANIFEST, [entry(n, data) for n in names])
    release = asset("v1", "core_routed.gds", data, id=1)
    forge = Forge(monkeypatch, release, served={1: data})
    previous_output(block)

    message = f"2 streams and each is routed: {', '.join(names)}"
    assert_block_fails(tmp_path, monkeypatch, capsys, repos, block, message)
    assert forge.downloads == []

    card(block, names[1])
    record = build(repos["sky130-stored"], block)
    assert_card_from_release(record, data, release.url, names[1])


@pytest.mark.parametrize("tree", [None, "bias.gds"])
def test_the_runs_build_json_names_the_stored_top(
    tmp_path, monkeypatch, capsys, repos, block, tree
):
    """A released sub-block does not pass for the top the current run names,
    and once the top is released it is the one taken."""
    repo_dir, run = repos["sky130-stored"], f"layout/soc/reports/{RUN}"
    top, adc = gds_bytes(tmp_path, "SOC"), gds_bytes(tmp_path, "ADC")
    put(repo_dir, "layout/soc/reports/LATEST", RUN.encode())
    build_json = json.dumps({"top": {"gds_path": "soc_top.gds"}})
    put(repo_dir, f"{run}/build.json", build_json.encode())
    if tree:
        put(repo_dir, f"{run}/{tree}", gds_bytes(tmp_path, "BIAS"))
    names = {f"{run}/soc_top.gds": top, f"{run}/adc.gds": adc}
    manifest(repo_dir, MANIFEST, [entry(n, data) for n, data in names.items()])
    forge = Forge(
        monkeypatch, asset("v1", "adc.gds", adc, id=1), served={1: adc, 2: top}
    )
    previous_output(block)

    message = f"build.json of {REPO} names {run}/soc_top.gds"
    assert_block_fails(tmp_path, monkeypatch, capsys, repos, block, message)
    assert forge.downloads == []

    release = asset("v1", "soc_top.gds", top, id=2)
    forge.listed.append(release)
    record = build(repo_dir, block)
    assert_card_from_release(record, top, release.url, f"{run}/soc_top.gds")
