"""The ``citation.artifact_binding`` attestation record (issue #2844), out of
``signoff.py`` for its size-ratchet ceiling like the other ``signoff_attest_*``
siblings. Issue #5571: item 2's stream producer records the declared-checks
inventory's schema version nested under ``attestation.inventory`` while items
1/8/9/10 write the flat ``attestation.inventory_schema_version`` key, so the
disclosure resolves flat-if-present, else nested: an already-committed
envelope in either shape discloses the same fact with no re-attest. A
malformed nested block yields ``null`` rather than raising. Disclosure only
-- never graded."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def attestation_record(attestation: Mapping[str, Any]) -> dict[str, Any]:
    """The ``binding["attestation"]`` block: which producer attested, which
    inventory schema version it declared, and how many checks backed the
    status. A claimant's scope disclosure is copied verbatim when present.
    In record format (issue #5945) the envelope commits no counts (they are
    ``null`` here) and says so through ``record_format``."""
    record = {
        "producer": attestation["producer"],
        "inventory_schema_version": inventory_schema_version(attestation),
        "check_count": attestation.get("check_count"),
        "passed_count": attestation.get("passed_count"),
    }
    if "record_format" in attestation:
        record["record_format"] = attestation["record_format"]
    description = scope_description(attestation)
    if description is not None:
        record["description"] = description
    return record


def scope_description(attestation: Mapping[str, Any]) -> str | None:
    """The claimant's ``attestation.description`` when it is a non-empty
    (after trimming) string, else ``None``. The one rule every echo site
    (the artifact-binding record and item 8's disclosure block) applies."""
    description = attestation.get("description")
    if isinstance(description, str) and description.strip():
        return description
    return None


def inventory_schema_version(attestation: Mapping[str, Any]) -> Any:
    """The flat ``inventory_schema_version`` key wins; else item 2's nested
    ``inventory.schema_version``; ``None`` when neither records a version."""
    flat = attestation.get("inventory_schema_version")
    if flat is not None:
        return flat
    inventory = attestation.get("inventory")
    if isinstance(inventory, Mapping):
        return inventory.get("schema_version")
    return None


#: Keys beyond ``role`` (and the check's own ``check`` kind, which
#: :func:`check_identity` emits first) that identify one
#: ``attestation.checks[]`` entry, in the order a ``drift[].check`` object
#: lists them: ``path`` for a ``present`` file check, ``target``/``name``/
#: ``testbench`` for a ``command`` or ``recorded_hash`` check, ``row`` for an
#: item-8 citation check, and ``corner`` + ``metric`` for an item-8 metric
#: check (there is one check per corner x metric, so the corner alone would
#: not name it). A check kind carrying none of them -- item 9's
#: ``pdk``/``tools`` pins, a top-level ``cold_start`` covering every bench --
#: is identified by its ``role`` plus its ``check`` kind alone.
CHECK_IDENTITY_KEYS = (
    "path",
    "target",
    "name",
    "testbench",
    "row",
    "corner",
    "metric",
)


def check_identity(check: Mapping[str, Any]) -> dict[str, Any]:
    """The identity of one ``attestation.checks[]`` entry: its ``role``,
    then the check's own kind -- its ``check`` value (``present``,
    ``command``, ``stream_readable``, ...), when the check carries one --
    followed by whichever of :data:`CHECK_IDENTITY_KEYS` the check carries,
    in that order. The kind comes before the per-instance keys so checks of
    one ``role`` that carry no other identity key (the three ``layout``
    stream checks, item 8's ``report`` present check) still get pairwise
    distinct identities, and so the ``--format text`` label reads
    ``[role kind identity...]``."""
    identity: dict[str, Any] = {"role": check["role"]}
    if "check" in check:
        identity["check"] = check["check"]
    identity.update((key, check[key]) for key in CHECK_IDENTITY_KEYS if key in check)
    return identity
