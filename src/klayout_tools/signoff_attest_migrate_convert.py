"""One classic attestation envelope to the record format (issue #5947).

The per-envelope half of ``klt signoff --migrate-records``; the manifest
walk and publication are :mod:`.signoff_attest_migrate`. ``convert`` reads
a committed classic envelope, proves the conversion faithful and the
evidence fresh, and returns the two byte strings to publish -- or raises
:class:`Refused` naming the artifact. No declared command runs: every
judgment is carried verbatim under the ``id`` a fresh ``--records`` run
would give it; only shape moves (:func:`_live` assembles exactly what
``build_attestation(..., records=...)`` would, from the classic checks).
"""

from __future__ import annotations

import copy
import json
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from .env_provenance import find_repo_root
from .signoff_artifact import resolve_input_artifact_value
from .signoff_attest import (
    _ITEM_TITLES,
    HASH_ALGORITHM,
    PRODUCER,
    _read_inventory,
    _validated_inventory,
    render_envelope,
)
from .signoff_attest_canonical_yaml import rehash_members
from .signoff_attest_carry import destination_glob_problem
from .signoff_attest_input import attestation_block
from .signoff_base import SCHEMA_VERSION, AttestationError
from .signoff_git_source import member_label
from .signoff_input_set import _record_members, verify_generic_input_set
from .signoff_records import (
    RECORD_FORMAT,
    attach_lines,
    committed_view,
    envelope_kind,
    input_binding,
    key_judgment_checks,
    line_roles,
    parse_records,
    render_records,
    requested_path,
)
from .signoff_records_guard import overlap_problem, ownership_problem

# Skip reasons: nothing to convert, and not an error.
SKIP_ALREADY_RECORDS = "already_records"
SKIP_NOT_ATTESTATION = "not_an_attestation"
SKIP_STREAM = "stream_attestation"
SKIP_UNREADABLE = "unreadable"

# Refusal reasons: a conversion that could not be faithful, exit ``3``.
REFUSE_STALE_MEMBER = "stale_evidence"
REFUSE_STALE_INVENTORY = "stale_inventory"
REFUSE_STALE_PIN = "stale_manifest_pin"
REFUSE_RECORDED = "recorded_freshness"
REFUSE_FAILING = "failing_attestation"
REFUSE_UNSUPPORTED = "unsupported"
REFUSE_MALFORMED = "malformed_evidence"
REFUSE_DESTINATION = "destination_refused"

#: The attest modes a records line can carry.
_RULES = (None, "presence", "yaml")


SCHEMA_VERSION_MIGRATE = 1

#: Skip reasons: nothing to convert, and not an error.
SKIP_ALREADY_RECORDS = "already_records"
SKIP_NOT_ATTESTATION = "not_an_attestation"
SKIP_STREAM = "stream_attestation"
SKIP_UNREADABLE = "unreadable"

#: Refusal reasons: a conversion that could not be faithful, exit ``3``.
REFUSE_STALE_MEMBER = "stale_evidence"
REFUSE_STALE_INVENTORY = "stale_inventory"
REFUSE_STALE_PIN = "stale_manifest_pin"
REFUSE_RECORDED = "recorded_freshness"
REFUSE_FAILING = "failing_attestation"
REFUSE_UNSUPPORTED = "unsupported"
REFUSE_MALFORMED = "malformed_evidence"
REFUSE_DESTINATION = "destination_refused"

#: The attest modes a records line can carry.
_RULES = (None, "presence", "yaml")


class Refused(Exception):
    """One citation cannot be converted faithfully; ``reason`` is its token
    and the message names the artifact."""

    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(detail)
        self.reason = reason


