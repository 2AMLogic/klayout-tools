"""Artifact and plot references in portable corner reports and saved-report merges."""

from __future__ import annotations

import os
import posixpath
from collections.abc import Callable
from typing import Any

from .sim_list_report import scoped_outdir


def _rewrite_paths(report: dict[str, Any], rewrite: Callable[[str], str]) -> None:
    """Apply the same base change to every occurrence of an artifact path."""
    plots = list(report.get("plots") or ())
    for corner in report["corners"]:
        if not isinstance(corner, dict) or not isinstance(
            corner.get("artifacts"), dict
        ):
            continue
        artifacts = corner["artifacts"]
        for key, value in artifacts.items():
            if isinstance(value, str):
                artifacts[key] = rewrite(value)
        plots.extend(artifacts.get("plots") or ())
    for plot in plots:
        if isinstance(plot, dict) and isinstance(plot.get("path"), str):
            plot["path"] = rewrite(plot["path"])
    for entry in report.get("measurements") or ():
        if isinstance(entry, dict) and isinstance(entry.get("plot"), str):
            entry["plot"] = rewrite(entry["plot"])


def portable_artifact_paths(
    report: dict[str, Any], *, request_dir: str, outdir: str | None
) -> None:
    """Name the run's output directory and write paths relative to its resolved
    location. A relative plot directory was opened relative to the run's cwd."""
    # run_sim first makes -o absolute, collapsing any ".." in its spelling.
    directory = os.path.abspath(
        outdir if outdir is not None else os.path.join(request_dir, ".klt", "sim")
    )
    base = os.path.realpath(directory)
    report["outdir"] = scoped_outdir(base, request_dir)

    def relative(path: str) -> str:
        try:
            return os.path.relpath(os.path.realpath(path), base).replace(os.sep, "/")
        except ValueError:  # another drive on Windows
            return os.path.basename(path)

    _rewrite_paths(report, relative)


def align_shard_outdirs(reports: list[dict[str, Any]]) -> None:
    """Give saved shards a common artifact base before joining their corners.

    All named paths are POSIX and checkout-relative, even when the merger
    runs elsewhere. A withheld directory has no relative offset to another
    shard. Keep those bases on the entries they describe in a mixed merge.
    """
    outdirs = [r.get("outdir") for r in reports]
    if len(reports) == 1 or not any(outdirs):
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
        if outdir is not None:
            for entry in [*report["corners"], *(report.get("plots") or ())]:
                entry.setdefault("outdir", outdir)


def _rebase_to_checkout(report: dict[str, Any]) -> None:
    base = report["outdir"]["path"]
    _rewrite_paths(report, lambda path: posixpath.normpath(posixpath.join(base, path)))
    report["outdir"] = {"scope": "repo", "path": "."}
