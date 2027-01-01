"""Nothing else in the checkout, on the card or in the run hides a stored
layout's release or its failure (issue #12446).

Which stream wins when the checkout holds another layout, what a withdrawn
or damaged asset does to a refresh, over the fixtures in
`tests/ingest_canary_release_helpers.py`.
"""

from __future__ import annotations

import gzip
import json
from pathlib import Path

import pytest

from ingest_canary_helpers import _write_manifest, ic
from ingest_canary_release_helpers import (
    MANIFEST,
    REF,
    REPO,
    RUN,
    Forge,
    assert_card_from_release,
    asset,
    build,
    entry,
    gds_bytes,
    manifest,
    previous_output,
    snapshot,
)


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    monkeypatch.setattr(ic, "repo_description", lambda repo: None)


@pytest.fixture
def repo_dir(tmp_path: Path) -> Path:
    return tmp_path / "repo"


@pytest.fixture
def block(tmp_path: Path) -> Path:
    return tmp_path / "blocks" / "sky130-stored"


def put(repo_dir: Path, name: str, data: bytes) -> None:
    (repo_dir / name).parent.mkdir(parents=True, exist_ok=True)
    (repo_dir / name).write_bytes(data)


def card(block: Path, path: str, **source: str) -> dict[str, bytes]:
    """A card an earlier refresh left, naming `path`."""
    (block / "output").mkdir(parents=True, exist_ok=True)
    (block / "output" / "layout.json").write_text(
        json.dumps({"source": {"repo": REPO, "ref": "old", "path": path, **source}})
    )
    return snapshot(block)


def test_unrelated_tree_layout_does_not_hide_a_digest_mismatch(
    repo_dir, block, tmp_path, monkeypatch
):
    stored, other = gds_bytes(tmp_path, "TOP"), gds_bytes(tmp_path, "OTHER")
    put(repo_dir, "layout/helper_via.gds", gds_bytes(tmp_path, "VIA"))
    manifest(repo_dir, MANIFEST, [entry("layout/top_routed.gds", stored)])
    Forge(monkeypatch, asset("v1", "top_routed.gds", other, id=1), served={1: other})
    before = previous_output(block)

    with pytest.raises(ic.IngestError, match="recorded for layout/top_routed.gds"):
        build(repo_dir, block)

    assert snapshot(block) == before


@pytest.mark.parametrize("recorded", ["layout/die_top.gds", "."])
def test_sub_blocks_in_the_tree_do_not_replace_the_released_top(
    repo_dir, block, tmp_path, monkeypatch, capsys, recorded
):
    """gf180-efuse-otp's names with the top moved to the store: the card
    names it, or (an in-design card) only the release does."""
    top = gds_bytes(tmp_path, "DIE")
    for name in ("efuse_otp_array", "efuse_otp_ctrl"):
        put(repo_dir, f"layout/{name}.gds", gds_bytes(tmp_path, name))
    manifest(repo_dir, MANIFEST, [entry("layout/die_top.gds", top)])
    release = asset("v1", "die_top.gds", top, id=1)
    Forge(monkeypatch, release, served={1: top})
    card(block, recorded)

    record = build(repo_dir, block)

    assert_card_from_release(record, top, release.url, "layout/die_top.gds")
    assert not list(block.glob("output/*.gds"))
    assert "layout/efuse_otp_array.gds is not the layout" in capsys.readouterr().err


def test_tree_selection_stands_when_no_release_declares_the_stored_stream(
    repo_dir, block, tmp_path, monkeypatch, capsys
):
    tree = gds_bytes(tmp_path, "TREE")
    put(repo_dir, "layout/amp.gds", tree)
    manifest(repo_dir, MANIFEST, [entry("layout/old.gds", gds_bytes(tmp_path, "OLD"))])
    forge = Forge(monkeypatch)

    record = build(repo_dir, block)

    assert record["layout_file"] == "amp.gds"
    assert record["source"] == {"repo": REPO, "ref": REF, "path": "layout/amp.gds"}
    assert (block / "output" / "amp.gds").read_bytes() == tree
    assert forge.listed_calls == [REPO]
    assert "kept layout/amp.gds, no release asset" in capsys.readouterr().err


