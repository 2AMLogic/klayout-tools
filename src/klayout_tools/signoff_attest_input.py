"""Item-1 input-set binding for ``klt signoff --attest`` (#4764).

Split out of :mod:`klayout_tools.signoff_attest` to keep that module under its
file-size ceiling."""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from . import _provenance
from ._jsonnum import is_int
from ._provenance import sha256_file
from .signoff_attest_glob import (
    GLOB_SCHEMA_VERSION,
    _inventory_globs,
    is_glob_entry,
)
from .signoff_base import AttestationError
from .signoff_git_source import git_entry, git_source
from .signoff_input_set import member_set_digest
from .signoff_records import _valid_local_path


def normalized_description(source: Mapping[str, Any]) -> str | None:
    """The inventory's ``description`` as the envelope carries it (issue
    #5573): the string verbatim, or ``None`` when ``source`` declares no
    ``description``, a non-string, or one that is empty or whitespace-only
    -- the one rule both producers apply, so they cannot disagree about
    what "no disclosure" means. Never truncated or rewritten."""
    value = source.get("description")
    if not isinstance(value, str) or not value.strip():
        return None
    return value


def attestation_block(
    producer: str,
    hash_algorithm: str,
    checks: Sequence[Mapping[str, Any]],
    passed_count: int,
    *,
    inventory: Mapping[str, Any] | None = None,
    description: str | None = None,
    record_format: int | None = None,
) -> dict[str, Any]:
    """The ``attestation`` block every ``klt signoff --attest`` envelope
    carries (issue #5573; assembled here so neither producing module grows
    for a shape they share).

    Key order is contract: an envelope whose inventory declared no
    ``description`` must render byte-identically to pre-#5573 output, so
    the shared keys keep their historical order and the two optional keys
    append at the end. ``inventory`` (the inventory-based producer) records
    ``inventory_schema_version`` and, through :func:`normalized_description`,
    the carried ``description``; ``description`` (the stream producer, whose
    optional inventory is parsed under its own guard) is the pre-normalized
    disclosure. Both normalize through the one rule, so the two producers
    cannot disagree about what "no disclosure" means. ``record_format``
    (issue #5945) marks a record-format result; absent, the block is the
    classic one."""
    block: dict[str, Any] = {"producer": producer}
    if inventory is not None:
        block["inventory_schema_version"] = inventory["schema_version"]
    block["hash_algorithm"] = hash_algorithm
    if record_format is not None:
        block["record_format"] = record_format
    block["check_count"] = len(checks)
    block["passed_count"] = passed_count
    block["checks"] = checks
    if description is None and inventory is not None:
        description = normalized_description(inventory)
    if description is not None:
        block["description"] = description
    return block


def attestation_provenance(
    klt_version: str, klayout_version: str | None, binding: Any
) -> dict[str, Any]:
    """The ``provenance`` block both ``--attest`` producers write.

    ``klt_git_commit`` / ``klt_reinstall_spec`` (issue #8347) come from the
    same ``klt_build_handle()`` every report envelope uses, in the same key
    order, so an attestation names its build exactly like ``klt drc`` does:
    ``None`` when the helper recovers none, never fabricated."""
    git_commit, reinstall_spec = _provenance.klt_build_handle()
    return {
        "klt_version": klt_version,
        "klt_git_commit": git_commit,
        "klt_reinstall_spec": reinstall_spec,
        "klayout_version": klayout_version,
        "pdk": None,
        "deck": None,
        "input": binding,
    }


def input_binding(
    item: int,
    root: str,
    normalized: Mapping[str, Any],
    inventory_rel: str,
    inventory_hash: str,
) -> tuple[dict[str, Any], str]:
    """The envelope's ``provenance.input`` and the digest a manifest pins.

    Item 1 binds the whole input set (every source, every derived file and the
    inventory itself) through ``provenance.input.paths`` so editing any member
    makes the manifest row ``stale_evidence``. An unreadable local file is
    omitted. Git members bind their declared digest even when their blob
    cannot be read. In either case the presence check fails at mint time.
    Other items bind the inventory alone."""
    if item != 1:
        return (
            {
                "path": {"path": inventory_rel, "scope": "repo"},
                "content_hash": inventory_hash,
            },
            inventory_hash,
        )
    member_paths = {
        *normalized["sources"],
        *(entry["path"] for entry in normalized["derived"]),
        inventory_rel,
    }
    members: list[tuple[dict[str, str], str]] = []
    for path in sorted(member_paths, key=lambda value: value.encode("utf-8")):
        digest = sha256_file(os.path.join(root, path))
        if digest is not None:
            members.append(({"path": path, "scope": "repo"}, f"sha256:{digest}"))
    members.extend(
        (location.binding(), f"sha256:{expected}")
        for location, expected in sorted(normalized["git_sources"].items())
    )
    combined = member_set_digest(members)
    return (
        {
            "paths": [
                {"path": path, "content_hash": digest} for path, digest in members
            ],
            "content_hash": combined,
        },
        combined,
    )


