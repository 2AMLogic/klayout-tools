"""A canary layout its artifact manifest stores is taken from the canary's
release asset, verified by its uncompressed sha256 (issue #12446).

Offline end to end through `build_layout_json`, `ingest` and the manifest
run, over the fixtures in `tests/ingest_canary_release_helpers.py`. The two
forge reads themselves are covered in `test_ingest_canary_release_reads.py`.
"""

from __future__ import annotations

import gzip
import json
import tempfile
from pathlib import Path

import pytest

from ingest_canary_helpers import _write_manifest, cr, ic
from ingest_canary_release_helpers import (
    MANIFEST,
    REPO,
    RUN,
    Forge,
    assert_card_from_release,
    asset,
    build,
    commit,
    entry,
    gds_bytes,
    git,
    manifest,
    previous_output,
    sha256,
    snapshot,
)


@pytest.fixture
def quiet(monkeypatch):
    monkeypatch.setattr(ic, "repo_description", lambda repo: None)


@pytest.fixture
def stored(tmp_path: Path) -> tuple[Path, bytes]:
    """A checkout with no layout whose manifest stores `layout/top.gds`."""
    repo_dir = tmp_path / "repo"
    data = gds_bytes(tmp_path, "RELEASE")
    manifest(repo_dir, MANIFEST, [entry("layout/top.gds", data)])
    return repo_dir, data


def test_stored_layout_is_taken_from_the_release_asset(
    stored, tmp_path, quiet, monkeypatch
):
    """A plain asset whose bytes hash to the entry: counts and renders come
    from those bytes, the card records the URL and digest, and the copy of
    the same filename already under `output/` is neither replaced nor named."""
    repo_dir, data = stored
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    release = asset("layout-v2", "top.gds", data, id=2)
    forge = Forge(monkeypatch, release, served={2: data})
    block = tmp_path / "blocks" / "sky130-stored"
    before = previous_output(block)

    record = build(repo_dir, block)

    assert_card_from_release(record, data, release.url)
    assert set(record["renders"]) == {"overview", "center_crop", "layer_1_0"}
    assert (block / "output" / record["renders"]["overview"]).read_bytes()[
        :4
    ] == b"\x89PNG"
    assert (block / "output" / "top.gds").read_bytes() == before["output/top.gds"]
    assert [p.name for p in block.glob("output/**/*.gds*")] == ["top.gds"]
    assert not list(scratch.iterdir())
    assert forge.downloads == [release]
    assert forge.listed_calls == [REPO]


def test_gzipped_asset_is_inflated_before_hashing(stored, tmp_path, quiet, monkeypatch):
    repo_dir, data = stored
    gz = gzip.compress(data)
    release = asset("layout-v2", "top.gds.gz", gz, id=2)
    Forge(monkeypatch, release, served={2: gz})

    record = build(repo_dir, tmp_path / "blocks" / "sky130-stored")

    assert_card_from_release(record, data, release.url)


@pytest.mark.parametrize("name", ["top.gds.gz", "top.gds"])
def test_only_the_compressed_digest_matching_fails(
    stored, tmp_path, quiet, monkeypatch, name
):
    """The entry records the gzip wrapper's digest, as batch DRC would pin
    it. The gallery verifies the uncompressed GDS, so the block fails and
    its previous output stays intact -- whatever the asset is named."""
    repo_dir, data = stored
    gz = gzip.compress(data)
    manifest(repo_dir, MANIFEST, [entry("layout/top.gds", gz)])
    release = asset("layout-v2", name, gz, id=2)
    Forge(monkeypatch, release, served={2: gz})
    block = tmp_path / "blocks" / "sky130-stored"
    before = previous_output(block)

    with pytest.raises(ic.IngestError, match="gzip bytes hash to the recorded digest"):
        build(repo_dir, block)

    assert snapshot(block) == before


