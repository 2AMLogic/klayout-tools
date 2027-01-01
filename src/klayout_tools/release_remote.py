"""A block release on GitHub: check the published copy, and publish a
package (``klt release check --repo/--tag`` and ``klt release publish``,
issue #12407).

Both go through the ``gh`` CLI -- the one external tool this verb wraps --
so authentication, hosts and rate limits are ``gh``'s. Every call is one
:func:`_gh` invocation; a failed one raises
:class:`~.release_package.ReleaseError` carrying the command and its stderr,
and the ``gh`` version reported is the one ``gh --version`` printed, ``null``
when that cannot be parsed.

**Checking** downloads the release's assets into a scratch directory, runs
the local package check on them, and adds what only the forge can answer:
the tag resolves -- through an annotated tag to its commit -- to the commit
the provenance names, the release is not a draft, and a package that is not
a passing release is flagged as a GitHub pre-release.

**Publishing** refuses by default to touch a tag that already has a release,
and refuses a tag that resolves to another commit, before it changes
anything. What it then creates is read back and compared with what was asked
for.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from typing import Any
from urllib.parse import quote

from .release_check import check_package
from .release_package import (
    CHECKSUMS,
    NOTES,
    STATUS_RELEASE,
    ReleaseError,
    parse_checksums,
    read_bytes,
)

_VIEW_FIELDS = "tagName,isDraft,isPrerelease,assets,url"
#: Annotated tags can point at annotated tags; follow this many at most.
_MAX_TAG_HOPS = 5


def _gh(*args: str, absent: str | None = None) -> str | None:
    """stdout of ``gh <args>``.

    With ``absent``, a failure whose stderr contains that text is the answer
    "there is none" and returns ``None``; every other failure raises
    :class:`ReleaseError` naming the command and quoting its stderr."""
    try:
        result = subprocess.run(
            ["gh", *args], capture_output=True, text=True, check=False
        )
    except OSError as exc:
        raise ReleaseError(f"could not run gh: {exc}") from exc
    if result.returncode == 0:
        return result.stdout
    stderr = result.stderr.strip()
    if absent is not None and absent.lower() in stderr.lower():
        return None
    raise ReleaseError(
        f"`gh {' '.join(args[:3])} ...` failed (exit {result.returncode}): "
        f"{stderr or 'no error output'}"
    )


def gh_version() -> str | None:
    """The version ``gh --version`` prints, or ``None`` when it prints none."""
    try:
        banner = _gh("--version") or ""
    except ReleaseError:
        return None
    match = re.search(r"gh version (\S+)", banner)
    return match.group(1) if match else None


def _json(text: str | None, what: str) -> Any:
    try:
        return json.loads(text or "")
    except ValueError as exc:
        raise ReleaseError(f"gh returned no JSON for {what}: {exc}") from exc


def view_release(repo: str, tag: str) -> dict[str, Any] | None:
    """The release published (or drafted) for ``tag`` in ``repo``, as
    ``gh release view --json`` reports it; ``None`` when there is none."""
    text = _gh(
        "release",
        "view",
        tag,
        "--repo",
        repo,
        "--json",
        _VIEW_FIELDS,
        absent="release not found",
    )
    if text is None:
        return None
    release = _json(text, f"release {tag}")
    if not isinstance(release, dict):
        raise ReleaseError(f"gh returned no release object for {tag}")
    return release


def resolve_tag(repo: str, tag: str) -> str | None:
    """The commit ``tag`` resolves to in ``repo``, following annotated tags;
    ``None`` when the tag does not exist or does not lead to a commit."""
    text = _gh(
        "api", f"repos/{repo}/git/ref/tags/{quote(tag, safe='/')}", absent="HTTP 404"
    )
    for _hop in range(_MAX_TAG_HOPS):
        if text is None:
            return None
        document = _json(text, f"tag {tag}")
        target = document.get("object") if isinstance(document, dict) else None
        if not isinstance(target, dict) or not isinstance(target.get("sha"), str):
            return None
        if target.get("type") == "commit":
            return target["sha"]
        if target.get("type") != "tag":
            return None
        text = _gh("api", f"repos/{repo}/git/tags/{target['sha']}", absent="HTTP 404")
    return None


def _asset_names(release: dict[str, Any]) -> list[str]:
    assets = release.get("assets")
    assets = assets if isinstance(assets, list) else []
    return sorted(
        asset["name"]
        for asset in assets
        if isinstance(asset, dict) and isinstance(asset.get("name"), str)
    )


def _remote_block(
    repo: str, tag: str, release: dict[str, Any], commit: str | None
) -> dict[str, Any]:
    return {
        "repo": repo,
        "tag": tag,
        "url": release.get("url"),
        "draft": release.get("isDraft"),
        "prerelease": release.get("isPrerelease"),
        "tag_commit": commit,
        "assets": _asset_names(release),
        "gh_version": gh_version(),
    }


def _remote_failures(
    report: dict[str, Any], release: dict[str, Any], commit: str | None, tag: str
) -> list[dict[str, Any]]:
    """What only the forge can answer about a published package."""
    failures = []
    if release.get("isDraft") is not False:
        failures.append(("release_draft", f"the release for {tag} is a draft"))
    if commit is None:
        failures.append(("tag_unresolved", f"tag {tag} does not resolve to a commit"))
    elif commit != report["source_commit"]:
        failures.append(
            (
                "tag_commit_mismatch",
                f"tag {tag} resolves to {commit}, but the package was built "
                f"from {report['source_commit']}",
            )
        )
    if (
        report["release_status"] != STATUS_RELEASE
        and release.get("isPrerelease") is not True
    ):
        failures.append(
            (
                "prerelease_flag_missing",
                "the package is not a passing release, but the GitHub "
                "release is not flagged as a pre-release",
            )
        )
    return [
        {"code": code, "message": message, "file": None} for code, message in failures
    ]


def check_release(
    repo: str,
    tag: str,
    *,
    expect_block: str | None = None,
    expect_pdk: str | None = None,
) -> dict[str, Any]:
    """Check the release published for ``tag`` in ``repo`` (``OWNER/NAME``):
    the local package check on its downloaded assets, plus the tag, draft
    and pre-release checks. Raises :class:`ReleaseError` when there is no
    such release or ``gh`` fails."""
    release = view_release(repo, tag)
    if release is None:
        raise ReleaseError(f"no release for tag '{tag}' in {repo}")
    with tempfile.TemporaryDirectory(prefix="klt-release-") as scratch:
        if _asset_names(release):
            _gh("release", "download", tag, "--repo", repo, "--dir", scratch)
        report = check_package(
            scratch, expect_block=expect_block, expect_pdk=expect_pdk
        )
    commit = resolve_tag(repo, tag)
    report["failures"] += _remote_failures(report, release, commit, tag)
    report["failure_count"] = len(report["failures"])
    report["status"] = "fail" if report["failures"] else "pass"
    report["package"] = f"{repo}@{tag}"
    report["remote"] = _remote_block(repo, tag, release, commit)
    return report


def _refusal(
    reason: str, message: str, check: dict[str, Any], existing: dict[str, Any] | None
) -> dict[str, Any]:
    return {
        "status": "refused",
        "reason": reason,
        "message": message,
        "existing_assets": None if existing is None else _asset_names(existing),
        "failures": check["failures"],
    }


def _upload(
    directory: str,
    repo: str,
    tag: str,
    names: list[str],
    check: dict[str, Any],
    existing: dict[str, Any] | None,
) -> None:
    """Create the release with the package's files, or -- for an existing
    one the caller asked to replace -- make its assets exactly the package's."""
    paths = [os.path.join(directory, name) for name in names]
    prerelease = check["release_status"] != STATUS_RELEASE
    # Publishing a draft can create the tag just as creating a release can.
    # Always supply the package commit, overriding any stored draft target.
    fields = [
        "--repo", repo,
        "--target", check["source_commit"],
        "--title", f"{check['block']} {tag}",
        "--notes-file", os.path.join(directory, NOTES),
    ]  # fmt: skip
    if existing is None:
        flags = ["--prerelease"] if prerelease else []
        _gh("release", "create", tag, *fields, *flags, *paths)
        return
    for stale in sorted(set(_asset_names(existing)) - set(names)):
        _gh("release", "delete-asset", tag, stale, "--repo", repo, "--yes")
    _gh("release", "upload", tag, "--repo", repo, "--clobber", *paths)
    _gh(
        "release",
        "edit",
        tag,
        *fields,
        "--draft=false",
        f"--prerelease={'true' if prerelease else 'false'}",
    )


