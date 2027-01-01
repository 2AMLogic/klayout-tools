"""Shared fixtures for the release-asset ingest tests (issue #12446).

A checkout with no layout whose `klt artifact` manifest stores one, a fake
forge (`Forge`) serving release bytes in place of the two `gh api` reads in
`scripts/_canary_release.py`, and the assertions a release-sourced card
must meet.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from pathlib import Path

import klayout.db as kdb

from ingest_canary_helpers import _write_manifest, cr, ic

REPO = "2AMLogic/sky130-stored"
RUN = "20260811-221633-a0ee5e7"
MANIFEST = "manifests/artifacts/layout-top.manifest.json"
PUBLISHED = "2026-12-02T00:00:00Z"


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def gds_bytes(tmp_path: Path, cell: str) -> bytes:
    """A one-box GDS holding the single cell `cell`, as bytes."""
    layout = kdb.Layout()
    layout.create_cell(cell).shapes(layout.layer(1, 0)).insert(kdb.Box(0, 0, 10, 10))
    path = tmp_path / f"{cell}.gds"
    layout.write(str(path))
    return path.read_bytes()


def entry(name: str, data: bytes) -> dict:
    """A `klt artifact` manifest entry storing `data` as `name`."""
    digest = sha256(data)
    return {
        "sha256": digest,
        "size": len(data),
        "kind": "evidence",
        "producer": {
            "tool": "klt",
            "version": "0.8.0",
            "loom.repo": REPO,
            "commit": None,
        },
        "uri": f"artifact:evidence/2AMLogic__sky130-stored/{digest[:2]}/{digest}",
        "name": name,
        "media_type": "application/octet-stream",
    }


def manifest(repo_dir: Path, relative: str, entries: list[dict]) -> None:
    path = repo_dir / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"schema_version": 1, "entries": entries}))


def git(repo_dir: Path, *args: str) -> str:
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.com")
    result = subprocess.run(
        ["git", "-C", str(repo_dir), *identity, "-c", "commit.gpgsign=false", *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def commit(repo_dir: Path) -> str:
    """Commit everything in `repo_dir` and return the sha a refresh pins."""
    repo_dir.mkdir(parents=True, exist_ok=True)
    if not (repo_dir / ".git").exists():
        git(repo_dir, "init", "--quiet")
    git(repo_dir, "add", "--all", "--force")
    git(repo_dir, "commit", "--quiet", "--allow-empty", "-m", "fixture")
    return git(repo_dir, "rev-parse", "HEAD")


def asset(tag: str, name: str, data: bytes | None, *, id: int, published=PUBLISHED):
    """A listed release asset; `data` is what it serves and, when given,
    what the forge's digest names."""
    return cr.ReleaseAsset(
        id=id,
        tag=tag,
        name=name,
        url=f"https://github.com/{REPO}/releases/download/{tag}/{name}",
        digest=sha256(data) if data is not None else None,
        published_at=published,
    )


class Forge:
    """The two forge reads, over served bytes: what to list, what each asset
    serves, which downloads to refuse, and what was downloaded."""

    def __init__(
        self,
        monkeypatch,
        *assets: cr.ReleaseAsset,
        served: dict[int, bytes] | None = None,
    ):
        self.listed = list(assets)
        self.served = served or {}
        self.refused: set[int] = set()
        self.downloads: list[cr.ReleaseAsset] = []
        self.listed_calls: list[str] = []
        monkeypatch.setattr(cr, "release_assets", self.release_assets)
        monkeypatch.setattr(cr, "download_asset", self.download_asset)

    def release_assets(self, repo: str) -> list[cr.ReleaseAsset]:
        self.listed_calls.append(repo)
        return self.listed

    def download_asset(self, repo: str, asset: cr.ReleaseAsset, dest_dir: Path) -> Path:
        self.downloads.append(asset)
        if asset.id in self.refused:
            raise ic.IngestError(
                f"release asset {asset.tag}/{asset.name} is unavailable"
            )
        dest = dest_dir / asset.name
        dest.write_bytes(self.served[asset.id])
        return dest


def build(repo_dir: Path, block: Path, **kwargs) -> dict:
    """The card of a refresh at a commit of `repo_dir` as it is now."""
    ref = commit(repo_dir)
    record = ic.build_layout_json(
        repo_dir, repo=REPO, ref=ref, slug="sky130-stored", block_dir=block, **kwargs
    )
    assert record["source"]["ref"] == ref
    return record


def snapshot(block: Path) -> dict[str, bytes]:
    return {
        p.relative_to(block).as_posix(): p.read_bytes()
        for p in sorted(block.rglob("*"))
        if p.is_file()
    }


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


def run_manifest(tmp_path: Path, monkeypatch, repos: dict[str, Path]) -> int:
    """A `--manifest` run over `repos` (slug to checkout), each pinned at a
    commit of what it holds now; returns the exit status."""
    heads = {slug: (repo_dir, commit(repo_dir)) for slug, repo_dir in repos.items()}
    monkeypatch.setattr(ic, "assert_public_repo", lambda repo: None)
    monkeypatch.setattr(
        ic, "clone_repo", lambda repo, cache, ref: heads[repo.split("/")[1]]
    )
    entries = [
        {"repo": f"2AMLogic/{slug}", "slug": slug, "pdk": None, "ref": None}
        for slug in repos
    ]
    dirs = ["--blocks-dir", str(tmp_path / "blocks")]
    dirs += ["--cache-dir", str(tmp_path / "cache")]
    return ic.main(["--manifest", str(_write_manifest(tmp_path, entries)), *dirs])


def previous_output(block: Path) -> dict[str, bytes]:
    """What an earlier refresh left: a card, a render, and an oversized copy
    of the same filename the release now uses."""
    output = block / "output"
    (output / "renders").mkdir(parents=True)
    (output / "layout.json").write_text(
        json.dumps({"slug": "sky130-stored", "old": True})
    )
    (output / "renders" / "overview.png").write_bytes(b"stale render")
    (output / "top.gds").write_bytes(b"\x00\x06old oversized copy" * 10)
    return snapshot(block)


def assert_card_from_release(
    record: dict, data: bytes, url: str, path="layout/top.gds"
):
    """Counts from the verified bytes, the URL and digest recorded, no
    staged copy named and nothing downloadable."""
    assert record["status"] == "ok"
    assert record["layer_count"] == record["cell_count"] == 1
    assert record["instance_count"] == 0
    assert "layout_file" not in record
    assert record["downloadable"] is False
    assert re.fullmatch(r"[0-9a-f]{40}", record["source"]["ref"])
    assert {k: v for k, v in record["source"].items() if k != "ref"} == {
        "repo": REPO,
        "path": path,
        "url": url,
        "sha256": sha256(data),
    }
