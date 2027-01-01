"""Stage a canary layout within the limit, or take it from the release.

`resolve_layout` is the one entry `ingest-canary.py`'s `build_layout_json`
calls. It decides which stream a refresh measures and what the card records
(issue #12446):

* A layout the checkout holds (`locate`, the tree search) is copied into
  ``blocks/<slug>/output/`` only while it is at most ``MAX_STAGED_LAYOUT_BYTES``,
  counted before gzip. A larger one is measured and rendered where it lies in
  the checkout. A copy
  of it already under ``output/`` stays referenced while it is byte-identical
  and is never replaced, so no new oversized layout bytes enter ``blocks/``.
* A layout a ``*.manifest.json`` of the pinned commit (a ``klt artifact``
  manifest) stores, with no file at its ``name``, is the canary's published release
  asset named the entry's basename, or that plus ``.gz``, whose
  **uncompressed** bytes hash to the entry's ``sha256``. Another stream in the
  checkout does not stand in for it (`_may_displace`). The asset downloads
  into a scratch directory and is never staged; the card records the asset
  URL and the verified digest. A failure here raises `IngestError` before a
  byte of the block is written, so the previous output stays intact.
* Otherwise there is no stream and the card stays a simulation-evidence card.

The two forge reads, `release_assets` and `download_asset`, are the only
network calls; tests monkeypatch them.
"""

from __future__ import annotations

import filecmp
import json
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from _canary_errors import IngestError
from _canary_gzip import DAMAGED_GZIP, exceeds, served_and_inflated_digests
from _canary_layout_streams import (
    build_top,
    find_via_layout_evidence,
    is_routed,
    select_best_gds,
)
from _canary_pointer import (
    current_run,
    layout_source,
    recorded_release_url,
    recorded_stream_name,
)
from _canary_stored import stored_layouts

#: New layout bytes this repository stages under ``blocks/``: 5 MB as
#: produced, before any transport compression.
MAX_STAGED_LAYOUT_BYTES = 5_000_000
#: The Pages download limit a staged copy must fit to be served. Only the
#: copies already committed above the staging limit are still measured
#: against it.
MAX_PAGES_ASSET_BYTES = 25 * 1024 * 1024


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
        assets = [
            _listed_asset(release, asset)
            for page in json.loads(result.stdout)
            for release in page
            if not release.get("draft")
            for asset in release["assets"]
        ]
    except (AttributeError, TypeError, KeyError, ValueError) as exc:
        raise IngestError(
            f"`gh api repos/{repo}/releases` did not return a list of release "
            f"pages: {type(exc).__name__}: {exc}"
        ) from None
    return sorted(assets, key=lambda asset: asset.published_at, reverse=True)


