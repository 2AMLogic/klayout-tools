"""Stage a canary layout within the limit, or take it from the release.

`resolve_layout` is the one entry `ingest-canary.py`'s `build_layout_json`
calls. It decides which stream a refresh measures and what the card records
(issue #12446):

* A layout the checkout holds (`locate`, the tree search) is copied into
  ``blocks/<slug>/output/`` only while it is at most ``MAX_STAGED_LAYOUT_BYTES``.
  A larger one is measured and rendered where it lies in the checkout. A copy
  of it already under ``output/`` stays referenced while it is byte-identical
  and is never replaced, so no new oversized layout bytes enter ``blocks/``.
* When the checkout holds no layout but a committed ``*.manifest.json`` (a
  ``klt artifact`` manifest) stores one, the stream is the canary's published
  release asset named the entry's basename, or that plus ``.gz``, whose
  **uncompressed** bytes hash to the entry's ``sha256``. The asset downloads
  into a scratch directory and is never staged; the card records the asset
  URL and the verified digest. A failure here raises `IngestError` before a
  byte of the block is written, so the previous output stays intact.
* Otherwise there is no stream and the card stays a simulation-evidence card.

The two forge reads, `release_assets` and `download_asset`, are the only
network calls; tests monkeypatch them.
"""

from __future__ import annotations

import filecmp
import gzip
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from _canary_errors import IngestError
from _canary_layout_inventory import POINTER_RUN_DIR_NAME, is_excluded_search_dir
from _canary_layout_streams import file_within, is_layout_name, select_best_gds
from _canary_pointer import current_run, layout_source, recorded_stream_name

#: New layout bytes this repository stages under ``blocks/``: 5 MB as
#: produced, before any transport compression.
MAX_STAGED_LAYOUT_BYTES = 5_000_000
#: The Pages download limit a staged copy must fit to be served. Only the
#: copies already committed above the staging limit are still measured
#: against it.
MAX_PAGES_ASSET_BYTES = 25 * 1024 * 1024

_GZIP_MAGIC = b"\x1f\x8b"
_CHUNK = 1 << 20
_MANIFEST_SUFFIX = ".manifest.json"
_SHA256_RE = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class ReleaseAsset:
    """One asset of a published release, as the forge lists it."""

    id: int
    tag: str
    name: str
    url: str
    digest: str | None  # the forge's sha256 of the bytes it serves, when given
    published_at: str


@dataclass
class LayoutStream:
    """The stream a refresh measures, and the provenance its card records.

    A context manager: on exit it removes the scratch directory a release
    asset was downloaded into, after the caller has measured and rendered it.
    """

    path: Path | None  # None: no layout, a simulation-evidence card
    source: dict[str, str]
    layout_file: str | None = None  # the staged copy the card names, if any
    downloadable: bool = True
    workdir: tempfile.TemporaryDirectory[str] | None = None

    def card_fields(self) -> dict[str, Any]:
        """The optional fields a card takes from this stream."""
        return {"layout_file": self.layout_file} if self.layout_file else {}

    def __enter__(self) -> LayoutStream:
        return self

    def __exit__(self, *exc: object) -> None:
        if self.workdir is not None:
            self.workdir.cleanup()


# --------------------------------------------------------------------------- #
# Forge reads (monkeypatched by tests)
# --------------------------------------------------------------------------- #


