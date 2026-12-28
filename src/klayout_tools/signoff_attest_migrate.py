"""``klt signoff --migrate-records``: classic attestation evidence to the
record format, in place (issue #5947, phase 3 of #5945).

``--records`` (record format 2, :mod:`.signoff_records`) splits a ``klt
signoff --attest`` envelope into a judgment envelope and a per-file records
file that git merges line by line. This mode converts evidence minted before
that format existed, so a repository lands the conversion as one reviewable
PR instead of a hand edit:

    klt signoff --migrate-records --manifest signoff/manifest.json

For every **classic** envelope the manifest cites -- ``kind: "generic"``
with an ``attestation`` block from ``klt signoff --attest`` -- it writes
``<envelope>.records`` beside the envelope, rewrites the envelope as the
judgment envelope, and moves the citation's ``content_hash`` to the
inventory's own hash, the pin record format binds. Items already in record
format, and citations that are not klt attestations, are skipped, so a
mixed-format checkout converts item by item. Running it again writes
nothing.

**Conversion, not re-attestation.** No declared command runs and nothing is
re-derived from the tree except freshness: every judgment -- a command's
exit status, a tool or PDK pin, a citation or metric check -- is carried
over verbatim from the committed classic envelope
(:mod:`.signoff_attest_migrate_convert`). The producer recorded in
``provenance`` therefore stays the classic mint's:
bump the pin and re-attest *before* migrating when the evidence must name
a newer build.

**Refusal is per citation.** A classic envelope is converted only when the
conversion is faithful and the evidence is fresh, and a refusal leaves that
citation's envelope, its records file and its manifest pin byte-identical
while every other eligible citation is still converted. Every file of the
migration -- records, envelopes, manifest -- is published together or not
at all (:func:`.signoff_publish.publish_together`).
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from typing import Any

from ._report_verify import load_committed_report
from .signoff import _normalize_evidence_entry
from .signoff_attest import _ITEM_TITLES, PRODUCER
from .signoff_attest_migrate_convert import (
    REFUSE_STALE_PIN,
    SKIP_ALREADY_RECORDS,
    SKIP_NOT_ATTESTATION,
    SKIP_STREAM,
    SKIP_UNREADABLE,
    Refused,
    _Plan,
    _Skip,
    convert,
)
from .signoff_base import RECORDS_ENVELOPE_KIND, STREAM_ATTESTABLE_ITEM, SignoffError
from .signoff_publish import publish_together
from .signoff_repin import _evidence_specs

#: ``schema_version`` of the ``--migrate-records`` payload.
SCHEMA_VERSION_MIGRATE = 1

#: ``status`` when at least one citation was converted (files were written).
STATUS_MIGRATED = "migrated"
#: ``status`` when nothing was converted (no file is touched).
STATUS_UNCHANGED = "unchanged"


# --------------------------------------------------------------------------- #
# Reading the manifest and classifying its citations
# --------------------------------------------------------------------------- #


def read_manifest(source: str) -> tuple[dict[str, Any], str]:
    """The parsed manifest at ``source`` and its text; :class:`SignoffError`
    when it cannot be read, is not JSON or is not an object."""
    try:
        with open(source, encoding="utf-8") as handle:
            text = handle.read()
    except OSError as exc:
        raise SignoffError(f"manifest '{source}' could not be read: {exc}") from exc
    try:
        manifest = json.loads(text)
    except ValueError as exc:
        raise SignoffError(f"manifest '{source}' is not valid JSON: {exc}") from exc
    if not isinstance(manifest, dict):
        raise SignoffError(
            f"manifest '{source}' must be a JSON object, got {type(manifest).__name__}"
        )
    return manifest, text


def _cited_file(raw: Any) -> str | None:
    """The envelope path a citation names, or ``None`` for one that is not a
    plain file-backed citation (a command, a composite ``pointer``, or a
    malformed entry)."""
    if not isinstance(raw, Mapping):
        return raw if isinstance(raw, str) else None
    spec = _normalize_evidence_entry(raw)
    if spec is None or spec["kind"] != "file" or spec["pointer"] is not None:
        return None
    return spec["file"]


def _classic(file: str) -> dict[str, Any]:
    """The classic inventory attestation envelope at ``file``. ``_Skip``
    names one that is already in record format, that klt did not mint, or
    that cannot be read."""
    try:
        envelope = load_committed_report(file, SignoffError)
    except SignoffError as exc:
        raise _Skip(SKIP_UNREADABLE) from exc
    attestation = envelope.get("attestation")
    attestation = attestation if isinstance(attestation, Mapping) else {}
    if envelope.get("kind") == RECORDS_ENVELOPE_KIND or "record_format" in attestation:
        raise _Skip(SKIP_ALREADY_RECORDS)
    if (
        envelope.get("kind") != "generic"
        or attestation.get("producer") != PRODUCER
        or not isinstance(attestation.get("checks"), list)
        or envelope.get("t1_item") not in _ITEM_TITLES
    ):
        raise _Skip(SKIP_NOT_ATTESTATION)
    if envelope["t1_item"] == STREAM_ATTESTABLE_ITEM:
        raise _Skip(SKIP_STREAM)
    return envelope


# --------------------------------------------------------------------------- #
# Planning and publishing the whole manifest
# --------------------------------------------------------------------------- #


def _where(key: str, group_index: int | None, index: int | None) -> dict[str, Any]:
    where: dict[str, Any] = {"item": key, "index": index}
    if group_index is not None:
        where["group_index"] = group_index
    return where


def plan_migration(
    manifest: dict[str, Any], source: str, text: str, *, repo_root: str | None = None
) -> tuple[
    list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], dict[str, bytes]
]:
    """``(migrated, skipped, refused, writes)`` for ``manifest`` (read from
    ``source`` as ``text``), writing nothing. ``writes`` maps each destination
    path to the bytes it takes -- every records file, every envelope, and the
    manifest itself when a pin moved -- and is empty when nothing was
    converted."""
    evidence = manifest.get("evidence")
    if evidence is None:
        return [], [], [], {}
    if not isinstance(evidence, Mapping):
        raise SignoffError(
            f"manifest 'evidence' must be a JSON object, got {type(evidence).__name__}"
        )
    migrated: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    refused: list[dict[str, Any]] = []
    plans: dict[str, _Plan] = {}
    used: dict[str, _Plan] = {}
    repinned = False
    for key, group_index, index, raw in _evidence_specs(evidence):
        where = _where(key, group_index, index)
        file = _cited_file(raw)
        if file is None:
            skipped.append({**where, "reason": SKIP_NOT_ATTESTATION})
            continue
        try:
            envelope = _classic(file)
            real = os.path.realpath(file)
            plan = plans.get(real) or convert(envelope, file, repo_root)
            old = raw.get("content_hash") if isinstance(raw, Mapping) else None
            if old is not None and old != plan.classic_pin:
                raise Refused(
                    REFUSE_STALE_PIN,
                    f"the manifest pins {old}, the envelope's input hash is "
                    f"{plan.classic_pin} -- re-pin (--repin) or re-attest first",
                )
        except _Skip as skip:
            skipped.append({**where, "file": file, "reason": skip.reason})
            continue
        except Refused as exc:
            refused.append(
                {**where, "file": file, "reason": exc.reason, "detail": str(exc)}
            )
            continue
        plans[real] = used[real] = plan
        if old is not None and old != plan.new_pin:
            raw["content_hash"] = plan.new_pin
            repinned = True
        migrated.append(
            {
                **where,
                "file": file,
                "records": plan.records_rel,
                "members": plan.members,
                "judgments": plan.judgments,
                "old_content_hash": old,
                "new_content_hash": plan.new_pin if old is not None else None,
            }
        )
    writes = {
        path: data
        for plan in used.values()
        for path, data in (
            (plan.records_file, plan.records_bytes),
            (plan.file, plan.envelope_bytes),
        )
    }
    if repinned:
        writes[os.path.abspath(source)] = _render_manifest(manifest, text)
    return migrated, skipped, refused, writes


def _render_manifest(manifest: Mapping[str, Any], text: str) -> bytes:
    """2-space-indented JSON, with a trailing newline when the original had
    one -- the layout every manifest here already uses (as ``--repin``
    renders), so the diff is the moved ``content_hash`` lines."""
    rendered = json.dumps(manifest, indent=2)
    return (rendered + "\n" if text.endswith("\n") else rendered).encode("utf-8")


def migrate_manifest(source: str, *, repo_root: str | None = None) -> dict[str, Any]:
    """``klt signoff --migrate-records --manifest SOURCE``: convert every
    classic attestation the manifest cites, in place, and report what moved.

    Nothing to convert means no file is touched. Otherwise every records
    file, every envelope and the manifest are published together -- records
    first, so a crash never leaves an envelope naming records that were not
    written -- and a failed write leaves all of them as they were. Raises
    :class:`SignoffError` when the manifest cannot be read or written back."""
    manifest, text = read_manifest(source)
    migrated, skipped, refused, writes = plan_migration(
        manifest, source, text, repo_root=repo_root
    )
    if writes:
        ordered = sorted(
            writes.items(), key=lambda item: not item[0].endswith(".records")
        )
        try:
            problem = publish_together(ordered)
        except OSError as exc:
            raise SignoffError(f"could not write the conversion: {exc}") from exc
        if problem is not None:
            raise SignoffError(problem)
    return {
        "schema_version": SCHEMA_VERSION_MIGRATE,
        "status": STATUS_MIGRATED if migrated else STATUS_UNCHANGED,
        "manifest": os.fspath(source),
        "block": manifest.get("block"),
        "migrated_count": len(migrated),
        "skipped_count": len(skipped),
        "refused_count": len(refused),
        "migrated": migrated,
        "skipped": skipped,
        "refused": refused,
    }
