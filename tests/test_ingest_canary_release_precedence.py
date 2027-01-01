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

from ingest_canary_helpers import ic
from ingest_canary_release_helpers import (
    MANIFEST,
    REPO,
    RUN,
    Forge,
    assert_card_from_release,
    asset,
    build,
    card,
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
def repo_dir(tmp_path: Path) -> Path:
    return tmp_path / "repo"


@pytest.fixture
def block(tmp_path: Path) -> Path:
    return tmp_path / "blocks" / "sky130-stored"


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
    assert record["source"] == {
        "repo": REPO,
        "ref": git(repo_dir, "rev-parse", "HEAD"),
        "path": "layout/amp.gds",
    }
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
        layout_evidence(repo_dir, name, (repo_dir / name).read_bytes())

    record = build(repo_dir, block)

    assert record["source"] == {
        "repo": REPO,
        "ref": git(repo_dir, "rev-parse", "HEAD"),
        "path": name,
    }
    assert forge.listed_calls == []


def layout_evidence(repo_dir: Path, name: str, data: bytes) -> None:
    """A passing layout check of `data`, which it names `name`."""
    source = {
        "path": {"scope": "repo", "path": name},
        "content_hash": f"sha256:{sha256(data)}",
    }
    record = {"status": "pass", "provenance": {"input": source}}
    path = "manifests/evidence/layout-gds.json"
    put(repo_dir, path, json.dumps(record).encode())


@pytest.mark.parametrize("tree", [None, "layout/helper.gds"])
def test_released_sub_block_cannot_replace_a_stored_top_named_by_the_evidence(
    repo_dir, block, tmp_path, monkeypatch, tree
):
    """Evidence counts for a stored stream as for one in the tree: by path
    and by hash. Evidence of other bytes names no top."""
    top, sub = gds_bytes(tmp_path, "SOC"), gds_bytes(tmp_path, "ADC")
    name = "layout/soc_top.gds"
    if tree:
        put(repo_dir, tree, gds_bytes(tmp_path, "HELPER"))
    manifest(repo_dir, MANIFEST, [entry(name, top), entry("layout/adc.gds", sub)])
    layout_evidence(repo_dir, name, top)
    adc = asset("v1", "adc.gds", sub, id=1)
    forge = Forge(monkeypatch, adc, served={1: sub, 2: top})

    with pytest.raises(ic.IngestError, match=f"evidence of {REPO} names {name}"):
        build(repo_dir, block)
    assert forge.downloads == [] and not block.exists()

    forge.listed.append(asset("v1", "soc_top.gds", top, id=2))
    if tree:  # a card from before any release does not hold the top back
        card(block, tree)
    record = build(repo_dir, block)
    assert_card_from_release(record, top, forge.listed[1].url, name)

    forge.listed.pop()
    layout_evidence(repo_dir, name, b"an older revision")
    record = build(repo_dir, tmp_path / "first-ingest")
    assert_card_from_release(record, sub, adc.url, "layout/adc.gds")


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


@pytest.mark.parametrize(
    "tree", [None, "layout/helper.gds", "layout/helper_routed.gds"]
)
def test_released_sub_block_cannot_replace_a_stored_top_named_by_the_card(
    repo_dir, block, tmp_path, monkeypatch, tree
):
    top, sub = gds_bytes(tmp_path, "DIE"), gds_bytes(tmp_path, "CTRL")
    if tree:
        put(repo_dir, tree, gds_bytes(tmp_path, "HELPER"))
    manifest(
        repo_dir,
        MANIFEST,
        [entry("layout/die_top.gds", top), entry("layout/ctrl.gds", sub)],
    )
    forge = Forge(monkeypatch, asset("v1", "ctrl.gds", sub, id=1), served={1: sub})
    previous_output(block)
    before = card(block, "layout/die_top.gds")

    with pytest.raises(
        ic.IngestError, match="layout/die_top.gds.*no published release asset"
    ):
        build(repo_dir, block)

    assert forge.downloads == []
    assert snapshot(block) == before


@pytest.mark.parametrize("tree", [None, "layout/helper.gds"])
def test_renamed_stored_layout_keeps_the_release_card_until_published(
    repo_dir, block, tmp_path, monkeypatch, tree
):
    """Neither an in-design card nor an unrelated tree layout replaces it."""
    data = gds_bytes(tmp_path, "DIE")
    name = "layout/die_top_v2.gds"
    manifest(repo_dir, MANIFEST, [entry(name, data)])
    if tree:
        put(repo_dir, tree, gds_bytes(tmp_path, "HELPER"))
    old = asset("v1", "die_top.gds", data, id=1)
    forge = Forge(monkeypatch, old, served={1: data, 2: data})
    before = card(block, "layout/die_top.gds", url=old.url)

    with pytest.raises(ic.IngestError, match="layout/die_top_v2.gds"):
        build(repo_dir, block)
    assert snapshot(block) == before

    new = asset("v2", "die_top_v2.gds", data, id=2)
    forge.listed.append(new)
    assert_card_from_release(build(repo_dir, block), data, new.url, name)
    assert forge.downloads == [new]


@pytest.mark.parametrize("tree", ["layout/top_routed.gds", "layout/die_top.gds"])
def test_finished_or_recorded_tree_layout_replaces_a_release_card(
    repo_dir, block, tmp_path, monkeypatch, tree
):
    """A routed stream, or the card's own now committed, is the layout while
    another stored entry awaits its asset."""
    data = gds_bytes(tmp_path, "DIE")
    put(repo_dir, tree, data)
    manifest(repo_dir, MANIFEST, [entry("layout/die_top_v2.gds", data)])
    old = asset("v1", "die_top.gds", data, id=1)
    Forge(monkeypatch, old)
    card(block, "layout/die_top.gds", url=old.url, sha256=old.digest)

    record = build(repo_dir, block)

    assert record["source"]["path"] == tree and "url" not in record["source"]
    assert record["layout_file"] == Path(tree).name


def test_released_sub_block_does_not_replace_a_renamed_release_layout(
    repo_dir, block, tmp_path, monkeypatch
):
    """The digest the card verified identifies its stream under a new name."""
    top, sub = gds_bytes(tmp_path, "DIE"), gds_bytes(tmp_path, "ADC")
    name = "layout/die_top_v2.gds"
    manifest(repo_dir, MANIFEST, [entry(name, top), entry("layout/adc.gds", sub)])
    old = asset("v1", "die_top.gds", top, id=1)
    adc = asset("v1", "adc.gds", sub, id=2)
    forge = Forge(monkeypatch, old, adc, served={2: sub, 3: top})
    before = card(block, "layout/die_top.gds", url=old.url, sha256=old.digest)

    with pytest.raises(ic.IngestError, match=f"names {name} from {old.url}"):
        build(repo_dir, block)
    assert forge.downloads == [] and snapshot(block) == before

    new = asset("v2", "die_top_v2.gds", top, id=3)
    forge.listed.append(new)
    assert_card_from_release(build(repo_dir, block), top, new.url, name)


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


@pytest.mark.parametrize("name", ["./layout/top.gds", "layout//top.gds"])
def test_manifest_refreshes_both_blocks_with_a_noncanonical_entry(
    tmp_path, monkeypatch, name
):
    data = gds_bytes(tmp_path, "TOP")
    following = gds_bytes(tmp_path, "FOLLOWING")
    repos = {"sky130-stored": tmp_path / "stored", "sky130-next": tmp_path / "next"}
    manifest(repos["sky130-stored"], MANIFEST, [entry(name, data)])
    put(repos["sky130-next"], "layout/next.gds", following)
    release = asset("v1", "top.gds", data, id=1)
    Forge(monkeypatch, release, served={1: data})

    assert run_manifest(tmp_path, monkeypatch, repos) == 0

    blocks = tmp_path / "blocks"
    card_path = blocks / "sky130-stored" / "output" / "layout.json"
    assert_card_from_release(json.loads(card_path.read_text()), data, release.url)
    assert (blocks / "sky130-next" / "output" / "next.gds").read_bytes() == following


def test_manifest_continues_when_the_download_path_is_too_long(
    tmp_path, monkeypatch, capsys
):
    # The stream fits the checkout's name limit. Its gzip wrapper does not.
    name = "x" * 251 + ".gds"
    data = gds_bytes(tmp_path, "TOP")
    gz = gzip.compress(data)
    repos = {"sky130-stored": tmp_path / "stored", "sky130-next": tmp_path / "next"}
    manifest(repos["sky130-stored"], MANIFEST, [entry(f"layout/{name}", data)])
    put(repos["sky130-next"], "layout/next.gds", data)
    Forge(monkeypatch, asset("v1", name + ".gz", gz, id=1), served={1: gz})
    blocks = tmp_path / "blocks"
    before = previous_output(blocks / "sky130-stored")

    assert run_manifest(tmp_path, monkeypatch, repos) == 1

    assert f"v1/{name}.gz" in capsys.readouterr().err
    assert snapshot(blocks / "sky130-stored") == before
    assert (blocks / "sky130-next" / "output" / "next.gds").read_bytes() == data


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
    blocks = tmp_path / "blocks"
    before = previous_output(blocks / "sky130-bad")

    assert run_manifest(tmp_path, monkeypatch, repos) == 1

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
