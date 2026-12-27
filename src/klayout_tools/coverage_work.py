"""The Phase 1 checked-work coverage block: its v1 schema constants, builder,
validation and classification (split out of ``coverage.py`` to keep that file
under its size ceiling, issues #5343 and #8802).

``inapplicable`` and ``skipped`` records may represent multiple units with
``count``. All work records may carry a non-empty ``missing`` list. This
module depends only on :mod:`klayout_tools._jsonnum` and the standard
library; :mod:`klayout_tools.coverage` re-exports every public name defined
here, so callers keep importing from ``klayout_tools.coverage`` unchanged.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from typing import Any, TypedDict

from ._jsonnum import is_int

COVERAGE_SCHEMA_VERSION = 1
REASON_NO_RELEVANT_CHECKS = "no_relevant_checks"


def work_id(domain: str, *parts: str | int | None) -> str:
    """Stable, unambiguous identities even when user names contain separators."""
    return domain + ":" + json.dumps(parts, separators=(",", ":"), ensure_ascii=True)


class _RequiredWorkRecord(TypedDict):
    id: str
    reason: str


class CoverageWorkRecord(_RequiredWorkRecord, total=False):
    count: int | float
    missing: list[str]


def coverage_work_count(record: Mapping[str, Any]) -> int:
    """Number of units represented by a validated work record."""
    return int(record.get("count", 1))


def _positive_count(value: Any) -> bool:
    # JSON Schema's integer type includes numbers such as 2.0.
    return (
        is_int(value) or isinstance(value, float) and value.is_integer()
    ) and value >= 1


def _identity_list_error(
    value: Any, *, records: bool, counted: bool = False
) -> str | None:
    if not isinstance(value, list):
        return "work must be an array"
    required = {"id", "reason"}
    allowed = required | ({"missing", "count"} if counted else {"missing"})
    identities: list[str] = []
    for item in value:
        if records:
            if not isinstance(item, dict) or not (required <= item.keys() <= allowed):
                return "work records require id and reason and disallow extra fields"
            if "count" in item and not _positive_count(item["count"]):
                return "work record count must be a positive integer"
            missing = item.get("missing")
            if "missing" in item and (
                not isinstance(missing, list)
                or not missing
                or not all(isinstance(m, str) and m.strip() for m in missing)
            ):
                return "work record missing must be a non-empty list of strings"
            reason = item["reason"]
            if not isinstance(reason, str) or not re.fullmatch(
                r"[a-z][a-z0-9_]*", reason
            ):
                return "work reason must be a nonempty stable code"
            item = item["id"]
        if not isinstance(item, str) or not item.strip():
            return "work identity must be a nonempty string"
        identities.append(item)
    if len(set(identities)) != len(identities):
        return "work identities must be unique"
    return None


def _work_lists_error(block: dict[str, Any]) -> str | None:
    identities: list[str] = []
    for field in ("checked", "skipped", "inapplicable", "unknown"):
        error = _identity_list_error(
            block.get(field),
            records=field != "checked",
            counted=field in {"skipped", "inapplicable"},
        )
        if error:
            return f"{field}: {error}"
        identities.extend(
            block[field] if field == "checked" else [r["id"] for r in block[field]]
        )
    if len(set(identities)) != len(identities):
        return "work identity occurs in more than one coverage category"
    return None


def build_nothing_checked(reasons: list[str]) -> dict[str, Any]:
    """The two convention keys, derived from ``reasons``.

    ``nothing_checked`` is exactly "at least one reason applies", so a
    producer can never emit the incoherent ``{"nothing_checked": true,
    "nothing_checked_reasons": []}`` (or its inverse) by hand. ``reasons`` is
    copied and left in the caller's order -- the codes are declared per verb
    and their order is the verb's own narrative, not something to re-sort.
    """
    return {
        "nothing_checked": bool(reasons),
        "nothing_checked_reasons": list(reasons),
    }


def coverage_validation_error(block: Any) -> str | None:
    """Validate a common v1 block, including consistency of derived fields."""
    if not isinstance(block, dict):
        return "coverage must be an object"
    version = block.get("schema_version")
    if type(version) is not int or version != COVERAGE_SCHEMA_VERSION:
        return "unsupported or missing coverage.schema_version"
    if type(block.get("known")) is not bool:
        return "coverage.known must be a boolean"
    error = _work_lists_error(block)
    if error:
        return error
    return _coverage_consistency_error(block)


def _coverage_consistency_error(block: dict[str, Any]) -> str | None:
    if block["known"] != (not block["unknown"]):
        return "known contradicts unknown work"
    zero = block["known"] and not block["checked"]
    if type(block.get("nothing_checked")) is not bool:
        return "nothing_checked must be a boolean"
    if block["nothing_checked"] != zero:
        return "nothing_checked contradicts checked/unknown work"
    reasons = block.get("nothing_checked_reasons")
    if not isinstance(reasons, list):
        return "nothing_checked_reasons: work must be an array"
    error = _identity_list_error(reasons, records=False)
    if error:
        return f"nothing_checked_reasons: {error}"
    if any(not re.fullmatch(r"[a-z][a-z0-9_]*", reason) for reason in reasons):
        return "nothing_checked_reasons must be stable reason codes"
    if bool(reasons) != zero:
        return "nothing_checked_reasons contradicts nothing_checked"
    return None


def build_check_coverage(
    *,
    checked: list[str],
    skipped: Sequence[Mapping[str, Any]] | None = None,
    inapplicable: Sequence[Mapping[str, Any]] | None = None,
    unknown: Sequence[Mapping[str, Any]] | None = None,
    nothing_checked_reasons: list[str] | None = None,
) -> dict[str, Any]:
    """Build one deterministic common block without aliasing producer data."""
    block: dict[str, Any] = {
        "schema_version": COVERAGE_SCHEMA_VERSION,
        "known": not bool(unknown),
        "checked": sorted(checked),
    }
    for key, values in (
        ("skipped", skipped),
        ("inapplicable", inapplicable),
        ("unknown", unknown),
    ):
        block[key] = sorted((dict(r) for r in values or []), key=lambda r: r["id"])
    zero = block["known"] and not checked
    reasons = nothing_checked_reasons or sorted(
        {r["reason"] for records in (skipped, inapplicable) for r in records or ()}
    )
    block.update(
        build_nothing_checked((reasons or [REASON_NO_RELEVANT_CHECKS]) if zero else [])
    )
    error = coverage_validation_error(block)
    if error:
        raise ValueError(f"invalid coverage: {error}")
    return block


def coverage_state(envelope: dict[str, Any]) -> str:
    """Classify validated checked-work coverage; never infer legacy fullness."""
    block = envelope.get("coverage")
    legacy = (
        "unknown"
        if envelope.get("engine") == "klayout"
        and isinstance(envelope.get("violations"), list)
        else "legacy"
    )
    if block is None:
        return legacy
    if not isinstance(block, dict):
        return "malformed"
    fields = {
        "schema_version",
        "known",
        "checked",
        "skipped",
        "inapplicable",
        "unknown",
    }
    if not fields.intersection(block):
        return "zero" if block.get("nothing_checked") is True else legacy
    if coverage_validation_error(block):
        return "malformed"
    if not block["known"]:
        return "unknown"
    if block["nothing_checked"]:
        return "zero"
    return "partial" if block["skipped"] else "full"
