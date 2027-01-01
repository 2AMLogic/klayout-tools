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
from .release_citations import (
    REQUIRED_ROLES,
    cited_document,
    role_citations,
    row_citations,
    shipped_citations,
    withholds_names,
)
from .release_package import (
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

#: Package file stem by role.
_STEMS = {
    ROLE_LAYOUT_ATTESTATION: "layout-attestation",
    ROLE_DRC_REPORT: "drc",
    ROLE_LVS_REPORT: "lvs",
}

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
    the report records no comparison against this host's decks.

    A block that redacts its coverage names is refused here, before any file
    is written: the DRC report a package must hold lists them."""
    data = read_bytes(manifest_path, "signoff manifest")
    manifest = load_json_bytes(data, f"signoff manifest '{manifest_path}'")
    if not isinstance(manifest, dict):
        raise ReleaseError(f"signoff manifest '{manifest_path}' must be a JSON object")
    if withholds_names(manifest):
        raise ReleaseError(
            f"signoff manifest '{manifest_path}' keeps coverage names private "
            "(redact_coverage_names), and a package would publish the DRC "
            "report that lists them"
        )
    try:
        with reproducible_rendering(True):
            report = build_tier_report(
                manifest,
                tiers_doc=tiers_doc,
                repo_root=repo_root,
                include_power_parts=True,
            )
    except (SignoffError, DesignEvidenceTiersError) as exc:
        raise ReleaseError(f"could not grade '{manifest_path}': {exc}") from exc
    _portable_diagnostics(report)
    return data, manifest, report


def _portable_diagnostics(report: dict[str, Any]) -> None:
    """Express signoff's absolute unreadable-file diagnostics from the
    grading directory. Preserve the manifest and evidence bytes verbatim."""
    for row in t1_rows(report):
        detail = row.get("detail")
        if row.get("reason") == "unreadable_evidence" and isinstance(detail, dict):
            if "path" in detail and "cwd" in detail:
                detail["path"] = os.path.relpath(detail["path"], detail["cwd"])
                detail["cwd"] = "."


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
    """The files the tier report's item 2, 3, 4 and 11 rows rest on, read from
    the working directory they were graded from: every member of a list, and
    the report behind a failed check. A file two rows share is packaged once,
    under the first. A command-backed citation names no file and contributes
    nothing."""
    found: dict[tuple[str, str], Evidence] = {}
    cited = (
        (item, role, citation["file"])
        for item in REQUIRED_ROLES
        for row in t1_rows(report)
        if row.get("id") == item
        for role, citation in shipped_citations(row, manifest)
    )
    for item, role, path in cited:
        if path is None or (role, path) in found:
            continue
        data = read_bytes(path, f"T1 item {item} evidence")
        index = sum(known == role for known, _path in found)
        entry = {
            "role": role,
            "file": _package_name(_STEMS[role], index, data),
            "item": item,
            "cited_as": path,
        }
        found[role, path] = Evidence(path, entry, data)
    return list(found.values())


def extract_evidence(paths: tuple[str, ...]) -> list[Evidence]:
    """The ``klt extract`` reports given with ``--extract-report``: the link
    from an LVS report that compared a pre-extracted netlist back to the
    stream that netlist was extracted from."""
    found = []
    for index, path in enumerate(paths):
        data = read_bytes(path, "extract report")
        load_json_bytes(data, f"extract report '{path}'")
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
    explicit: str | None,
    report: Mapping[str, Any],
    manifest: Mapping[str, Any],
    evidence: list[Evidence],
    repo_root: str,
) -> Evidence | None:
    """The LVS reference netlist to package and its provenance entry:
    ``--netlist`` when given, else the reference the first cited LVS report
    names, read at the citation's pointer as the check reads it. ``None`` when
    the block cites no LVS report and none was given; an LVS report whose
    reference cannot be found is an error, since the package could not then
    show what the layout was compared against."""
    path = explicit
    files = documents(evidence, ROLE_LVS_REPORT)
    if path is None and files:
        cited = role_citations(report, manifest, ROLE_LVS_REPORT)
        first = next(entry for _row, entry in cited if entry["file"] in files)
        path = _reference_path(cited_document(files[first["file"]], first), repo_root)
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
            ["git", "--no-replace-objects", "-C", root, *args],
            capture_output=True,
            check=False,
        )
    except OSError:
        return None
    return os.fsdecode(result.stdout) if result.returncode == 0 else None


def checkout_head(root: str) -> str | None:
    """The commit checked out at ``root``, or ``None`` without one."""
    head = (_git(root, "rev-parse", "--verify", "HEAD^{commit}") or "").strip()
    return head if is_commit(head) else None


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
    relative = os.path.relpath(path, root)
    if relative == os.pardir or relative.startswith(os.pardir + os.sep):
        return None
    return relative.replace(os.sep, "/")


def checklist_label(root: str, path: str) -> str:
    """Keep the override distinct from signoff's canonical document label."""
    relative = _relative_input(root, path)
    return f"./{relative}" if relative else os.path.basename(path)


def _input_state(root: str, head: str, inputs: list[str]) -> tuple[list[str], bool]:
    """Names absent from the commit and whether any tracked bytes differ.

    Look up the opened path itself, before following any links. Only regular
    blobs reached without links can be verified this way. Compare raw bytes
    with those blobs independently of Git's index flags and clean filters.
    A failed tree or hash read cannot establish a clean source.
    """
    relative: set[str] = set()
    untracked: set[str] = set()
    for path in inputs:
        inside = _relative_input(root, path)
        if inside is None:
            untracked.add(os.path.basename(path))
        elif os.path.realpath(path) != os.path.join(os.path.realpath(root), inside):
            untracked.add(inside)
        else:
            relative.add(inside)
    tree = _git(root, "ls-tree", "-rz", head)
    blobs = {}
    for record in (tree or "").split("\0"):
        metadata, _, path = record.partition("\t")
        if path in relative and metadata.startswith(("100644 ", "100755 ")):
            blobs[path] = metadata.split()[2]
    untracked.update(relative - blobs.keys())
    expected = list(blobs.values())
    hashed = _git(root, "hash-object", "--no-filters", "--", *blobs) if blobs else ""
    return sorted(untracked), hashed is None or hashed.splitlines() != expected


def source_identity(
    root: str, declared: str | None, inputs: list[str], started_at: str | None
) -> dict[str, Any]:
    """The provenance ``source`` block: the commit the package was built from
    and whether the package and grading inputs are that commit's files.

    Read from git at ``root``: ``HEAD``, whether a tracked file is modified
    (``dirty``) and which ``inputs`` cannot be verified as committed files
    (``untracked_inputs``). Without a git checkout ``declared``
    (``--source-commit``) is recorded as given, with both unknown
    (``null``) -- which :func:`~.release_package.release_status` reads as a
    pre-release, since nothing ties the files to the commit.

    ``started_at`` is the ``HEAD`` seen before the first file was read. A
    checkout that has moved since is an error: the files would be one commit's
    and the name another's."""
    if declared is not None and not is_commit(declared):
        raise ReleaseError(
            f"--source-commit must be a full commit id, got {declared!r}"
        )
    head = checkout_head(root)
    if head != started_at:
        raise ReleaseError(
            f"the checkout moved from {started_at} to {head} while the package "
            "was being built"
        )
    if head is None:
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
    untracked, changed = _input_state(root, head, inputs)
    status = _git(root, "status", "--porcelain", "--untracked-files=no")
    return {
        "commit": head,
        "origin": "git",
        "dirty": None if status is None else changed or bool(status.strip()),
        "untracked_inputs": untracked,
    }


def report_bytes(report: Mapping[str, Any]) -> bytes:
    """The tier report as ``klt signoff --format json`` prints it."""
    return (json.dumps(report, indent=2) + "\n").encode("utf-8")
