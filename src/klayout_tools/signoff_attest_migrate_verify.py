"""What a classic envelope must still prove before ``--migrate-records``
converts it (issue #5947): its own input binding, read as the grader reads
it, and the membership its pinned inventory declares, enumerated by the
producer's own check builder. No declared command runs.

Also the reason tokens and the two per-citation outcomes the migration
modules share."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from .signoff_attest import _run_checks
from .signoff_base import AttestationError
from .signoff_git_source import member_label
from .signoff_input_set import generic_input_set, member_identity, member_set_digest

# Skip reasons: nothing to convert, and not an error.
SKIP_ALREADY_RECORDS = "already_records"
SKIP_NOT_ATTESTATION = "not_an_attestation"
SKIP_STREAM = "stream_attestation"

# Refusal reasons: a conversion that could not be faithful, exit ``3``.
REFUSE_STALE_MEMBER = "stale_evidence"
REFUSE_STALE_INVENTORY = "stale_inventory"
REFUSE_STALE_PIN = "stale_manifest_pin"
REFUSE_RECORDED = "recorded_freshness"
REFUSE_FAILING = "failing_attestation"
REFUSE_UNSUPPORTED = "unsupported"
REFUSE_MALFORMED = "malformed_evidence"
REFUSE_DESTINATION = "destination_refused"
REFUSE_UNREADABLE = "unreadable_evidence"
REFUSE_CONFLICT = "conflicting_artifact"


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


def _input_block(envelope: Mapping[str, Any]) -> Mapping[str, Any]:
    provenance = envelope.get("provenance")
    block = provenance.get("input") if isinstance(provenance, Mapping) else None
    if not isinstance(block, Mapping):
        raise Refused(REFUSE_MALFORMED, "the envelope has no provenance.input binding")
    return block


def classic_pin(
    envelope: Mapping[str, Any], source: str, inventory_hash: str
) -> str | None:
    """The hash a manifest pins for this classic envelope, once its binding is
    one the conversion can preserve and it pins the inventory as it is now."""
    block = _input_block(envelope)
    owner = ("path", source)
    declared, members = generic_input_set(envelope)
    if envelope["t1_item"] == 1:
        if not declared:
            raise Refused(
                REFUSE_UNSUPPORTED,
                "a legacy single-path item-1 binding (klt before 0.9) pins the "
                "inventory alone, so its gates cannot be preserved -- re-attest, "
                "then migrate",
            )
        if members is None:
            raise Refused(
                REFUSE_MALFORMED, "provenance.input.paths is not a valid input set"
            )
        pinned = {member_identity(path): digest for path, digest in members}.get(owner)
    elif declared or member_identity(block.get("path")) != owner:
        raise Refused(
            REFUSE_MALFORMED, "provenance.input does not bind the named inventory"
        )
    else:
        pinned = block.get("content_hash")
    if pinned != inventory_hash:
        raise Refused(
            REFUSE_STALE_INVENTORY,
            f"the inventory re-hashes to {inventory_hash}, not its pin {pinned} "
            "-- re-attest, then migrate",
        )
    return block.get("content_hash")


def paths_agree(
    envelope: Mapping[str, Any], checks: Sequence[Mapping[str, Any]]
) -> None:
    """Item 1's classic ``provenance.input.paths`` set binds the same members
    and digests its ``present`` checks do, so converting the checks to lines
    drops no pin -- and its combined digest is the one those members produce,
    which is what the classic grader requires of the pin being replaced."""
    _, members = generic_input_set(envelope)
    assert members is not None  # classic_pin refused anything else
    owner = ("path", envelope["source"])
    bound = {
        identity: digest
        for path, digest in members
        if (identity := member_identity(path)) != owner
    }
    present = {
        member_identity(check["path"]): check.get("content_hash")
        for check in checks
        if check["check"] == "present"
    }
    if bound != present:
        raise Refused(
            REFUSE_MALFORMED,
            "provenance.input.paths and the present checks bind different members",
        )
    if member_set_digest(members) != _input_block(envelope).get("content_hash"):
        raise Refused(
            REFUSE_STALE_MEMBER,
            "provenance.input.content_hash is not the digest of its own paths "
            "members -- re-attest, then migrate",
        )


class _NoCommands:
    """Stands in for the command runner: migration enumerates the members a
    fresh attestation would check, and runs nothing."""

    def __call__(
        self, spec: Mapping[str, Any], role: str, **identity: Any
    ) -> dict[str, Any]:
        return {"check": "command", "role": role, "passed": True, **identity}

    def silent_for(self, spec: Mapping[str, Any]) -> bool:
        return True


def _present(checks: Sequence[Mapping[str, Any]]) -> dict[tuple[Any, ...], Any]:
    return {
        (
            check["role"],
            member_identity(check["path"]),
            check.get("attest"),
            check.get("select"),
        ): check
        for check in checks
        if check["check"] == "present"
    }


def verify_members(
    item: int,
    root: str,
    normalized: Mapping[str, Any],
    checks: Sequence[Mapping[str, Any]],
) -> None:
    """The committed ``present`` checks are exactly the ones the pinned
    inventory declares in this checkout -- globs re-expanded from the git
    index -- and every declared member, presence-only included, is there."""
    try:
        current = _present(_run_checks(item, root, normalized, _NoCommands()))
    except AttestationError as exc:
        raise Refused(REFUSE_STALE_MEMBER, str(exc)) from exc
    committed = _present(checks)
    problems = {
        key: (check, "missing") for key, check in current.items() if not check["passed"]
    }
    for key in current.keys() - committed.keys():
        problems.setdefault(key, (current[key], "not attested"))
    for key in committed.keys() - current.keys():
        problems.setdefault(key, (committed[key], "no longer a member"))
    if problems:
        names = ", ".join(
            sorted(
                f"{member_label(check['path'])} ({why})"
                for check, why in problems.values()
            )
        )
        raise Refused(
            REFUSE_STALE_MEMBER,
            f"the inventory's membership changed: {names} -- re-attest, then migrate",
        )
