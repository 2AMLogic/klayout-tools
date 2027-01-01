"""What ``klt release pack`` reads from the block repo besides the layout
(issue #12407): the signoff grade, the evidence files it cites, the LVS
reference netlist, the PDK identity and the source commit.

Pure library: every function returns plain data or raises
:class:`~.release_package.ReleaseError`.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import Mapping
from typing import Any, NamedTuple

from .design_evidence_tiers import DOC_PATH_ENV_VAR, DesignEvidenceTiersError
from .release_citations import row_citations
from .release_package import (
    DRC_ITEM,
    LAYOUT_ITEM,
    LVS_ITEM,
    ROLE_DRC_REPORT,
    ROLE_EXTRACT_REPORT,
    ROLE_LAYOUT_ATTESTATION,
    ROLE_LVS_REPORT,
    ReleaseError,
    content_hash,
    is_commit,
    is_gzip,
    load_json_bytes,
    read_bytes,
    t1_rows,
)
from .signoff import SignoffError, build_tier_report
from .signoff_runset import reproducible_rendering

#: ``(T1 item, envelope kind to keep or None for any, role, package stem)``.
_CITED = (
    (LAYOUT_ITEM, None, ROLE_LAYOUT_ATTESTATION, "layout-attestation"),
    (DRC_ITEM, "drc", ROLE_DRC_REPORT, "drc"),
    (LVS_ITEM, "lvs", ROLE_LVS_REPORT, "lvs"),
)

_EXTENSION = re.compile(r"\.[A-Za-z0-9]{1,8}")


class Evidence(NamedTuple):
    """A packaged input. Keep the local path for git alongside the bytes
    and separate from the entry written to provenance."""

    path: str
    entry: dict[str, Any]
    data: bytes


def grade(
    manifest_path: str, tiers_doc: str | None, repo_root: str | None
) -> tuple[bytes, dict[str, Any], dict[str, Any]]:
    """``(manifest bytes, manifest, tier report)`` for the block manifest at
    ``manifest_path``, graded as ``klt signoff --manifest --reproducible``
    grades it -- evidence paths resolve against the working directory, and
    the report records no comparison against this host's decks."""
    data = read_bytes(manifest_path, "signoff manifest")
    manifest = load_json_bytes(data, f"signoff manifest '{manifest_path}'")
    if not isinstance(manifest, dict):
        raise ReleaseError(f"signoff manifest '{manifest_path}' must be a JSON object")
    try:
        with reproducible_rendering(True):
            report = build_tier_report(
                manifest, tiers_doc=tiers_doc, repo_root=repo_root
            )
    except (SignoffError, DesignEvidenceTiersError) as exc:
        raise ReleaseError(f"could not grade '{manifest_path}': {exc}") from exc
    return data, manifest, report


def _package_name(stem: str, index: int, data: bytes) -> str:
    """``<stem>.json`` for the first file of a role and ``<stem>-<n>.json``
    after it, with ``.gz`` kept for a gzip-compressed report."""
    number = "" if index == 0 else f"-{index + 1}"
    return f"{stem}{number}.json" + (".gz" if is_gzip(data) else "")


def checklist_override(tiers_doc: str | None) -> str | None:
    """Resolve the explicit or environment override in signoff's order."""
    if tiers_doc is None:
        tiers_doc = os.environ.get(DOC_PATH_ENV_VAR) or None
    return os.path.expanduser(tiers_doc) if tiers_doc is not None else None


def grading_inputs(report: Mapping[str, Any], manifest: Mapping[str, Any]) -> list[str]:
    """Every file cited for a T1 grade, including reports we do not ship."""
    return [
        citation["file"]
        for row in t1_rows(report)
        for citation in row_citations(row, manifest, None)
        if citation["file"] is not None
    ]


def cited_evidence(
    report: Mapping[str, Any], manifest: Mapping[str, Any]
) -> list[Evidence]:
    """The files the tier report's item 2, 3 and 4 rows rest on, read from
    the working directory they were graded from: every member of a list, and
    the report behind a failed check. A command-backed citation names no file
    and contributes nothing."""
    found: list[Evidence] = []
    for item, kind, role, stem in _CITED:
        # A dict keeps the order and drops a file two partitions share.
        paths = {
            citation["file"]: None
            for row in t1_rows(report)
            if row.get("id") == item
            for citation in row_citations(row, manifest, kind)
            if citation["file"] is not None
        }
        for index, path in enumerate(paths):
            data = read_bytes(path, f"T1 item {item} evidence")
            entry = {
                "role": role,
                "file": _package_name(stem, index, data),
                "item": item,
                "cited_as": path,
            }
            found.append(Evidence(path, entry, data))
    return found


def extract_evidence(paths: tuple[str, ...]) -> list[Evidence]:
    """The ``klt extract`` reports given with ``--extract-report``: the link
    from an LVS report that compared a pre-extracted netlist back to the
    stream that netlist was extracted from."""
    found = []
    for index, path in enumerate(paths):
        data = read_bytes(path, "extract report")
        entry = {
            "role": ROLE_EXTRACT_REPORT,
            "file": _package_name("extract", index, data),
        }
        found.append(Evidence(path, entry, data))
    return found


def documents(evidence: list[Evidence], role: str) -> dict[str, Any]:
    """Parsed documents by the path the signoff report cites."""
    return {
        item.path: load_json_bytes(item.data, f"evidence '{item.entry['file']}'")
        for item in evidence
        if item.entry["role"] == role
    }