def _refused(
    check: dict[str, Any],
    existing: dict[str, Any] | None,
    tag_commit: str | None,
    tag: str,
    replace_existing: bool,
) -> dict[str, Any] | None:
    """Why this package may not be published to ``tag``, or ``None``."""
    if check["status"] != "pass":
        return _refusal(
            "package_check_failed",
            "the package does not pass `klt release check`",
            check,
            existing,
        )
    if existing is not None and not replace_existing:
        return _refusal(
            "release_exists",
            f"a release for tag {tag} already exists; pass --replace-existing "
            "to replace its assets and notes",
            check,
            existing,
        )
    if tag_commit is not None and tag_commit != check["source_commit"]:
        return _refusal(
            "tag_commit_mismatch",
            f"tag {tag} already resolves to {tag_commit}, not the package's "
            f"source commit {check['source_commit']}",
            check,
            existing,
        )
    return None


def publish_package(
    directory: str, repo: str, tag: str, *, replace_existing: bool = False
) -> dict[str, Any]:
    """Publish the package in ``directory`` as the release for ``tag`` in
    ``repo`` and return the ``klt release publish`` payload.

    ``status`` is ``"refused"`` -- and nothing on the forge is changed --
    when the package fails its own check, when a release for the tag exists
    and ``replace_existing`` is not set, or when the tag already resolves to
    a commit other than the package's. Otherwise the release is created (or
    replaced) targeting the package's source commit, flagged as a pre-release
    unless the package is a passing release, and read back: a published
    release whose tag, assets or flags are not what was asked for raises
    :class:`ReleaseError`."""
    check = check_package(directory)
    names = (
        sorted(
            [
                *parse_checksums(
                    read_bytes(os.path.join(directory, CHECKSUMS), CHECKSUMS)
                ),
                CHECKSUMS,
            ]
        )
        if check["status"] == "pass"
        else []
    )
    existing = view_release(repo, tag)
    tag_commit = resolve_tag(repo, tag)
    base = {
        "schema_version": 1,
        "repo": repo,
        "tag": tag,
        "block": check["block"],
        "release_status": check["release_status"],
        "source_commit": check["source_commit"],
        "gh_version": gh_version(),
    }
    refusal = _refused(check, existing, tag_commit, tag, replace_existing)
    if refusal is not None:
        return {**base, **refusal}
    _upload(directory, repo, tag, names, check, existing)
    published = view_release(repo, tag) or {}
    published_commit = resolve_tag(repo, tag)
    if published_commit != check["source_commit"]:
        raise ReleaseError(
            f"published tag {tag} does not resolve to the package's source "
            f"commit {check['source_commit']} (got {published_commit!r})"
        )
    prerelease = check["release_status"] != STATUS_RELEASE
    achieved = (published.get("isPrerelease"), published.get("isDraft"))
    if _asset_names(published) != names or achieved != (prerelease, False):
        raise ReleaseError(
            f"the release published for {tag} is not what was asked for: "
            f"assets {_asset_names(published)!r} (wanted {names!r}), "
            f"prerelease/draft {achieved!r} (wanted {(prerelease, False)!r})"
        )
    return {
        **base,
        "status": "published",
        "reason": None,
        "prerelease": prerelease,
        "replaced": existing is not None,
        "url": published.get("url"),
        "assets": names,
    }