def _listed_asset(release: dict[str, Any], asset: dict[str, Any]) -> ReleaseAsset:
    digest = asset.get("digest") or ""
    listed = ReleaseAsset(
        id=asset["id"],
        tag=release["tag_name"],
        name=asset["name"],
        url=asset["browser_download_url"],
        digest=digest.removeprefix("sha256:").lower() or None,
        published_at=release.get("published_at") or "",
    )
    texts = (listed.tag, listed.name, listed.url, listed.published_at)
    if not isinstance(listed.id, int) or not all(isinstance(t, str) for t in texts):
        raise TypeError(f"malformed asset record {asset!r}")
    return listed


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
    the layout, and fails like any other mismatch. So does a damaged gzip.
    """
    tried = []
    for asset in candidates:
        label = f"{asset.tag}/{asset.name}"
        try:
            path = download_asset(repo, asset, workdir)
        except OSError as exc:
            raise IngestError(
                f"could not download release asset {label} of {repo}: {exc}"
            ) from exc
        try:
            served, inflated = served_and_inflated_digests(path)
        except (*DAMAGED_GZIP, OSError) as exc:
            tried.append(f"{label} does not inflate ({type(exc).__name__}: {exc})")
            continue
        if inflated == sha256:
            return path, asset
        if served == sha256:
            tried.append(
                f"{label}: its gzip bytes hash to the recorded digest but its "
                f"inflated GDS hashes to {inflated[:12]}…"
            )
        else:
            tried.append(f"{label} inflates to {inflated[:12]}…")
    raise IngestError(
        f"no release asset of {repo} inflates to the sha256 {sha256[:12]}… recorded "
        f"for {name} (the gallery verifies the uncompressed GDS); tried "
        f"{len(tried)}: {'; '.join(tried)}"
    )


def _sole_best(repo: str, released: list[str]) -> str | None:
    """The one released stream that can be the block: the routed one, else
    the only one, unless that is a pre-pad-ring `_inner` export. The tree
    search settles a tie by sorted path; a release must not."""
    routed = [name for name in released if is_routed(Path(name))]
    best = routed or released
    if len(best) > 1:
        raise IngestError(
            f"ambiguous stored layouts of {repo}: release assets match {len(best)} "
            f"streams and {'each' if routed else 'none'} is routed: {', '.join(best)}"
        )
    return best[0] if select_best_gds([Path(n) for n in best], strict=True) else None


def _sole_digest(repo: str, name: str, digests: set[str]) -> str:
    """The one digest the manifests pin `name` to, or `IngestError`."""
    if not digests:
        raise IngestError(
            f"stored layout {name} of {repo} has a release asset, but no manifest "
            "entry for it records a valid sha256 to verify the asset against"
        )
    if len(digests) > 1:
        shown = ", ".join(sorted(d[:12] + "…" for d in digests))
        raise IngestError(
            f"ambiguous stored layout {name} of {repo}: its manifests record "
            f"{len(digests)} digests ({shown}); which revision is current "
            "cannot be told"
        )
    return next(iter(digests))


def _pick_declared(
    stored: dict[str, set[str]],
    repo: str,
    named: tuple[str, str] | None,
    previous_url: str | None,
) -> tuple[str, str, list[ReleaseAsset]] | None:
    """Pick a stored stream, its digest and the assets that could supply it.

    `named` is the stored stream an explicit record names as the layout, and
    that record. Check it before narrowing the choice to released streams: a
    sub-block's release cannot stand in for a missing top.
    """
    assets = release_assets(repo)
    matches = {
        name: matching_assets(assets, name, digests) for name, digests in stored.items()
    }
    released = sorted(name for name, candidates in matches.items() if candidates)
    if not released and not previous_url:
        return None
    if named is not None:
        name, record = named
        if not matches[name]:
            origin = f" from {previous_url}" if previous_url else ""
            raise IngestError(
                f"{record} of {repo} names {name}{origin}, which a manifest still "
                "stores, but no published release asset carries it"
            )
    elif (best := _sole_best(repo, released)) is not None:
        name = best
    else:
        return None
    return name, _sole_digest(repo, name, stored[name]), matches[name]


def _may_displace(name: str, tree: str, recorded: str | None, final: bool) -> bool:
    """Whether the stored stream `name`, once released, is the layout although
    the checkout holds `tree`.

    A finished stream wins (routed, or for `tree` also named by the canary's
    own record). Between equals `tree` stays only when the card names it.
    """
    if is_routed(Path(name)) != final:
        return not final
    return tree != recorded


def _release_candidates(
    stored: dict[str, set[str]],
    repo_dir: Path,
    run_dir: Path | None,
    tree: Path | None,
    recorded: str | None,
) -> tuple[dict[str, set[str]], tuple[str, str] | None]:
    """The stored streams a release may supply instead of `tree`, and the one
    an explicit record names, with that record: the card, then the current
    run's `build.json` (which yields to a routed stream in the checkout)."""
    if recorded in stored:
        return stored, (recorded, "the card")
    top = build_top(run_dir) if run_dir is not None else None
    if top is not None and not (tree is not None and is_routed(tree)):
        name = top.relative_to(repo_dir).as_posix()
        if name in stored:
            return stored, (name, "the current run's build.json")
    if tree is None or not stored:
        return stored, None
    final = is_routed(tree) or tree in (top, find_via_layout_evidence(repo_dir))
    name = tree.relative_to(repo_dir).as_posix()
    return {
        n: d for n, d in stored.items() if _may_displace(n, name, recorded, final)
    }, None


