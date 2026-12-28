"""Artifact and plot references in portable corner reports and saved-report merges."""

from __future__ import annotations

import os
import posixpath
from collections.abc import Callable, Iterable, Iterator, Mapping
from typing import Any

from . import env_provenance
from .sim_list_report import scoped_outdir


def _entries(values: Any) -> Iterator[dict[str, Any]]:
    if isinstance(values, list):
        yield from (value for value in values if isinstance(value, dict))


def _rewrite_keys(
    entry: dict[str, Any], keys: Iterable[str], rewrite: Callable[[str], str]
) -> None:
    for key in list(keys):
        if isinstance(entry.get(key), str):
            entry[key] = rewrite(entry[key])


def _rewrite_paths(report: dict[str, Any], rewrite: Callable[[str], str]) -> None:
    """Apply the same base change to every occurrence of an artifact path."""
    plots = list(_entries(report.get("plots")))
    for corner in _entries(report["corners"]):
        for passed in _entries(corner.get("passes")):
            _rewrite_keys(passed, ("raw",), rewrite)
        artifacts = corner.get("artifacts")
        if not isinstance(artifacts, dict):
            continue
        _rewrite_keys(artifacts, artifacts, rewrite)
        plots.extend(_entries(artifacts.get("plots")))
    for plot in plots:
        _rewrite_keys(plot, ("path",), rewrite)
    for entry in _entries(report.get("measurements")):
        _rewrite_keys(entry, ("plot",), rewrite)


def artifacts_base(request_dir: str, outdir: str | None) -> str:
    """The resolved directory the run's artifact paths are relative to."""
    # run_sim first makes -o absolute, collapsing any ".." in its spelling.
    directory = os.path.abspath(
        outdir if outdir is not None else os.path.join(request_dir, ".klt", "sim")
    )
    return os.path.realpath(directory)


def portable_artifact_paths(
    report: dict[str, Any], *, request_dir: str, outdir: str | None
) -> None:
    """Name the run's output directory and write paths relative to its resolved
    location. A relative plot directory was opened relative to the run's cwd."""
    base = artifacts_base(request_dir, outdir)
    report["outdir"] = scoped_outdir(base, request_dir)

    def relative(path: str) -> str:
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
            for entry in [*report["corners"], *_entries(report.get("plots"))]:
                entry.setdefault("outdir", outdir)


def _rebase_to_checkout(report: dict[str, Any]) -> None:
    base = report["outdir"]["path"]
    _rewrite_paths(report, lambda path: posixpath.normpath(posixpath.join(base, path)))
    report["outdir"] = {"scope": "repo", "path": "."}