def release_assets(repo: str) -> list[ReleaseAsset]:
    """Every asset of `repo`'s published releases, newest release first.

    `gh api repos/<repo>/releases --paginate --slurp` is the source of truth
    and any failure raises `IngestError`, never an empty list (which would
    read as "this canary published nothing"). Drafts are not published.
    """
    result = subprocess.run(
        ["gh", "api", f"repos/{repo}/releases", "--paginate", "--slurp"],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        stderr = result.stderr.strip() or "no error output"
        raise IngestError(
            f"could not list the releases of {repo} via `gh api` "
            f"(exit {result.returncode}): {stderr}"
        )
    try:
        pages = json.loads(result.stdout)
        listed = [
            (release, asset)
            for page in pages
            for release in page
            for asset in release["assets"]
        ]
    except (TypeError, KeyError, ValueError):
        raise IngestError(
            f"`gh api repos/{repo}/releases` did not return a list of release pages"
        ) from None
    assets = []
    for release, asset in listed:
        if release.get("draft"):
            continue
        digest = asset.get("digest") or ""
        assets.append(
            ReleaseAsset(
                id=asset["id"],
                tag=release["tag_name"],
                name=asset["name"],
                url=asset["browser_download_url"],
                digest=digest.removeprefix("sha256:").lower() or None,
                published_at=release.get("published_at") or "",
            )
        )
    return sorted(assets, key=lambda asset: asset.published_at, reverse=True)


def download_asset(repo: str, asset: ReleaseAsset, dest_dir: Path) -> Path:
    """Fetch `asset` into `dest_dir/<asset.name>`, or raise `IngestError`.

    `gh api .../releases/assets/<id>` with `Accept: application/octet-stream`
    streams the exact asset listed, by id rather than by a name pattern.
    """
    dest = dest_dir / asset.name
    with dest.open("wb") as handle:
        result = subprocess.run(
            [
                "gh",
                "api",
                f"repos/{repo}/releases/assets/{asset.id}",
                "-H",
                "Accept: application/octet-stream",
            ],
            stdout=handle,
            stderr=subprocess.PIPE,
        )
    stderr = result.stderr.decode(errors="replace").strip()
    if result.returncode != 0 or not dest.stat().st_size:
        dest.unlink(missing_ok=True)
        raise IngestError(
            f"release asset {asset.tag}/{asset.name} of {repo} is unavailable "
            f"(exit {result.returncode}): {stderr or 'no error output'}"
        )
    return dest


# --------------------------------------------------------------------------- #
# Digests
# --------------------------------------------------------------------------- #


def served_and_inflated_digests(path: Path) -> tuple[str, str]:
    """sha256 of the bytes served and of what they inflate to when they are
    gzip; the same digest for a plain stream."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        head = handle.read(_CHUNK)
        digest.update(head)
        for chunk in iter(lambda: handle.read(_CHUNK), b""):
            digest.update(chunk)
    served = digest.hexdigest()
    if not head.startswith(_GZIP_MAGIC):
        return served, served
    inflated = hashlib.sha256()
    with gzip.open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(_CHUNK), b""):
            inflated.update(chunk)
    return served, inflated.hexdigest()


# --------------------------------------------------------------------------- #
# The layouts the checkout's artifact manifests store
# --------------------------------------------------------------------------- #


def artifact_manifests(repo_dir: Path) -> list[Path]:
    """Every `*.manifest.json` under the checkout, sorted, hidden trees skipped."""
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(repo_dir):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        found.extend(
            Path(dirpath) / name
            for name in filenames
            if name.endswith(_MANIFEST_SUFFIX)
        )
    return sorted(found)


def _stored_entries(path: Path, repo_dir: Path) -> Iterator[tuple[str, str]]:
    """`(name, sha256)` of every layout-bearing entry of a `klt artifact`
    manifest at `path`. Deliberately lenient: canaries keep other tools'
    `*.manifest.json` files and `klt` test fixtures beside their own, so a
    file that is not `{entries: [...]}` is not theirs to read, and only an
    entry carrying a `name` and a sha256 is taken. The download's digest
    check is what the refresh trusts, not this read."""
    if not file_within(path, repo_dir):
        return
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        return
    for entry in data["entries"]:
        if not isinstance(entry, dict):
            continue
        name, sha256 = entry.get("name"), entry.get("sha256")
        if (
            isinstance(name, str)
            and isinstance(sha256, str)
            and _SHA256_RE.match(sha256)
        ):
            yield name, sha256


def _is_stored_name(name: str, repo_dir: Path) -> bool:
    """A repo-relative stream the tree search would accept, with no copy in
    the checkout (a copy is the tree search's to find)."""
    path = Path(name)
    if path.is_absolute() or ".." in path.parts or not is_layout_name(path.name):
        return False
    if any(
        p != POINTER_RUN_DIR_NAME and is_excluded_search_dir(p)
        for p in path.parent.parts
    ):
        return False
    return not (repo_dir / path).exists()


def stored_layouts(repo_dir: Path, run_dir: Path | None) -> dict[str, set[str]]:
    """The streams the checkout's manifests store, each with its digests.

    An entry counts when its `name` is a stream the tree search accepts and
    the checkout holds no such file. When a pointer resolved to a run with
    no usable stream (`run_dir`), only a path inside that run counts: the
    pointer stays authoritative, and a stored export of an older run is not
    the layout.
    """
    stored: dict[str, set[str]] = {}
    for path in artifact_manifests(repo_dir):
        for name, sha256 in _stored_entries(path, repo_dir):
            inside = run_dir is None or (repo_dir / name).is_relative_to(run_dir)
            if inside and _is_stored_name(name, repo_dir):
                stored.setdefault(name, set()).add(sha256)
    return stored


# --------------------------------------------------------------------------- #
# Resolution
# --------------------------------------------------------------------------- #


def matching_assets(
    assets: list[ReleaseAsset], name: str, digests: set[str]
) -> list[ReleaseAsset]:
    """The assets that could hold the stored stream `name`: named its
    basename or that plus `.gz`, the forge digest's match first, then the
    newest release first (earlier revisions of the same asset follow)."""
    base = PurePosixPath(name).name
    wanted = {base, base + ".gz"}
    by_release = sorted(
        (a for a in assets if a.name in wanted),
        key=lambda a: a.published_at,
        reverse=True,
    )
    return sorted(by_release, key=lambda a: a.digest not in digests)


def _fetch_verified(
    repo: str, name: str, sha256: str, candidates: list[ReleaseAsset], workdir: Path
) -> tuple[Path, ReleaseAsset]:
    """Download the candidates until one inflates to `sha256`.

    Only the inflated GDS is checked: an asset whose gzip bytes hash to the
    recorded digest is a pin on the wrapper (as batch DRC takes it), not on
    the layout, and fails like any other mismatch.
    """
    tried = []
    for asset in candidates:
        path = download_asset(repo, asset, workdir)
        served, inflated = served_and_inflated_digests(path)
        if inflated == sha256:
            return path, asset
        tried.append((asset, served == sha256, inflated))
    detail = "; ".join(
        f"{a.tag}/{a.name}: its gzip bytes hash to the recorded digest but its "
        f"inflated GDS hashes to {inflated[:12]}…"
        if compressed
        else f"{a.tag}/{a.name} inflates to {inflated[:12]}…"
        for a, compressed, inflated in tried
    )
    raise IngestError(
        f"no release asset of {repo} inflates to the sha256 {sha256[:12]}… recorded "
        f"for {name} (the gallery verifies the uncompressed GDS); tried "
        f"{len(tried)}: {detail}"
    )


def _pick_declared(
    declared: dict[str, set[str]], repo: str, prefer_name: str | None
) -> tuple[str, str] | None:
    """The one stored stream a release declared, with its digest, or None
    when the only match is a lone `*_inner*` export (no block layout).

    The card being refreshed names the stream when it can (`prefer_name`);
    otherwise a routed stream wins, and failing that the choice must be
    unambiguous. One stream recorded under several digests is ambiguous too:
    which revision is current cannot be told.
    """
    names = sorted(declared)
    pick = (
        Path(prefer_name)
        if prefer_name in declared
        else select_best_gds([Path(n) for n in names], strict=True)
    )
    if pick is None:
        if len(names) > 1:
            raise IngestError(
                f"ambiguous stored layouts of {repo}: release assets match "
                f"{len(names)} streams and none is routed: {', '.join(names)}"
            )
        return None
    name = pick.as_posix()
    if len(declared[name]) > 1:
        shown = ", ".join(sorted(d[:12] + "…" for d in declared[name]))
        raise IngestError(
            f"ambiguous stored layout {name} of {repo}: its manifests record "
            f"{len(declared[name])} digests ({shown}); which revision is current "
            "cannot be told"
        )
    return name, next(iter(declared[name]))


def _release_stream(
    repo: str, ref: str, repo_dir: Path, block_dir: Path, component: Path | None
) -> LayoutStream:
    source = layout_source(repo, ref, repo_dir, None, component)
    run_dir = current_run(component, repo_dir) if component is not None else None
    stored = stored_layouts(repo_dir, run_dir)
    if not stored:
        return LayoutStream(None, source)
    assets = release_assets(repo)
    declared = {n: d for n, d in stored.items() if matching_assets(assets, n, d)}
    picked = (
        _pick_declared(declared, repo, recorded_stream_name(block_dir, repo))
        if declared
        else None
    )
    if picked is None:
        print(
            f"ingest-canary: {block_dir.name}: stored layout(s) kept in design, "
            f"no release asset declares a block layout: {', '.join(sorted(stored))}",
            file=sys.stderr,
        )
        return LayoutStream(None, source)
    name, sha256 = picked
    workdir = tempfile.TemporaryDirectory(prefix="klt-canary-release-")
    try:
        path, asset = _fetch_verified(
            repo,
            name,
            sha256,
            matching_assets(assets, name, declared[name]),
            Path(workdir.name),
        )
    except BaseException:
        workdir.cleanup()
        raise
    provenance = {
        "repo": repo,
        "ref": ref,
        "path": name,
        "url": asset.url,
        "sha256": sha256,
    }
    return LayoutStream(
        path, provenance, layout_file=None, downloadable=False, workdir=workdir
    )


def _checkout_stream(
    gds_path: Path,
    component: Path | None,
    repo_dir: Path,
    block_dir: Path,
    repo: str,
    ref: str,
    dry_run: bool,
) -> LayoutStream:
    """Stage `gds_path` when it fits the limit; otherwise measure it in place."""
    source = layout_source(repo, ref, repo_dir, gds_path, component)
    existing = block_dir / "output" / gds_path.name
    if gds_path.stat().st_size <= MAX_STAGED_LAYOUT_BYTES:
        staged = gds_path if dry_run else _copy(gds_path, existing)
        return LayoutStream(
            gds_path,
            source,
            layout_file=staged.name,
            downloadable=staged.stat().st_size <= MAX_PAGES_ASSET_BYTES,
        )
    if existing.is_file() and filecmp.cmp(gds_path, existing, shallow=False):
        return LayoutStream(
            gds_path,
            source,
            layout_file=existing.name,
            downloadable=existing.stat().st_size <= MAX_PAGES_ASSET_BYTES,
        )
    size = f"{gds_path.stat().st_size:,}"
    print(
        f"ingest-canary: {block_dir.name}: {source['path']} is {size} bytes, over "
        f"the {MAX_STAGED_LAYOUT_BYTES:,}-byte staging limit; measured in place, "
        "not staged",
        file=sys.stderr,
    )
    return LayoutStream(gds_path, source, layout_file=None, downloadable=False)


def _copy(gds_path: Path, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(gds_path, dest)
    return dest


def resolve_layout(
    repo_dir: Path,
    block_dir: Path,
    repo: str,
    ref: str,
    *,
    prefer: Path | None,
    locate: Callable[..., tuple[Path | None, Path | None]],
    dry_run: bool,
) -> LayoutStream:
    """The stream this refresh measures; see the module docstring."""
    gds_path, component = locate(repo_dir, prefer)
    if gds_path is not None:
        return _checkout_stream(
            gds_path, component, repo_dir, block_dir, repo, ref, dry_run
        )
    return _release_stream(repo, ref, repo_dir, block_dir, component)
