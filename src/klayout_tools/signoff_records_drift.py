"""``--check`` for the record format (issue #5945): the committed records file
against a fresh attestation, line by line. The format itself is
:mod:`.signoff_records`."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .signoff_attest_binding import check_identity
from .signoff_git_source import member_label
from .signoff_records import (
    member_line,
    parse_records,
    read_text,
    records_owner,
    render_records,
    sort_key,
)
from .signoff_records_index import untracked

#: The per-line fields ``--check`` compares.
_LINE_FIELDS = ("sha256", "role", "attest", "select")


def _file_drift(records_rel: str, committed: str) -> dict[str, Any]:
    return {
        "field": f"records.{records_rel}",
        "committed": committed,
        "fresh": "sorted, compact, one line per covered member",
    }


def _index_drift(records_rel: str) -> dict[str, Any]:
    """The entry for a records file the git index does not track (issue
    #11578): the grader drops it before reading, so this gate must not pass
    it either."""
    return {
        "field": f"records.{records_rel}",
        "committed": "untracked",
        "fresh": "tracked by the git index",
    }


def _line_drift(field: str, before: Any, after: Any, identity: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {"field": field, "committed": before, "fresh": after}
    if identity is not None:
        entry["check"] = identity
    return entry


def _line_diffs(
    label: str,
    before: Mapping[str, Any] | None,
    after: Mapping[str, Any] | None,
    identity: Any,
) -> list[dict[str, Any]]:
    """Drift entries for one member: a line only one side has is one entry
    naming the member; a line both have is one entry per field that differs."""
    if before is None or after is None:
        return [_line_drift(f"records.{label}", before, after, identity)]
    return [
        _line_drift(
            f"records.{label}.{field}", before.get(field), after.get(field), identity
        )
        for field in _LINE_FIELDS
        if before.get(field) != after.get(field)
    ]


def diff_records(
    committed_text: str | None, fresh: Mapping[str, Any], records_rel: str
) -> list[dict[str, Any]]:
    """``--check`` drift entries for the records file ``fresh`` (a live
    record-format result) is the renewal of: one per changed, missing
    (committed but no longer covered) or extra (covered but not recorded)
    line, shaped like the envelope's own ``drift[]`` entries and naming the
    member through ``check``; an absent, unreadable, malformed or empty file,
    or one written non-canonically, is one entry of its own."""
    if committed_text is None:
        return [_file_drift(records_rel, "missing")]
    committed = parse_records(committed_text)
    if not committed:
        return [_file_drift(records_rel, "malformed" if committed is None else "empty")]
    fresh_lines: list[dict[str, Any]] = fresh["records"]["lines"]
    old = {sort_key(line): line for line in committed}
    new = {sort_key(line): line for line in fresh_lines}
    identities = {
        sort_key(member_line(check)): check_identity(check)
        for check in fresh["attestation"]["checks"]
        if check.get("check") == "present" and check.get("passed")
    }
    drift = []
    owner = records_owner(committed_text)
    if owner != fresh["source"]:
        field = f"records.{records_rel}.inventory"
        drift.append(_line_drift(field, owner, fresh["source"], None))
    for key in sorted(old.keys() | new.keys()):
        before, after = old.get(key), new.get(key)
        source = after if after is not None else before
        if source is None:  # pragma: no cover - every compared member is on a side
            continue
        drift.extend(
            _line_diffs(
                member_label(source["path"]), before, after, identities.get(key)
            )
        )
    canonical = render_records(committed, str(owner))
    if not drift and committed_text.replace("\r\n", "\n") != canonical:
        drift.append(_file_drift(records_rel, "non-canonical bytes"))
    return drift


def add_records_drift(
    result: dict[str, Any],
    fresh: Mapping[str, Any],
    records_file: str | None,
    records_rel: str,
) -> None:
    """Extend a record-format ``--check`` result, in place, with its records
    file's ``drift[]`` entries (:func:`diff_records` against the live
    ``fresh`` result) and settle ``status`` on them. A records file the git
    index does not track is one entry of its own, first (issue #11578): the
    manifest grader refuses that file, so ``match`` here would disagree."""
    drift = diff_records(read_text(records_file), fresh, records_rel)
    if untracked(records_file):
        drift.insert(0, _index_drift(records_rel))
    result["drift"].extend(drift)
    if drift:
        result["status"] = "drifted"