def _reference_path(report: Any, repo_root: str) -> str | None:
    """Where an LVS report says its reference netlist is: a repo-scoped
    ``reference.path`` joined to ``repo_root``, or a plain path string."""
    reference = report.get("reference") if isinstance(report, Mapping) else None
    if isinstance(reference, str) and reference:
        return reference
    if not isinstance(reference, Mapping):
        return None
    path = reference.get("path")
    if not isinstance(path, str) or not path:
        return None
    if reference.get("scope") == "repo":
        return os.path.join(repo_root, path)
    return path if os.path.isabs(path) else None


def netlist(
    explicit: str | None, evidence: list[Evidence], repo_root: str
) -> Evidence | None:
    """The LVS reference netlist to package and its provenance entry:
    ``--netlist`` when given, else the reference the first packaged LVS
    report names. ``None`` when the block cites no LVS report and none was
    given; an LVS report whose reference cannot be found is an error, since
    the package could not then show what the layout was compared against."""
    path = explicit
    lvs_reports = documents(evidence, ROLE_LVS_REPORT)
    if path is None and lvs_reports:
        path = _reference_path(next(iter(lvs_reports.values())), repo_root)
        if path is None:
            raise ReleaseError(
                "the cited LVS report does not name a reference netlist this "
                "checkout can resolve; pass --netlist"
            )
    if path is None:
        return None
    data = read_bytes(path, "LVS reference netlist")
    extension = os.path.splitext(os.path.basename(path))[1]
    name = "netlist" + (extension if _EXTENSION.fullmatch(extension) else "")
    return Evidence(path, {"file": name, "content_hash": content_hash(data)}, data)


def _git(root: str, *args: str) -> str | None:
    """The stdout of ``git -C root <args>``, or ``None`` when git is absent
    or the command fails."""
    try:
        result = subprocess.run(
            ["git", "-C", root, *args], capture_output=True, text=True, check=False
        )
    except OSError:
        return None
    return result.stdout if result.returncode == 0 else None


def repository_root(explicit: str | None, manifest_path: str) -> str:
    """The checkout the package is built from: ``--repo-root``, else the git
    work tree holding the manifest, else the working directory."""
    if explicit is not None:
        if not os.path.isdir(explicit):
            raise ReleaseError(f"--repo-root '{explicit}' is not a directory")
        return os.path.abspath(explicit)
    start = os.path.dirname(os.path.abspath(manifest_path))
    top = _git(start, "rev-parse", "--show-toplevel")
    return top.strip() if top and top.strip() else os.getcwd()


def _relative_input(root: str, path: str) -> str | None:
    relative = os.path.relpath(os.path.realpath(path), os.path.realpath(root))
    if relative == os.pardir or relative.startswith(os.pardir + os.sep):
        return None
    return relative.replace(os.sep, "/")


def checklist_label(root: str, path: str) -> str:
    """Keep the override distinct from signoff's canonical document label."""
    relative = _relative_input(root, path)
    return f"./{relative}" if relative else os.path.basename(path)


def _untracked(root: str, inputs: list[str]) -> list[str]:
    """Report repo-relative names, or just the basename for external inputs.
    External files are untracked even if their basename exists in the repo."""
    relative = set()
    untracked = []
    for path in set(inputs):
        inside = _relative_input(root, path)
        if inside is None:
            untracked.append(os.path.basename(path))
        else:
            relative.add(inside)
    if relative:
        listed = _git(root, "--literal-pathspecs", "ls-files", "-z", "--", *relative)
        tracked = set((listed or "").split("\0"))
        untracked.extend(path for path in relative if path not in tracked)
    return sorted(untracked)


def source_identity(
    root: str, declared: str | None, inputs: list[str]
) -> dict[str, Any]:
    """The provenance ``source`` block: the commit the package was built from
    and whether the package and grading inputs are that commit's files.

    Read from git at ``root``: ``HEAD``, whether a tracked file is modified
    (``dirty``) and which ``inputs`` are not tracked files
    (``untracked_inputs``). Without a git checkout ``declared``
    (``--source-commit``) is recorded as given, with both unknown
    (``null``) -- which :func:`~.release_package.release_status` reads as a
    pre-release, since nothing ties the files to the commit."""
    if declared is not None and not is_commit(declared):
        raise ReleaseError(
            f"--source-commit must be a full commit id, got {declared!r}"
        )
    head = (_git(root, "rev-parse", "--verify", "HEAD^{commit}") or "").strip()
    if not is_commit(head):
        if declared is None:
            raise ReleaseError(
                f"'{root}' is not a git checkout with a commit; pass "
                "--source-commit to name the commit the files come from"
            )
        return {
            "commit": declared,
            "origin": "declared",
            "dirty": None,
            "untracked_inputs": None,
        }
    if declared is not None and declared != head:
        raise ReleaseError(
            f"--source-commit {declared} is not the checkout's HEAD ({head})"
        )
    status = _git(root, "status", "--porcelain", "--untracked-files=no")
    return {
        "commit": head,
        "origin": "git",
        "dirty": None if status is None else bool(status.strip()),
        "untracked_inputs": _untracked(root, inputs),
    }


def report_bytes(report: Mapping[str, Any]) -> bytes:
    """The tier report as ``klt signoff --format json`` prints it."""
    return (json.dumps(report, indent=2) + "\n").encode("utf-8")
