"""Shared fixtures for the release-asset ingest tests (issue #12446).

A checkout with no layout whose `klt artifact` manifest stores one, a fake
forge (`Forge`) serving release bytes in place of the two `gh api` reads in
`scripts/_canary_release.py`, and the assertions a release-sourced card
must meet.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import klayout.db as kdb

from ingest_canary_helpers import cr, ic

REPO = "2AMLogic/sky130-stored"
REF = "c" * 40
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
    return ic.build_layout_json(
        repo_dir, repo=REPO, ref=REF, slug="sky130-stored", block_dir=block, **kwargs
    )


def snapshot(block: Path) -> dict[str, bytes]:
    return {
        p.relative_to(block).as_posix(): p.read_bytes()
        for p in sorted(block.rglob("*"))
        if p.is_file()
    }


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
    assert record["source"] == {
        "repo": REPO,
        "ref": REF,
        "path": path,
        "url": url,
        "sha256": sha256(data),
    }