class _Skip(Exception):
    """One citation has nothing to convert; ``reason`` is its skip token."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass
class _Plan:
    """One distinct classic envelope's conversion: what to write and the
    pin its citations take."""

    file: str
    records_file: str
    records_rel: str
    classic_pin: str
    new_pin: str
    envelope_bytes: bytes
    records_bytes: bytes
    members: int
    judgments: int


# --------------------------------------------------------------------------- #
# Converting one classic envelope
# --------------------------------------------------------------------------- #


def records_file_for(envelope_path: str) -> str:
    """Where a classic envelope's records file goes: beside it, the same
    name under a ``.records`` extension (``evidence/item9.json`` ->
    ``evidence/item9.records``)."""
    head, name = os.path.split(envelope_path)
    return os.path.join(head, os.path.splitext(name)[0] + ".records")


def _records_rel(records_file: str, root: str, inventory_path: str, source: str) -> str:
    """The repository-relative records path the producer's own
    ``requested_path`` accepts (a symlink, a path outside the repository or
    the inventory itself are refused there); never ``None``, the path being
    given."""
    rel = requested_path(records_file, root, inventory_path, source)
    if rel is None:  # pragma: no cover - only an absent path yields None
        raise AttestationError("--records must name a file")
    return rel


def _checks(raw_checks: list[Any]) -> list[dict[str, Any]]:
    """The classic checks, copied, each one a passing check under a rule this
    format writes."""
    if not raw_checks:
        raise Refused(REFUSE_MALFORMED, "the envelope carries no checks")
    checks = copy.deepcopy(raw_checks)
    for check in checks:
        if not isinstance(check, dict) or "check" not in check or "role" not in check:
            raise Refused(
                REFUSE_MALFORMED, "a check is not a {check, role, ...} object"
            )
        if check.get("passed") is not True:
            raise Refused(REFUSE_FAILING, f"the {check['role']} check did not pass")
        if check["check"] == "present" and (
            "path" not in check or check.get("attest") not in _RULES
        ):
            raise Refused(
                REFUSE_UNSUPPORTED,
                f"a present check names no path or attest rule {check.get('attest')!r}",
            )
    return checks


def _local_path(value: Any) -> Any:
    return value.get("path") if isinstance(value, Mapping) else value


def _pinned_inventory_hash(envelope: Mapping[str, Any], source: str) -> str | None:
    """The hash the classic envelope pinned its inventory under: its
    ``content_hash``, or item 1's member line for it."""
    block = envelope.get("provenance", {}).get("input")
    block = block if isinstance(block, Mapping) else {}
    paths = block.get("paths")
    if paths is None:
        return block.get("content_hash")
    for member in paths if isinstance(paths, list) else []:
        if isinstance(member, Mapping) and _local_path(member.get("path")) == source:
            return member.get("content_hash")
    raise Refused(
        REFUSE_STALE_INVENTORY, "the classic paths set does not pin the inventory"
    )


def _refuse_recorded(inventory: Mapping[str, Any]) -> None:
    """Item 1's ``derived[].recorded`` freshness: name the artifact and the
    ``check`` it needs before the inventory can be attested with records."""
    for entry in inventory.get("derived") or []:
        if isinstance(entry, Mapping) and "recorded" in entry:
            artifact = entry.get("path")
            raise Refused(
                REFUSE_RECORDED,
                f"derived artifact '{artifact}' declares 'recorded' freshness, which "
                "--records does not accept (issue #5945): declare 'check' instead -- a "
                f"command that fails while '{artifact}' is stale, e.g. klt netlist ... "
                "--check (it may be local_only) -- re-attest classically, then migrate",
            )


def _live(
    envelope: Mapping[str, Any],
    inventory: Mapping[str, Any],
    inventory_hash: str,
    checks: Sequence[Mapping[str, Any]],
    records_rel: str,
) -> dict[str, Any]:
    """The live record-format result a fresh ``--records`` attestation would
    assemble from the classic envelope's own checks and provenance."""
    item = envelope["t1_item"]
    passed = sum(1 for check in checks if check["passed"])
    return {
        "schema_version": envelope["schema_version"],
        "kind": envelope_kind(records_rel),
        "status": envelope["status"],
        "t1_item": item,
        "summary": (
            f"T1 item {item} ({_ITEM_TITLES[item]}): {passed}/{len(checks)} "
            f"attestation checks passed ({PRODUCER})"
        ),
        "source": envelope["source"],
        "attestation": attestation_block(
            PRODUCER,
            HASH_ALGORITHM,
            checks,
            passed,
            inventory=inventory,
            record_format=RECORD_FORMAT,
        ),
        "provenance": {
            **envelope["provenance"],
            "input": input_binding(envelope["source"], inventory_hash, records_rel),
        },
    }


def _member(check: Mapping[str, Any]) -> tuple[Any, str]:
    path = check["path"]
    return (
        json.dumps(path, sort_keys=True) if isinstance(path, dict) else path
    ), check["role"]


def _paths_agree(
    envelope: Mapping[str, Any], checks: Sequence[Mapping[str, Any]]
) -> None:
    """Item 1's classic ``provenance.input.paths`` set binds the same members
    and digests its ``present`` checks do, so converting the checks to lines
    drops no pin."""
    paths = envelope["provenance"]["input"]["paths"]
    bound = {
        _local_path(member["path"]): member.get("content_hash")
        for member in paths
        if _local_path(member.get("path")) != envelope["source"]
    }
    present = {
        check["path"]: check.get("content_hash")
        for check in checks
        if check["check"] == "present"
    }
    if bound != present:
        raise Refused(
            REFUSE_MALFORMED,
            "provenance.input.paths and the present checks bind different members",
        )


def _nothing_dropped(
    checks: Sequence[Mapping[str, Any]],
    lines: Sequence[Mapping[str, Any]],
    envelope: Mapping[str, Any],
) -> None:
    """The records lines are exactly the passing ``present`` checks -- every
    member and role, re-read canonically -- and, for item 1, the paths set."""
    owner = envelope["source"]
    if parse_records(render_records(lines, owner)) != list(lines):
        raise Refused(REFUSE_MALFORMED, "the records lines do not re-read as written")
    pinned = sorted(_member(c) for c in checks if c["check"] == "present")
    listed = sorted((line["path"], role) for line in lines for role in line_roles(line))
    if pinned != listed:
        raise Refused(REFUSE_MALFORMED, "a present check has no records line")
    if envelope["t1_item"] == 1:
        _paths_agree(envelope, checks)