@pytest.mark.parametrize("held", ["named by the card", "routed", "in the evidence"])
def test_the_checkouts_own_top_keeps_its_place(
    repo_dir, block, tmp_path, monkeypatch, held
):
    """A released export of another stream does not take over from a tree
    layout the card, its name or the canary's evidence marks as the top; the
    releases are not even listed."""
    name = "layout/top_routed.gds" if held == "routed" else "layout/top.gds"
    put(repo_dir, name, gds_bytes(tmp_path, "TOP"))
    sub = gds_bytes(tmp_path, "SUB")
    manifest(repo_dir, MANIFEST, [entry("layout/amp.gds", sub)])
    forge = Forge(monkeypatch, asset("v1", "amp.gds", sub, id=1), served={1: sub})
    if held == "named by the card":
        card(block, name)
    elif held == "in the evidence":
        source = {
            "path": {"scope": "repo", "path": name},
            "content_hash": layout_hash(repo_dir / name),
        }
        evidence = repo_dir / "manifests" / "evidence" / "layout-gds.json"
        evidence.parent.mkdir(parents=True)
        evidence.write_text(
            json.dumps({"status": "pass", "provenance": {"input": source}})
        )

    record = build(repo_dir, block)

    assert record["source"] == {"repo": REPO, "ref": REF, "path": name}
    assert forge.listed_calls == []


def layout_hash(path: Path) -> str:
    from klayout_tools._provenance import content_hash

    return content_hash(str(path))


def test_pointed_run_answers_only_to_its_own_stored_streams(
    repo_dir, block, tmp_path, monkeypatch
):
    """`reports/LATEST` stays authoritative: a released stream from elsewhere
    never displaces the run's, the run's own stored top does, and a
    `build.json` top outranks an export that is not routed."""
    reports = "layout/core/reports"
    put(repo_dir, f"{reports}/LATEST", RUN.encode())
    for name in ("amp", "bias"):
        put(repo_dir, f"{reports}/{RUN}/{name}.gds", gds_bytes(tmp_path, name))
    build_json = repo_dir / reports / RUN / "build.json"
    build_json.write_text(json.dumps({"top": {"gds_path": "bias.gds"}}))
    data = gds_bytes(tmp_path, "STORED")
    releases = [
        asset("v1", name, data, id=i)
        for i, name in enumerate(("x_routed.gds", "export.gds", "core_routed.gds"))
    ]
    forge = Forge(monkeypatch, *releases, served=dict.fromkeys(range(3), data))

    manifest(
        repo_dir,
        MANIFEST,
        [
            entry("layout/x_routed.gds", data),
            entry(f"{reports}/{RUN}/export.gds", data),
        ],
    )
    record = build(repo_dir, block, dry_run=True)
    assert record["source"]["path"] == f"{reports}/{RUN}/bias.gds"
    assert forge.listed_calls == []

    stored = f"{reports}/{RUN}/core_routed.gds"
    manifest(repo_dir, MANIFEST, [entry(stored, data)])
    record = build(repo_dir, block)
    assert_card_from_release(record, data, releases[2].url, stored)


