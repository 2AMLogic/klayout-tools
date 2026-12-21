"""`--sync-manifest` removes the block directory of every canary it drops
(issue #7883).

The site publishes whatever it finds under `blocks/`: both discovery paths
list the directory tree and neither reads `canaries.json`, so a repo that
went private stayed served after the manifest dropped it. The tests run the
CLI entry point against a stubbed public inventory and a disposable block
tree. The sync's pin and PDK mapping stay in `tests/test_ingest_canary.py`.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from ingest_canary_helpers import _entry, _write_manifest, ic

# Directories under blocks/ that no manifest has ever named: the worked
# example and a corpus standard cell.
UNLISTED = ("gf180mcu_fd_sc_mcu9t5v0__and2_1", "sky130-ota-5t")
ROOT_FILES = ("README.md", "canaries.json")


def _block_tree(blocks: Path, slugs) -> Path:
    """`blocks/` holding `output/layout.json` for each slug, plus the root's
    own README.md and canaries.json."""
    for slug in (*slugs, *UNLISTED):
        out = blocks / slug / "output"
        out.mkdir(parents=True)
        (out / "layout.json").write_text(json.dumps({"slug": slug}))
    (blocks / "README.md").write_text("# blocks\n")
    (blocks / "canaries.json").write_text("[]\n")
    return blocks


def _layout(blocks: Path, slug: str) -> Path:
    return blocks / slug / "output" / "layout.json"


def _slugs(manifest: Path) -> list[str]:
    return [e["slug"] for e in json.loads(manifest.read_text())]


def _tree(blocks: Path) -> list[str]:
    return sorted(p.name for p in blocks.iterdir())


def _removals(out: str, verb: str) -> list[str]:
    """The `ingest-canary: <verb> <path>` lines of a sync's output."""
    prefix = f"ingest-canary: {verb} "
    return [line for line in out.splitlines() if line.startswith(prefix)]


@pytest.fixture
def sync(tmp_path, monkeypatch, capsys):
    """A `--sync-manifest` run over a stubbed public inventory.

    `sync(entries, public, *flags, dirs=None, prepare=None)` writes `entries`
    as the manifest, builds a disposable `blocks/` tree with a directory for
    each slug in `dirs` (default: every entry's), lets `prepare(blocks)`
    reshape it, and returns `(exit, manifest, blocks, stdout, stderr)`.
    `public` is the public repo names, or a callable standing in for the
    inventory read."""

    def run(entries, public, *flags, dirs=None, prepare=None):
        inventory = public if callable(public) else (lambda *a: list(public))
        monkeypatch.setattr(ic, "list_public_repos", inventory)
        manifest = _write_manifest(tmp_path, entries)
        blocks = _block_tree(tmp_path / "blocks", dirs or [e["slug"] for e in entries])
        if prepare is not None:
            prepare(blocks)
        argv = ["--sync-manifest", "--manifest", str(manifest)]
        argv += ["--blocks-dir", str(blocks), *flags]
        rc = ic.main(argv)
        captured = capsys.readouterr()
        return rc, manifest, blocks, captured.out, captured.err

    return run


def test_sync_manifest_removes_each_dropped_directory_and_rewrites_manifest(sync):
    rc, manifest, blocks, out, _ = sync(
        [_entry("sky130-a"), _entry("sky130-b"), _entry("sky130-keep", "abc")],
        ["sky130-keep"],
    )
    assert rc == 0
    assert _slugs(manifest) == ["sky130-keep"]
    assert json.loads(manifest.read_text())[0]["ref"] == "abc"
    assert _tree(blocks) == sorted([*UNLISTED, "sky130-keep", *ROOT_FILES])
    assert _layout(blocks, "sky130-keep").is_file()
    assert _removals(out, "removed") == [
        f"ingest-canary: removed {blocks / 'sky130-a'}",
        f"ingest-canary: removed {blocks / 'sky130-b'}",
    ]
    assert f"ingest-canary: wrote 1 entries to {manifest}" in out