def _refuse_stale(
    lines: Sequence[Mapping[str, Any]], item: int, file: str, root: str
) -> None:
    """Every pinned line re-hashes from this checkout, through the grader's
    own member verification (working-tree bytes, the pinned Git blob, the
    canonical YAML parse; the git index is the basis)."""
    raw, yaml_members, refused = _record_members(lines, item)
    if refused:
        name = member_label(refused[0]["path"])
        raise Refused(
            REFUSE_UNSUPPORTED, f"a Git member this build cannot re-hash: {name}"
        )
    spec = {"kind": "file", "file": file, "content_hash": None, "pointer": None}
    evidence_dir = os.path.dirname(os.path.abspath(file))
    unverified = [
        row
        for row in (
            *verify_generic_input_set(raw, spec, file, root),
            *rehash_members(
                yaml_members, spec, evidence_dir, root, resolve_input_artifact_value
            ),
        )
        if row["status"] != "verified"
    ]
    if unverified:
        names = ", ".join(
            f"{member_label(row['path'])} ({row['status']})" for row in unverified
        )
        raise Refused(
            REFUSE_STALE_MEMBER,
            f"{len(unverified)} covered member(s) no longer re-hash: {names} "
            "-- re-attest, then migrate",
        )


def _root(file: str, root: str | None) -> str:
    """``root`` (``--repo-root``), else the repository the envelope sits in."""
    root = root or find_repo_root(os.path.dirname(os.path.realpath(file)))
    if root is None:
        raise Refused(REFUSE_UNSUPPORTED, "the envelope is not inside a git repository")
    return root


def _shape(envelope: Mapping[str, Any]) -> None:
    """The envelope declares what this build writes: the current schema, a
    passing status and the one hashing rule."""
    if envelope.get("schema_version") != SCHEMA_VERSION:
        raise Refused(
            REFUSE_UNSUPPORTED,
            f"schema_version {envelope.get('schema_version')!r}; this build writes "
            f"{SCHEMA_VERSION} -- regenerate it first",
        )
    if envelope.get("status") != "pass":
        raise Refused(REFUSE_FAILING, f"status {envelope.get('status')!r}")
    algorithm = envelope["attestation"].get("hash_algorithm")
    if algorithm != HASH_ALGORITHM:
        raise Refused(
            REFUSE_UNSUPPORTED,
            f"hash_algorithm {algorithm!r}; this build writes {HASH_ALGORITHM} lines",
        )


def convert(envelope: dict[str, Any], file: str, root: str | None) -> _Plan:
    """The conversion of one classic envelope, or :class:`Refused`.

    ``root`` is the repository root (``--repo-root``), else discovered from
    the envelope's location; ``file`` is the envelope path as cited."""
    item, attestation = envelope["t1_item"], envelope["attestation"]
    root = _root(file, root)
    _shape(envelope)
    source = envelope.get("source")
    if not isinstance(source, str) or not source:
        raise Refused(REFUSE_MALFORMED, "the envelope names no inventory (source)")
    inventory_path = os.path.join(root, source)
    try:
        inventory, inventory_hash = _read_inventory(inventory_path)
    except AttestationError as exc:
        raise Refused(REFUSE_STALE_INVENTORY, str(exc)) from exc
    pinned = _pinned_inventory_hash(envelope, source)
    if pinned != inventory_hash:
        raise Refused(
            REFUSE_STALE_INVENTORY,
            f"the inventory re-hashes to {inventory_hash}, not its pin {pinned} "
            "-- re-attest, then migrate",
        )
    if item == 1:
        _refuse_recorded(inventory)
    try:
        _validated_inventory(inventory, item, root, source, True)
        checks = _checks(attestation["checks"])
        key_judgment_checks(checks)
        records_file = records_file_for(file)
        records_rel = _records_rel(records_file, root, inventory_path, source)
        live = _live(envelope, inventory, inventory_hash, checks, records_rel)
        attach_lines(live, records_rel)
    except AttestationError as exc:
        raise Refused(REFUSE_UNSUPPORTED, str(exc)) from exc
    lines = live["records"]["lines"]
    _nothing_dropped(checks, lines, envelope)
    _refuse_stale(lines, item, file, root)
    problem = (
        overlap_problem(live, records_file, file)
        or destination_glob_problem(live, records_file, file)
        or ownership_problem(records_file, source)
    )
    if problem is not None:
        raise Refused(REFUSE_DESTINATION, problem)
    return _Plan(
        file=file,
        records_file=records_file,
        records_rel=records_rel,
        classic_pin=envelope["provenance"]["input"]["content_hash"],
        new_pin=inventory_hash,
        envelope_bytes=render_envelope(committed_view(live)).encode("utf-8"),
        records_bytes=render_records(lines, source).encode("utf-8"),
        members=len(lines),
        judgments=len(checks) - sum(1 for c in checks if c["check"] == "present"),
    )
