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
from dataclasses import dataclass
from typing import Any

from ._report_verify import load_committed_report
from .signoff import _normalize_evidence_entry
from .signoff_attest import _ITEM_TITLES, PRODUCER
from .signoff_attest_migrate_conflicts import (
    Reader,
    current_bytes,
    publication_problem,
    reader,
    write_conflicts,
)
from .signoff_attest_migrate_convert import _Plan, convert
from .signoff_attest_migrate_verify import (
    REFUSE_CONFLICT,
    REFUSE_STALE_PIN,
    REFUSE_UNREADABLE,
    SKIP_ALREADY_RECORDS,
    SKIP_NOT_ATTESTATION,
    SKIP_STREAM,
    Refused,
    _Skip,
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
    names one that is already in record format or that klt did not mint;
    one that cannot be read is :class:`Refused`."""
    try:
        envelope = load_committed_report(file, SignoffError)
    except SignoffError as exc:
        raise Refused(REFUSE_UNREADABLE, str(exc)) from exc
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


@dataclass
class _Citation:
    """One manifest citation of a file, and what reading that file decided."""

    where: dict[str, Any]
    file: str
    raw: Any
    old: str | None
    key: str
    outcome: _Plan | Refused | _Skip


def _outcome(
    file: str, repo_root: str | None, before: dict[str, bytes | None]
) -> _Plan | Refused | _Skip:
    """Convert the envelope at ``file``, remembering in ``before`` what its
    two destinations held."""
    before[file] = current_bytes(file)
    try:
        plan = convert(_classic(file), file, repo_root)
    except (Refused, _Skip) as outcome:
        return outcome
    before[plan.records_file] = current_bytes(plan.records_file)
    return plan


def _read_citations(
    evidence: Mapping[str, Any],
    repo_root: str | None,
    before: dict[str, bytes | None],
) -> tuple[list[_Citation | dict[str, Any]], list[Reader]]:
    """Every citation in manifest order (a ``dict`` is one that names no plain
    file, already a skip record) and what each cited file reads."""
    citations: list[_Citation | dict[str, Any]] = []
    readers: list[Reader] = []
    outcomes: dict[str, _Plan | Refused | _Skip] = {}
    for key, group_index, index, raw in _evidence_specs(evidence):
        where = _where(key, group_index, index)
        file = _cited_file(raw)
        if file is None:
            spec = _normalize_evidence_entry(raw) if isinstance(raw, Mapping) else None
            if spec is not None and spec["kind"] == "file":
                readers.append(reader(None, spec["file"], repo_root))
            citations.append({**where, "reason": SKIP_NOT_ATTESTATION})
            continue
        real = os.path.realpath(file)
        if real not in outcomes:
            outcomes[real] = _outcome(file, repo_root, before)
            readers.append(reader(real, file, repo_root))
        old = raw.get("content_hash") if isinstance(raw, Mapping) else None
        citations.append(_Citation(where, file, raw, old, real, outcomes[real]))
    return citations, readers


def _decide(
    citations: list[_Citation | dict[str, Any]],
    readers: list[Reader],
    source: str,
) -> dict[str, tuple[str, str]]:
    """``{key: (reason, detail)}`` for every planned envelope that must not be
    written: one of its citations is refused (rewriting it would break that
    citation), or its writes collide with another's."""
    cited = [c for c in citations if isinstance(c, _Citation)]
    plans = {c.key: c.outcome for c in cited if isinstance(c.outcome, _Plan)}
    blocked = {
        c.key: (
            REFUSE_CONFLICT,
            "another citation of this envelope pins a different hash, and "
            "rewriting the envelope would break it",
        )
        for c in cited
        if c.key in plans and c.old not in (None, plans[c.key].classic_pin)
    }
    eligible = {key: plan for key, plan in plans.items() if key not in blocked}
    movers = {
        c.key
        for c in cited
        if c.key in eligible and c.old not in (None, eligible[c.key].new_pin)
    }
    conflicts = write_conflicts(eligible, movers, readers, source)
    return {
        **blocked,
        **{key: (REFUSE_CONFLICT, why) for key, why in conflicts.items()},
    }


def _refusal(
    plan: _Plan | Refused,
    old: str | None,
    blocked: tuple[str, str] | None,
) -> tuple[str, str] | None:
    """``(reason, detail)`` when this citation is refused, else ``None``."""
    if isinstance(plan, Refused):
        return plan.reason, str(plan)
    if old is not None and old != plan.classic_pin:
        return REFUSE_STALE_PIN, (
            f"the manifest pins {old}, the envelope's input hash is "
            f"{plan.classic_pin} -- re-pin (--repin) or re-attest first"
        )
    return blocked


def plan_migration(
    manifest: dict[str, Any],
    source: str,
    text: str,
    *,
    repo_root: str | None = None,
    before: dict[str, bytes | None] | None = None,
) -> tuple[
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    dict[str, bytes],
    list[_Plan],
]:
    """``(migrated, skipped, refused, writes, plans)`` for ``manifest`` (read
    from ``source`` as ``text``), writing nothing. ``writes`` maps each
    destination path to the bytes it takes -- every records file, every
    envelope, and the manifest itself when a pin moved -- and is empty when
    nothing was converted. ``before`` collects what the envelopes and records
    destinations held when they were read."""
    evidence = manifest.get("evidence")
    if evidence is None:
        return [], [], [], {}, []
    if not isinstance(evidence, Mapping):
        raise SignoffError(
            f"manifest 'evidence' must be a JSON object, got {type(evidence).__name__}"
        )
    before = {} if before is None else before
    citations, readers = _read_citations(evidence, repo_root, before)
    blocked = _decide(citations, readers, source)
    migrated: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    refused: list[dict[str, Any]] = []
    used: dict[str, _Plan] = {}
    repinned = False
    for citation in citations:
        if not isinstance(citation, _Citation):
            skipped.append(citation)
            continue
        where = {**citation.where, "file": citation.file}
        plan, old = citation.outcome, citation.old
        if isinstance(plan, _Skip):
            skipped.append({**where, "reason": plan.reason})
        elif problem := _refusal(plan, old, blocked.get(citation.key)):
            refused.append({**where, "reason": problem[0], "detail": problem[1]})
        else:
            assert isinstance(plan, _Plan)  # _refusal took every Refused
            used[citation.key] = plan
            if old is not None and old != plan.new_pin:
                citation.raw["content_hash"] = plan.new_pin
                repinned = True
            migrated.append(
                {
                    **where,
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
    return migrated, skipped, refused, writes, list(used.values())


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
    :class:`SignoffError` when the manifest cannot be read or written back, or
    a destination changed between planning and publication."""
    before = {os.path.abspath(source): current_bytes(source)}
    manifest, text = read_manifest(source)
    migrated, skipped, refused, writes, plans = plan_migration(
        manifest, source, text, repo_root=repo_root, before=before
    )
    if writes:
        ordered = sorted(
            writes.items(), key=lambda item: not item[0].endswith(".records")
        )
        try:
            expected = {path: (before.get(path), data) for path, data in writes.items()}
            problem = publish_together(
                ordered, lambda: publication_problem(plans, expected)
            )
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