def test_sync_manifest_preserves_survivors_and_unlisted_directories(sync):
    """Only the previous manifest's slugs are candidates: directories it never
    named stay, and a newly listed repo awaits its own ingest."""
    rc, manifest, blocks, out, _ = sync(
        [_entry("sky130-drop"), _entry("sky130-keep")],
        ["gf180-new", "sky130-keep"],
    )
    assert rc == 0
    assert _slugs(manifest) == ["gf180-new", "sky130-keep"]
    assert _tree(blocks) == sorted([*UNLISTED, "sky130-keep", *ROOT_FILES])
    assert all(_layout(blocks, slug).is_file() for slug in UNLISTED)
    assert _removals(out, "removed") == [
        f"ingest-canary: removed {blocks / 'sky130-drop'}"
    ]


def test_sync_manifest_dropped_slug_without_directory_is_harmless(sync):
    def never_ingested(blocks):
        shutil.rmtree(blocks / "sky130-drop")

    rc, manifest, blocks, out, _ = sync(
        [_entry("sky130-drop"), _entry("sky130-keep")],
        ["sky130-keep"],
        prepare=never_ingested,
    )
    assert rc == 0
    assert _slugs(manifest) == ["sky130-keep"]
    assert _layout(blocks, "sky130-keep").is_file()
    assert _removals(out, "removed") == []


@pytest.mark.parametrize(
    "slug",
    [
        "..",
        "../outside",
        "sky130-keep/../../outside",
        "..\\outside",
        ".hidden",
        "canaries.json",
        "README.md",
    ],
)
def test_sync_manifest_unsafe_target_changes_nothing(sync, slug):
    """A dropped slug that is not a plain directory name is refused whether or
    not anything exists under it; the root's own files and the other dropped
    directory stay, and the manifest keeps every entry."""
    unsafe = dict(_entry("sky130-x"), slug=slug)
    rc, manifest, blocks, _, err = sync(
        [_entry("sky130-a"), unsafe, _entry("sky130-keep")],
        ["sky130-keep"],
        dirs=["sky130-a", "sky130-keep"],
    )
    assert rc == 1
    assert _slugs(manifest) == ["sky130-a", slug, "sky130-keep"]
    assert _layout(blocks, "sky130-a").is_file()
    assert _layout(blocks, "sky130-keep").is_file()
    assert (blocks / "canaries.json").read_text() == "[]\n"
    assert (blocks / "README.md").read_text() == "# blocks\n"
    assert repr(slug) in err


def test_sync_manifest_symlinked_target_changes_nothing(sync, tmp_path):
    """`sky130-a` sorts ahead of the symlink, so it would already be gone
    had the targets not all been checked before the first removal."""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep")

    def swapped_for_a_symlink(blocks):
        shutil.rmtree(blocks / "sky130-drop")
        (blocks / "sky130-drop").symlink_to(outside, target_is_directory=True)

    rc, manifest, blocks, _, err = sync(
        [_entry("sky130-a"), _entry("sky130-drop"), _entry("sky130-keep")],
        ["sky130-keep"],
        prepare=swapped_for_a_symlink,
    )
    assert rc == 1
    assert _slugs(manifest) == ["sky130-a", "sky130-drop", "sky130-keep"]
    assert _layout(blocks, "sky130-a").is_file()
    assert (blocks / "sky130-drop").is_symlink()
    assert (outside / "keep.txt").read_text() == "keep"
    assert str(blocks / "sky130-drop") in err


def test_sync_manifest_non_directory_target_changes_nothing(sync):
    def plain_file(blocks):
        shutil.rmtree(blocks / "sky130-drop")
        (blocks / "sky130-drop").write_text("not a block")

    rc, manifest, blocks, _, err = sync(
        [_entry("sky130-a"), _entry("sky130-drop"), _entry("sky130-keep")],
        ["sky130-keep"],
        prepare=plain_file,
    )
    assert rc == 1
    assert _slugs(manifest) == ["sky130-a", "sky130-drop", "sky130-keep"]
    assert _layout(blocks, "sky130-a").is_file()
    assert (blocks / "sky130-drop").read_text() == "not a block"
    assert str(blocks / "sky130-drop") in err