def test_earlier_release_revisions_are_skipped_by_digest(
    stored, tmp_path, quiet, monkeypatch
):
    """Two releases carry the same asset name. The forge digest names the
    match, so only that asset is fetched; without digests the newest release
    is tried first, and an entry naming the older revision costs one more."""
    repo_dir, data = stored
    older = gds_bytes(tmp_path, "OLDER")
    v1 = asset("layout-v1", "top.gds", older, id=1, published="2026-12-01T00:00:00Z")
    v2 = asset("layout-v2", "top.gds", data, id=2)
    forge = Forge(monkeypatch, v1, v2, served={1: older, 2: data})

    record = build(repo_dir, tmp_path / "b1")

    assert_card_from_release(record, data, v2.url)
    assert forge.downloads == [v2]

    v1 = asset("layout-v1", "top.gds.gz", None, id=1, published="2026-12-01T00:00:00Z")
    v2 = asset("layout-v2", "top.gds.gz", None, id=2)
    forge = Forge(
        monkeypatch, v1, v2, served={1: gzip.compress(older), 2: gzip.compress(data)}
    )
    assert_card_from_release(build(repo_dir, tmp_path / "b2"), data, v2.url)
    assert forge.downloads == [v2]

    manifest(repo_dir, MANIFEST, [entry("layout/top.gds", older)])
    assert_card_from_release(build(repo_dir, tmp_path / "b3"), older, v1.url)
    assert forge.downloads == [v2, v2, v1]


def test_digest_mismatch_leaves_the_previous_output_intact(
    stored, tmp_path, quiet, monkeypatch
):
    repo_dir, data = stored
    other = gds_bytes(tmp_path, "OTHER")
    release = asset("layout-v2", "top.gds", other, id=2)
    Forge(monkeypatch, release, served={2: other})
    block = tmp_path / "blocks" / "sky130-stored"
    before = previous_output(block)

    with pytest.raises(ic.IngestError, match="inflates to the sha256") as exc:
        build(repo_dir, block)

    assert "layout/top.gds" in str(exc.value)
    assert sha256(data)[:12] in str(exc.value)
    assert sha256(other)[:12] in str(exc.value)
    assert snapshot(block) == before


def test_unavailable_asset_fails_the_block(stored, tmp_path, quiet, monkeypatch):
    repo_dir, data = stored
    release = asset("layout-v2", "top.gds", data, id=2)
    forge = Forge(monkeypatch, release, served={2: data})
    forge.refused = {2}
    block = tmp_path / "blocks" / "sky130-stored"
    before = previous_output(block)

    with pytest.raises(ic.IngestError, match="layout-v2/top.gds is unavailable"):
        build(repo_dir, block)

    assert snapshot(block) == before


def test_ambiguous_stored_layouts_fail_unless_one_is_named(
    tmp_path, quiet, monkeypatch
):
    """Two stored streams, both released, neither routed: the choice is not
    the refresh's to make. The card being refreshed names one, or a routed
    stream does. One stream under two digests is ambiguous as well."""
    repo_dir = tmp_path / "repo"
    amp, core, routed = (gds_bytes(tmp_path, c) for c in ("AMP", "CORE", "ROUTED"))
    manifest(repo_dir, "m/amp.manifest.json", [entry("layout/amp.gds", amp)])
    manifest(repo_dir, "m/core.manifest.json", [entry("layout/core.gds", core)])
    releases = [
        asset("amp", "amp.gds", amp, id=1),
        asset("core", "core.gds", core, id=2),
        asset("routed", "core_routed.gds", routed, id=3),
    ]
    forge = Forge(monkeypatch, *releases, served={1: amp, 2: core, 3: routed})
    block = tmp_path / "blocks" / "sky130-stored"

    with pytest.raises(ic.IngestError, match="layout/amp.gds, layout/core.gds"):
        build(repo_dir, block)

    (block / "output").mkdir(parents=True)
    (block / "output" / "layout.json").write_text(
        json.dumps({"source": {"repo": REPO, "ref": "old", "path": "layout/core.gds"}})
    )
    record = build(repo_dir, block)
    assert_card_from_release(record, core, releases[1].url, "layout/core.gds")
    assert [a.tag for a in forge.downloads] == ["core"]

    (block / "output" / "layout.json").unlink()
    manifest(
        repo_dir, "m/core.manifest.json", [entry("layout/core_routed.gds", routed)]
    )
    record = build(repo_dir, block)
    assert_card_from_release(record, routed, releases[2].url, "layout/core_routed.gds")
    assert [a.tag for a in forge.downloads] == ["core", "routed"]

    manifest(repo_dir, "m/older.manifest.json", [entry("layout/core_routed.gds", core)])
    with pytest.raises(ic.IngestError, match="layout/core_routed.gds.*2 digests"):
        build(repo_dir, block)