@pytest.mark.parametrize("tree", [None, "layout/helper.gds"])
def test_withdrawn_asset_fails_a_release_sourced_card(
    repo_dir, block, tmp_path, monkeypatch, tree
):
    """The card took its layout from a release asset that is gone while the
    manifest still stores the stream: the good card stays, whatever else the
    checkout holds. Once the entry is gone too, the checkout answers."""
    data = gds_bytes(tmp_path, "TOP")
    manifest(repo_dir, MANIFEST, [entry("layout/top.gds", data)])
    if tree:
        put(repo_dir, tree, gds_bytes(tmp_path, "HELPER"))
    release = asset("v1", "top.gds", data, id=1)
    forge = Forge(monkeypatch, release, served={1: data})
    layout = build(repo_dir, block)
    (block / "output" / "layout.json").write_text(json.dumps(layout))
    before = snapshot(block)

    forge.listed = [asset("v1", "renamed.gds", data, id=1)]
    with pytest.raises(ic.IngestError, match="no published release asset") as exc:
        build(repo_dir, block)
    assert "layout/top.gds" in str(exc.value) and release.url in str(exc.value)
    assert snapshot(block) == before

    manifest(repo_dir, MANIFEST, [])
    assert build(repo_dir, block)["source"]["path"] == (tree or ".")


def test_stored_card_that_never_had_a_release_goes_in_design(
    repo_dir, block, tmp_path, monkeypatch
):
    manifest(repo_dir, MANIFEST, [entry("layout/top.gds", gds_bytes(tmp_path, "TOP"))])
    Forge(monkeypatch)
    card(block, "layout/top.gds")
    assert build(repo_dir, block)["status"] == ic.IN_DESIGN_STATUS


def _damaged(data: bytes) -> dict[str, bytes]:
    gz = gzip.compress(data)
    corrupt = bytearray(gz)
    corrupt[10] = 0xFF  # an invalid deflate block type
    return {
        "EOFError": gz[:-12],
        "error": bytes(corrupt),
        "BadGzipFile": gz[:2] + b"\x00" + gz[3:],
    }


@pytest.mark.parametrize("raised", ["EOFError", "error", "BadGzipFile"])
def test_damaged_asset_fails_its_block_and_the_rest_still_refresh(
    tmp_path, monkeypatch, capsys, raised
):
    bad, good = gds_bytes(tmp_path, "BAD"), gds_bytes(tmp_path, "GOOD")
    repos = {}
    for slug, data in (("sky130-bad", bad), ("sky130-good", good)):
        repos[slug] = tmp_path / slug
        top = f"layout/{slug}.gds"
        manifest(repos[slug], MANIFEST, [entry(top, data)])
    served = {1: _damaged(bad)[raised], 2: good}
    Forge(
        monkeypatch,
        asset("v1", "sky130-bad.gds.gz", served[1], id=1),
        asset("v1", "sky130-good.gds", good, id=2),
        served=served,
    )
    monkeypatch.setattr(ic, "assert_public_repo", lambda repo: None)
    monkeypatch.setattr(
        ic, "clone_repo", lambda repo, cache, ref: (repos[repo.split("/")[1]], REF)
    )
    blocks = tmp_path / "blocks"
    before = previous_output(blocks / "sky130-bad")
    entries = [
        {"repo": f"2AMLogic/{slug}", "slug": slug, "pdk": None, "ref": None}
        for slug in repos
    ]
    flags = ["--blocks-dir", str(blocks), "--cache-dir", str(tmp_path / "cache")]

    assert ic.main(["--manifest", str(_write_manifest(tmp_path, entries)), *flags]) == 1

    out, err = capsys.readouterr()
    assert "sky130-good: ok (status='ok')" in out
    assert f"v1/sky130-bad.gds.gz does not inflate ({raised}:" in err
    assert snapshot(blocks / "sky130-bad") == before


def test_damaged_newer_asset_does_not_hide_the_matching_older_one(
    repo_dir, block, tmp_path, monkeypatch
):
    data = gds_bytes(tmp_path, "TOP")
    manifest(repo_dir, MANIFEST, [entry("layout/top.gds", data)])
    older = asset("v1", "top.gds.gz", None, id=1, published="2026-12-01T00:00:00Z")
    newer = asset("v2", "top.gds.gz", None, id=2)
    gz = gzip.compress(data)
    forge = Forge(monkeypatch, newer, older, served={1: gz, 2: gz[:-12]})

    assert_card_from_release(build(repo_dir, block), data, older.url)
    assert forge.downloads == [newer, older]