def declared_item1_members(
    inventory: Mapping[str, Any],
) -> tuple[list[tuple[Any, str | None]], list[str]]:
    """The pinned design inventory's literal sources and derived artifacts,
    each with the sha256 it declares (a pinned Git source alone does), and the
    patterns of its source globs, which are expanded against the index at
    grade time. This reads declarations only, so an absent local file or Git
    object still names a required records line.
    """
    sources, derived = inventory.get("sources"), inventory.get("derived")
    if (
        not isinstance(sources, list)
        or not sources
        or not isinstance(derived, list)
        or not derived
    ):
        raise AttestationError(
            "item 1 inventory must declare sources and derived lists"
        )
    globs = _inventory_globs(inventory, (("sources", "source"),))
    version = inventory.get("schema_version")
    if globs is None or (
        globs and not (is_int(version) and version >= GLOB_SCHEMA_VERSION)
    ):
        raise AttestationError("item 1 inventory has a glob --attest refuses")
    members: list[tuple[Any, str | None]] = []
    for source in sources:
        if git_entry(source):
            location, digest = git_source(source, "sources")
            members.append((location.binding(), digest))
        elif not is_glob_entry(source):
            members.append((_explicit_member_path(source), None))
    members.extend((_explicit_member_path(entry), None) for entry in derived)
    return members, [pattern for _role, pattern in globs]


def _explicit_member_path(entry: Any) -> str:
    raw = entry.get("path") if isinstance(entry, Mapping) else entry
    if not isinstance(raw, str) or not raw.strip():
        raise AttestationError("item 1 inventory member must name a path")
    path = os.path.normpath(raw).replace(os.sep, "/")
    if not _valid_local_path(path):
        raise AttestationError("item 1 inventory member must be repository-relative")
    return path


def input_line(
    result: Mapping[str, Any],
    stream_item: int,
    show: Callable[[str], str] | None = None,
) -> str:
    """The text summary of an attestation's bound input, plus -- for a live
    result carrying one (:func:`with_entry`) -- the manifest entry to cite.
    A carried ``attestation.description`` rides along as its own line
    (issue #5573).

    ``show`` (the ``--attest`` text renderer passes ``escaped``, issue
    #10332) fits the disclosure, which comes from a committed inventory: the
    value alone, never the summary, so the line breaks written here stay
    line breaks and a break character the disclosure holds is a value to
    show."""
    binding = result["provenance"]["input"]
    digest = f"({binding['content_hash']})"
    if "paths" in binding:
        # Item 1 binds its whole input set (#4764): name the set, not one file.
        line = f"input set: {len(binding['paths'])} files {digest}"
    else:
        label = "stream" if result["t1_item"] == stream_item else "inventory"
        line = f"{label}: {binding['path']['path']} {digest}"
    records = result.get("records")
    if isinstance(records, Mapping):
        # Record format (issue #5945): the per-member pins live in a second
        # file, which the index must track before either gate reads it
        # (issue #11578).
        line += f"\nrecords: {records['path']} ({len(records['lines'])} files)"
        line += " -- git add it before --check or --manifest"
    attestation = result.get("attestation")
    disclosure = (
        normalized_description(attestation)
        if isinstance(attestation, Mapping)
        else None
    )
    if disclosure is not None:
        # The claimant's scope disclosure (issue #5573), surfaced so a human
        # reader sees it without opening the JSON.
        line += f"\ndescription: {disclosure if show is None else show(disclosure)}"
    entry = result.get("manifest_entry")
    if entry:
        file = entry["file"] or "<envelope path>"
        line += (
            f"\nmanifest entry: {{file: {file}, content_hash: {entry['content_hash']}}}"
        )
    return line


def with_entry(result: dict[str, Any], output: str | None) -> dict[str, Any]:
    """``result`` plus the ``manifest_entry`` to cite for the envelope at
    ``output`` (issue #5124). Call after the envelope is written, so its
    committed bytes are unchanged; live results only."""
    binding = result["provenance"]["input"]
    result["manifest_entry"] = {
        "file": output,
        "content_hash": binding["content_hash"],
    }
    return result