def test_no_release_asset_keeps_the_card_in_design(
    stored, tmp_path, quiet, monkeypatch, capsys
):
    """A stored layout no published asset declares is not a failure -- the
    broker is out of the gallery's reach -- but neither an unrelated release
    layout nor the card may pass as the block's: it stays in design, noted."""
    repo_dir, _ = stored
    Forge(
        monkeypatch, asset("other", "other.gds", gds_bytes(tmp_path, "UNRELATED"), id=1)
    )

    record = build(repo_dir, tmp_path / "blocks" / "sky130-stored")

    assert record["status"] == ic.IN_DESIGN_STATUS
    assert "layout_file" not in record
    head = git(repo_dir, "rev-parse", "HEAD")
    assert record["source"] == {"repo": REPO, "ref": head, "path": "."}
    assert "no release asset declares a block layout: layout/top.gds" in (
        capsys.readouterr().err
    )


def test_pointer_to_a_gds_less_run_stays_authoritative(tmp_path, quiet, monkeypatch):
    """sky130-bandgap's shape: the current run holds no stream and the
    manifests store an older run's export. The pointer is authoritative both
    ways, so a release of the older export is not borrowed. A stored stream
    of the current run is the layout, taken from its release."""
    repo_dir = tmp_path / "repo"
    reports = repo_dir / "layout" / "bandgap-core" / "reports"
    (reports / RUN).mkdir(parents=True)
    (reports / "LATEST").write_text(RUN + "\n")
    old = gds_bytes(tmp_path, "OLD")
    manifest(
        repo_dir,
        "manifests/artifacts/old.manifest.json",
        [
            entry(
                "layout/bandgap-core/reports/20260803-232955-05e1b99/x_routed.gds", old
            )
        ],
    )
    forge = Forge(monkeypatch, asset("old", "x_routed.gds", old, id=1), served={1: old})
    block = tmp_path / "blocks" / "sky130-stored"

    record = build(repo_dir, block)

    assert record["status"] == ic.IN_DESIGN_STATUS
    assert record["source"] == {
        "repo": REPO,
        "ref": git(repo_dir, "rev-parse", "HEAD"),
        "path": ".",
        "component": "layout/bandgap-core",
    }
    assert forge.listed_calls == []

    current = gds_bytes(tmp_path, "CURRENT")
    name = f"layout/bandgap-core/reports/{RUN}/x_routed.gds"
    manifest(
        repo_dir, f"manifests/artifacts/{RUN}.manifest.json", [entry(name, current)]
    )
    release = asset("current", "x_routed.gds", current, id=2)
    forge.listed.append(release)
    forge.served[2] = current

    record = build(repo_dir, block)

    assert_card_from_release(record, current, release.url, name)
    assert forge.downloads == [release]


def test_stored_layouts_reads_only_klt_layout_entries(tmp_path, stored):
    """Other tools' `*.manifest.json` files, `klt` test fixtures, control
    streams, escaping paths and names the checkout still holds are not
    stored layouts. An entry without a digest adds none to its stream."""
    repo_dir, data = stored
    (repo_dir / "layout").mkdir()
    (repo_dir / "layout" / "held.gds").write_bytes(gds_bytes(tmp_path, "HELD"))
    (repo_dir / "signoff").mkdir()
    (repo_dir / "signoff" / "x.manifest.json").write_text(
        json.dumps({"block": "x", "kind": "analog", "evidence": {}})
    )
    (repo_dir / "m").mkdir()
    (repo_dir / "m" / "broken.manifest.json").write_text("{not json")
    manifest(
        repo_dir,
        "tests/fixtures/artifact_manifests/good.manifest.json",
        [entry("layout/top.gds", data)],
    )
    manifest(
        repo_dir, "layout/drc/drc.manifest.json", [entry("layout/drc/top.gds", data)]
    )
    manifest(
        repo_dir, "m/controls.manifest.json", [entry("layout/layout_smoke.gds", data)]
    )
    manifest(
        repo_dir,
        "m/escape.manifest.json",
        [entry("../outside.gds", data), entry("/abs/top.gds", data)],
    )
    manifest(repo_dir, "m/held.manifest.json", [entry("layout/held.gds", data)])
    manifest(
        repo_dir,
        "m/undigested.manifest.json",
        [
            {"name": "layout/top.gds", "sha256": "not-hex"},
            {"name": 3, "sha256": "a" * 64},
        ],
    )

    assert cr.stored_layouts(repo_dir, commit(repo_dir), None) == {
        "layout/top.gds": {sha256(data)}
    }


@pytest.mark.parametrize(
    "name",
    [
        "layout/bad\x00name.gds",
        "layout/" + "x" * 300 + ".gds",
        "é" * 130 + "/top.gds",
        "x" * 300 + ".gds",
    ],
    ids=["nul", "long-basename", "long-directory-in-bytes", "long-at-root"],
)
def test_invalid_stored_paths_are_ignored(stored, name):
    repo_dir, data = stored
    manifest(repo_dir, "invalid.manifest.json", [entry(name, data)])

    assert cr.stored_layouts(repo_dir, commit(repo_dir), None) == {
        "layout/top.gds": {sha256(data)}
    }


