"""Artifact and plot references in portable corner reports and saved-report merges."""

from __future__ import annotations

import os
import posixpath
from collections.abc import Callable, Iterable, Iterator, Mapping
from typing import Any

from . import env_provenance, env_provenance_repo
from .sim_list_report import scoped_outdir


def report_entries(values: Any) -> Iterator[dict[str, Any]]:
    """Yield the object entries of a JSON array."""
    if isinstance(values, list):
        yield from (value for value in values if isinstance(value, dict))


def reported_paths(
    corner: dict[str, Any],
) -> Iterator[tuple[str, dict[str, Any], str]]:
    """``(field name, object, key)`` of each path a corner reports in
    ``artifacts.*`` and ``passes[].raw``. Metadata such as ``raw_bytes`` and
    null or empty paths are left out."""
    artifacts = corner.get("artifacts") or {}
    slots = [(f"artifacts.{key}", artifacts, key) for key in artifacts]
    for index, entry in enumerate(report_entries(corner.get("passes"))):
        slots.append((f"passes[{index}].raw", entry, "raw"))
    for name, entry, key in slots:
        if isinstance(value := entry.get(key), str) and value:
            yield name, entry, key


def _rewrite_keys(
    entry: dict[str, Any], keys: Iterable[str], rewrite: Callable[[str], str | None]
) -> None:
    for key in list(keys):
        if isinstance(entry.get(key), str):
            entry[key] = rewrite(entry[key])


def _rewrite_paths(
    report: dict[str, Any], rewrite: Callable[[str], str | None]
) -> None:
    """Apply the same base change to every occurrence of an artifact path."""
    plots = list(report_entries(report.get("plots")))
    for corner in report_entries(report["corners"]):
        for passed in report_entries(corner.get("passes")):
            _rewrite_keys(passed, ("raw",), rewrite)
        artifacts = corner.get("artifacts")
        if not isinstance(artifacts, dict):
            continue
        _rewrite_keys(artifacts, artifacts, rewrite)
        plots.extend(report_entries(artifacts.get("plots")))
    for plot in plots:
        _rewrite_keys(plot, ("path",), rewrite)
    for entry in report_entries(report.get("measurements")):
        _rewrite_keys(entry, ("plot",), rewrite)


def artifacts_base(request_dir: str, outdir: str | None) -> str:
    """The resolved directory the run's artifact paths are relative to."""
    # run_sim first makes -o absolute, collapsing any ".." in its spelling.
    directory = os.path.abspath(
        outdir if outdir is not None else os.path.join(request_dir, ".klt", "sim")
    )
    return os.path.realpath(directory)


def portable_artifact_paths(
    report: dict[str, Any],
    *,
    request_dir: str,
    outdir: str | None,
    checkout: env_provenance_repo.CheckoutRoot | None,
) -> None:
    """Write artifact paths relative to the resolved output directory.

    With a checkout-relative base, an artifact outside the checkout has no
    portable path. A relative plot directory was opened from the run's cwd.
    """
    base = artifacts_base(request_dir, outdir)
    scope = report["outdir"] = scoped_outdir(base, checkout)

    def relative(path: str) -> str | None:
        if scope["scope"] == "repo":
            target = env_provenance.repo_relative_path(path, repo_root=str(checkout))
            if target["path"] is None:
                return None
            return posixpath.relpath(target["path"], scope["path"])
        try:
            return os.path.relpath(os.path.realpath(path), base).replace(os.sep, "/")
        except ValueError:  # another drive on Windows
            return os.path.basename(path)

    _rewrite_paths(report, relative)


def artifact_base(
    outdir: Mapping[str, Any], request_path: str, root: str
) -> str | None:
    """Where a portable report's relative artifact paths resolve: ``outdir``
    below the checkout containing the request, as the producer measured it
    (:func:`scoped_outdir`). ``root`` stands in only when the request is in no
    checkout. ``None`` when the report does not name the directory."""
    if outdir.get("scope") != "repo" or not outdir.get("path"):
        return None
    request_dir = os.path.dirname(os.path.abspath(request_path))
    checkout = env_provenance.find_checkout_root(request_dir)
    return os.path.join(
        root if checkout is None else str(checkout), str(outdir["path"])
    )


def align_shard_outdirs(reports: list[dict[str, Any]]) -> None:
    """Give saved shards a common artifact base before joining their corners.

    All named paths are POSIX and checkout-relative, even when the merger
    runs elsewhere. A withheld directory has no relative offset to another
    shard. Keep those bases on the entries they describe in a mixed merge.
    """
    outdirs = [r.get("outdir") for r in reports]
    if len(reports) == 1 or not any(isinstance(d, dict) for d in outdirs):
        return
    if all(
        isinstance(d, dict)
        and d.get("scope") == "repo"
        and isinstance(d.get("path"), str)
        for d in outdirs
    ):
        if any(d != outdirs[0] for d in outdirs):
            for report in reports:
                _rebase_to_checkout(report)
        return
    for report in reports:
        outdir = report.pop("outdir", None)
        if isinstance(outdir, dict):
            for entry in [*report["corners"], *report_entries(report.get("plots"))]:
                entry.setdefault("outdir", outdir)


def _rebase_to_checkout(report: dict[str, Any]) -> None:
    base = report["outdir"]["path"]
    _rewrite_paths(report, lambda path: posixpath.normpath(posixpath.join(base, path)))
    report["outdir"] = {"scope": "repo", "path": "."}
