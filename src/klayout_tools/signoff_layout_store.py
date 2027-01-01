"""Bind a single item-2 stream to a store verification (#12439).

The grader has already checked the envelope's verdict, item and block pin.
A store report can stand in only for the missing companion. Keep the ordinary
repo path in the attestation so mint and --check always read the real stream.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from ._git_tracked import is_untracked_working_tree_file, tracked_files
from ._jsonnum import is_finite_number, is_int
from ._provenance import sha256_file
from .artifact_verify import (
    ArtifactError,
    load_manifest,
    target_for_entry,
    verification_identity,
)
from .signoff_artifact import (
    ArtifactUnavailable,
    citation_uri,
    live_manifests,
    materialize_citation,
)
from .signoff_base import STREAM_ATTESTABLE_ITEM, SignoffError, _read_json_source
from .signoff_records import _valid_local_path
from .signoff_store_pin import _graded_checkout_root

_VERDICTS = ("ok", "missing", "hash_mismatch", "size_mismatch", "key_mismatch")
_LAYOUT_CHECKS = ("stream_readable", "top_cell_non_empty", "dbu_on_grid")


def _passed_checks(attestation: Any, digest: str) -> bool:
    """Require the built-in stream checks, including the digest they read."""
    # The attester imports the grader for its envelope self-check.
    from .signoff_attest import HASH_ALGORITHM, PRODUCER

    if not isinstance(attestation, dict):
        return False
    checks = attestation.get("checks")
    if not isinstance(checks, list) or len(checks) < len(_LAYOUT_CHECKS):
        return False
    if not all(isinstance(c, dict) and c.get("passed") is True for c in checks):
        return False
    if not all(
        c.get("role") == "layout" and c.get("check") == kind
        for c, kind in zip(checks, _LAYOUT_CHECKS, strict=False)
    ):
        return False
    tops = checks[1].get("top_cells")
    dbu = checks[2].get("dbu")
    return (
        attestation.get("producer") == PRODUCER
        and attestation.get("hash_algorithm") == HASH_ALGORITHM
        and all(
            is_int(attestation.get(k)) and attestation[k] == len(checks)
            for k in ("check_count", "passed_count")
        )
        and checks[0].get("content_hash") == digest
        and isinstance(tops, list)
        and bool(tops)
        and all(isinstance(top, str) for top in tops)
        and is_finite_number(dbu)
        and dbu > 0
    )


def _recorded_ok(report: Any, manifest: str, entry: dict[str, Any]) -> bool:
    """A completed store run with one unambiguous ok for this exact member.

    Other objects can have failed. Validate the summary against the rows,
    then consult only the layout's result.
    """
    if not isinstance(report, dict) or report.get("mode") != "store":
        return False
    rows = report.get("entries")
    if (
        not is_int(report.get("schema_version"))
        or report["schema_version"] != 1
        or report.get("manifest") != manifest
        or "error" in report
        or "root" in report
        or not isinstance(rows, list)
        or not is_int(report.get("entry_count"))
        or report["entry_count"] != len(rows)
    ):
        return False
    if not all(
        isinstance(row, dict)
        and row.get("status") in _VERDICTS
        and is_int(row.get("size"))
        and "path" not in row
        for row in rows
    ):
        return False
    failed = sum(row["status"] != "ok" for row in rows)
    matches = [row for row in rows if row.get("name") == entry["name"]]
    return (
        is_int(report.get("failed_count"))
        and report["failed_count"] == failed
        and report.get("status") == ("failed" if failed else "ok")
        and matches == [{**verification_identity(entry), "status": "ok"}]
    )


def _tracked(path: str, root: str, index: frozenset[str]) -> bool:
    """Require positive index membership in this checkout, including links."""
    return (
        path != "-"
        and os.path.isfile(path)
        and os.path.relpath(os.path.realpath(path), root).replace(os.sep, "/") in index
        and not is_untracked_working_tree_file(path, checkout_root=root)
    )


def _prior_verification(
    resolution: dict[str, Any], entry: dict[str, Any], root: str | None
) -> dict[str, Any]:
    spec = resolution["spec"]
    manifest = spec["artifact_manifest"]
    report = spec.get("artifact_verification")
    uri = entry["uri"]
    if not report or not root or citation_uri(spec["file"]):
        raise ArtifactUnavailable(uri, "a committed store verification is required")
    index = tracked_files(root)
    if index is None or not all(
        _tracked(path, root, index) for path in (spec["file"], manifest, report)
    ):
        raise ArtifactUnavailable(
            uri, "envelope, manifest and verification must be tracked"
        )
    if entry["name"] in index:
        # The normal re-hash already tried this path. A deleted or unreadable
        # tracked stream is a checkout problem, never a store-only companion.
        raise ArtifactUnavailable(uri, "could not verify the tracked layout")
    envelope = resolution["envelope"]
    if envelope.get("source") != entry["name"] or not _passed_checks(
        envelope.get("attestation"), resolution["content_hash"]
    ):
        raise ArtifactUnavailable(uri, "expected a passing item 2 stream attestation")
    result = _read_json_source(report, "artifact verification")
    if not _recorded_ok(result, manifest, entry):
        raise ArtifactUnavailable(uri, f"no matching store verification in {report}")
    return {
        "report": report,
        "manifest": manifest,
        "mode": "store",
        **verification_identity(entry),
        "status": "ok",
        "layout_read": False,
    }


def _check_conflicts(uri: str, entries: list[dict[str, Any]], root: str | None) -> None:
    """A key lookup alone would hide another digest for the same layout."""
    cited = [entry for entry in entries if entry["uri"] == uri]
    if not cited:
        raise ArtifactUnavailable(uri, "no exact URI in the live manifest")
    names = {entry["name"] for entry in cited if entry.get("name")}
    digest = cited[0]["sha256"]
    if any(
        entry.get("name") in names and entry["sha256"] != digest for entry in entries
    ) or any(entry["size"] != cited[0]["size"] for entry in cited):
        raise ArtifactUnavailable(
            uri, "conflicting layout entries in artifact manifest"
        )
    if not root or not names:
        return
    index = tracked_files(root)
    if index is None:
        return
    for name in sorted(names & index):
        path = os.path.join(root, name)
        if not _tracked(path, root, index) or sha256_file(path) != digest:
            raise ArtifactUnavailable(uri, f"conflicting tracked layout at {name}")


def _bind_named_layout(
    resolution: dict[str, Any], root: str | None, live: dict[str, list[dict[str, Any]]]
) -> None:
    spec = resolution["spec"]
    manifest = spec["artifact_manifest"]
    block = resolution["envelope"]["provenance"]["input"]
    value = block.get("path")
    name = value.get("path") if isinstance(value, dict) else None
    if (
        not _valid_local_path(name)
        or value.get("scope") != "repo"
        or block.get("role", "layout") != "layout"
        or "paths" in block
        or resolution.get("input_members") is not None
        or spec.get("artifact_member") not in (None, name)
    ):
        raise ArtifactUnavailable(manifest, "expected a single repo-scoped layout")
    path = os.path.realpath(manifest)
    entries = live.get(path)
    if entries is None:
        entries = load_manifest(manifest)["entries"]
    matches = [entry for entry in entries if entry.get("name") == name]
    if len(matches) != 1:
        raise ArtifactUnavailable(manifest, f"expected one layout entry named {name}")
    entry = matches[0]
    target = target_for_entry(entry)
    uri = entry["uri"]
    if block.get("content_hash") != f"sha256:{target.sha256}":
        raise ArtifactUnavailable(
            uri, "manifest digest differs from the attested layout"
        )
    if path in live:
        # A requested live fetch always wins, including an integrity failure.
        _check_conflicts(uri, [e for rows in live.values() for e in rows], root)
        materialize_citation(uri)
        resolution["input_verified"] = True
    elif resolution["input_verified"] is None:
        resolution["artifact_verification"] = _prior_verification(
            resolution, entry, root
        )


def bind_layout_store(
    item_id: int | None,
    resolution: dict[str, Any],
    repo_root: str | Path | None,
) -> None:
    """Check live URI conflicts or bind the attested path by exact member name."""
    if item_id != STREAM_ATTESTABLE_ITEM:
        return
    spec = resolution["spec"]
    if resolution["kind"] != "generic":
        if spec.get("artifact_verification"):
            raise ArtifactUnavailable(
                spec["artifact_manifest"], "expected an item 2 stream attestation"
            )
        return
    block = resolution["envelope"]["provenance"]["input"]
    uri = citation_uri(block.get("path"))
    manifest = spec.get("artifact_manifest")
    if not (uri or manifest) or resolution["input_verified"] is False:
        return
    root = _graded_checkout_root(spec, repo_root)
    try:
        live = live_manifests()
        if uri:
            # URI inputs have already been fetched and re-hashed by the resolver.
            _check_conflicts(uri, [e for rows in live.values() for e in rows], root)
        else:
            _bind_named_layout(resolution, root, live)
    except (ArtifactError, SignoffError, ValueError) as exc:
        raise ArtifactUnavailable(uri or manifest, str(exc)) from exc


def disclosure(resolution: dict[str, Any]) -> dict[str, Any]:
    """Identify the prior store observation without claiming a fresh read."""
    if "artifact_verification" not in resolution:
        return {}
    return {
        "content_hash_basis": "artifact_verification",
        "artifact_verification": resolution["artifact_verification"],
    }