def _release_stream(
    repo: str,
    ref: str,
    repo_dir: Path,
    block_dir: Path,
    component: Path | None,
    tree: Path | None,
) -> LayoutStream | None:
    """The verified release stream, or None when no release supplies the
    layout and the checkout's own answer (`tree`, or no layout) stands."""
    run_dir = current_run(component, repo_dir) if component is not None else None
    recorded = recorded_stream_name(block_dir, repo)
    stored, named = _release_candidates(
        stored_layouts(repo_dir, ref, run_dir), repo_dir, run_dir, tree, recorded
    )
    if not stored:
        return None
    url = recorded_release_url(block_dir, repo)
    picked = _pick_declared(stored, repo, named, url)
    kept = tree.relative_to(repo_dir).as_posix() if tree else "in design"
    if picked is None:
        if url and tree is None:
            raise IngestError(
                f"the card of {repo} took {recorded} from {url}, but no published "
                f"release asset supplies a block layout for {', '.join(sorted(stored))}"
            )
        print(
            f"ingest-canary: {block_dir.name}: kept {kept}, no release asset "
            f"declares a block layout: {', '.join(sorted(stored))}",
            file=sys.stderr,
        )
        return None
    name, sha256, candidates = picked
    if tree is not None:
        print(
            f"ingest-canary: {block_dir.name}: {name} comes from its release asset; "
            f"the checkout's {kept} is not the layout",
            file=sys.stderr,
        )
    workdir = tempfile.TemporaryDirectory(prefix="klt-canary-release-")
    try:
        path, asset = _fetch_verified(
            repo, name, sha256, candidates, Path(workdir.name)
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
    """Stage `gds_path` when it fits the limit; otherwise measure it in place.

    A gzipped stream must fit both as it is and as produced, so one that does
    not inflate is not staged. A copy already committed above the limit is
    never written over, not even by an upstream revision that fits: it is
    named while it is byte-identical and left unnamed once upstream differs.
    """
    limit = MAX_STAGED_LAYOUT_BYTES
    source = layout_source(repo, ref, repo_dir, gds_path, component)
    size = gds_path.stat().st_size
    existing = block_dir / "output" / gds_path.name
    held = existing.stat().st_size if existing.is_file() else 0
    over = exceeds(gds_path, limit)
    if size > limit:
        reason = f"is {size:,} bytes, over the {limit:,}-byte"
    elif over:
        reason = f"is {size:,} bytes of gzip, inflating to over the {limit:,}-byte"
    elif over is None:
        reason = f"does not inflate, so nothing shows it is within the {limit:,}-byte"
    else:
        reason = f"differs from the {held:,}-byte committed copy, kept over the"
    if over is False and not (held and exceeds(existing, limit)):
        if not dry_run:
            existing.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(gds_path, existing)
    elif not (held and filecmp.cmp(gds_path, existing, shallow=False)):
        print(
            f"ingest-canary: {block_dir.name}: {source['path']} {reason} staging "
            "limit; measured in place, not staged",
            file=sys.stderr,
        )
        return LayoutStream(gds_path, source, layout_file=None, downloadable=False)
    return LayoutStream(
        gds_path,
        source,
        layout_file=existing.name,
        downloadable=size <= MAX_PAGES_ASSET_BYTES,
    )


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
    released = _release_stream(repo, ref, repo_dir, block_dir, component, gds_path)
    if released is not None:
        return released
    if gds_path is None:
        return LayoutStream(None, layout_source(repo, ref, repo_dir, None, component))
    return _checkout_stream(
        gds_path, component, repo_dir, block_dir, repo, ref, dry_run
    )