def test_equivalent_manifest_paths_share_one_set_of_digests(
    stored, tmp_path, quiet, monkeypatch
):
    repo_dir, data = stored
    alias = "other.manifest.json"
    manifest(repo_dir, alias, [entry("./layout//top.gds", data)])
    release = asset("v1", "top.gds", data, id=1)
    forge = Forge(monkeypatch, release, served={1: data})
    block = tmp_path / "block"

    assert_card_from_release(build(repo_dir, block), data, release.url)

    manifest(repo_dir, alias, [entry("./layout/top.gds", b"other")])
    with pytest.raises(ic.IngestError, match="layout/top.gds.*2 digests"):
        build(repo_dir, block)
    assert forge.downloads == [release]


def test_release_listing_failure_fails_closed(stored, tmp_path, quiet, monkeypatch):
    repo_dir, _ = stored

    def boom(repo):
        raise ic.IngestError("could not list the releases")

    monkeypatch.setattr(cr, "release_assets", boom)
    with pytest.raises(ic.IngestError, match="could not list the releases"):
        build(repo_dir, tmp_path / "blocks" / "sky130-stored")


def test_dry_run_takes_the_release_but_writes_nothing(
    stored, tmp_path, quiet, monkeypatch
):
    repo_dir, data = stored
    release = asset("layout-v2", "top.gds", data, id=2)
    Forge(monkeypatch, release, served={2: data})
    block = tmp_path / "blocks" / "sky130-stored"

    record = build(repo_dir, block, dry_run=True)

    assert record["source"]["url"] == release.url
    assert record["layer_count"] == 1
    assert "renders" not in record and "layout_file" not in record
    assert not block.exists()


def test_repo_and_manifest_runs_use_the_release_asset(
    tmp_path, quiet, monkeypatch, capsys
):
    """`--repo` writes the card; in a `--manifest` run a block whose release
    fails keeps its previous output, the other block still refreshes, and
    the command exits non-zero."""
    good, bad, other = (gds_bytes(tmp_path, c) for c in ("GOOD", "BAD", "OTHER"))
    repos = {}
    for slug, data in (("sky130-good", good), ("sky130-bad", bad)):
        repos[slug] = tmp_path / slug
        manifest(repos[slug], MANIFEST, [entry("layout/top.gds", data)])
    releases = [
        asset("good", "top.gds", good, id=1),
        asset("bad", "top.gds", other, id=2),
    ]
    Forge(monkeypatch, *releases, served={1: good, 2: other})
    monkeypatch.setattr(ic, "assert_public_repo", lambda repo: None)
    heads = {repo.name: (repo, commit(repo)) for repo in repos.values()}
    monkeypatch.setattr(
        ic, "clone_repo", lambda repo, cache, ref: heads[repo.split("/")[1]]
    )
    blocks = tmp_path / "blocks"
    flags = ["--blocks-dir", str(blocks), "--cache-dir", str(tmp_path / "cache")]

    assert ic.main(["--repo", "2AMLogic/sky130-good", *flags]) == 0
    good_card = json.loads(
        (blocks / "sky130-good" / "output" / "layout.json").read_text()
    )
    assert good_card["source"]["url"] == releases[0].url

    bad_block = blocks / "sky130-bad"
    before = previous_output(bad_block)
    entries = [
        {"repo": "2AMLogic/sky130-bad", "slug": "sky130-bad", "pdk": None, "ref": None},
        {
            "repo": "2AMLogic/sky130-good",
            "slug": "sky130-good",
            "pdk": None,
            "ref": None,
        },
    ]
    assert ic.main(["--manifest", str(_write_manifest(tmp_path, entries)), *flags]) == 1
    out, err = capsys.readouterr()
    assert "sky130-good: ok (status='ok')" in out
    assert "sky130-bad: FAILED" in err and "1/2 entries failed" in err
    assert snapshot(bad_block) == before


def test_release_sourced_card_counts_as_with_layout(tmp_path):
    block = tmp_path / "blocks" / "sky130-stored"
    (block / "output").mkdir(parents=True)
    (block / "output" / "layout.json").write_text(
        json.dumps(
            {"slug": "sky130-stored", "source": {"path": "layout/top.gds", "url": "u"}}
        )
    )
    assert ic.layout_counts(block.parent, [{"slug": "sky130-stored"}]) == (1, 0)