def test_sync_manifest_failed_inventory_read_changes_nothing(sync):
    def offline(*a):
        raise ic.IngestError("gh failed")

    rc, manifest, blocks, _, err = sync(
        [_entry("sky130-drop"), _entry("sky130-keep")], offline
    )
    assert rc == 1
    assert _slugs(manifest) == ["sky130-drop", "sky130-keep"]
    assert _layout(blocks, "sky130-drop").is_file()
    assert "gh failed" in err


def test_sync_manifest_failed_removal_keeps_manifest_for_retry(sync, monkeypatch):
    real_rmtree = shutil.rmtree

    def busy(path, *args, **kwargs):
        if Path(path).name == "sky130-b":
            raise PermissionError("busy")
        real_rmtree(path, *args, **kwargs)

    entries = [_entry("sky130-a"), _entry("sky130-b"), _entry("sky130-keep")]
    monkeypatch.setattr(shutil, "rmtree", busy)
    rc, manifest, blocks, _, err = sync(entries, ["sky130-keep"])
    assert rc == 1
    assert _slugs(manifest) == ["sky130-a", "sky130-b", "sky130-keep"]
    assert not (blocks / "sky130-a").exists()
    assert _layout(blocks, "sky130-b").is_file()
    assert str(blocks / "sky130-b") in err

    # A retry still finds both dropped slugs in the old manifest.
    monkeypatch.setattr(shutil, "rmtree", real_rmtree)
    argv = ["--sync-manifest", "--manifest", str(manifest)]
    assert ic.main([*argv, "--blocks-dir", str(blocks)]) == 0
    assert _slugs(manifest) == ["sky130-keep"]
    assert _tree(blocks) == sorted([*UNLISTED, "sky130-keep", *ROOT_FILES])


def test_sync_manifest_dry_run_changes_nothing(sync):
    rc, manifest, blocks, out, err = sync(
        [_entry("sky130-drop"), _entry("sky130-keep")], ["sky130-keep"], "--dry-run"
    )
    assert rc == 0
    assert _slugs(manifest) == ["sky130-drop", "sky130-keep"]
    assert _layout(blocks, "sky130-drop").is_file()
    assert _removals(out, "would remove") == [
        f"ingest-canary: would remove {blocks / 'sky130-drop'}"
    ]
    assert f"ingest-canary: would write 1 entries to {manifest}" in out
    assert _removals(out, "removed") == []
    assert err == ""


def test_sync_manifest_dry_run_refuses_unsafe_target(sync):
    unsafe = dict(_entry("sky130-x"), slug="..")
    rc, manifest, blocks, out, err = sync(
        [unsafe, _entry("sky130-keep")], ["sky130-keep"], "--dry-run"
    )
    assert rc == 1
    assert _slugs(manifest) == ["..", "sky130-keep"]
    assert _removals(out, "would remove") == []
    assert repr("..") in err


def test_sync_manifest_with_check_passes_once_pruned(sync):
    rc, manifest, blocks, out, err = sync(
        [_entry("sky130-drop"), _entry("sky130-keep")],
        ["sky130-keep"],
        "--check-manifest",
    )
    assert rc == 0
    assert not (blocks / "sky130-drop").exists()
    assert "ingest-canary: with layout: 0, without layout: 1" in out
    assert f"ingest-canary: manifest {manifest} matches the forge" in out
    assert err == ""


def test_check_manifest_alone_never_removes(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(ic, "list_public_repos", lambda *a: ["sky130-keep"])
    manifest = _write_manifest(tmp_path, [_entry("sky130-drop"), _entry("sky130-keep")])
    blocks = _block_tree(tmp_path / "blocks", ["sky130-drop", "sky130-keep"])
    for flags in ([], ["--dry-run"]):
        argv = ["--check-manifest", "--manifest", str(manifest)]
        argv += ["--blocks-dir", str(blocks), *flags]
        assert ic.main(argv) == 1
        assert _slugs(manifest) == ["sky130-drop", "sky130-keep"]
        assert _layout(blocks, "sky130-drop").is_file()
    assert "2AMLogic/sky130-drop is no longer public" in capsys.readouterr().err
