"""Merge-friendly attestation records for ``klt signoff --attest`` (issue #5945).

The classic attestation envelope rewrites aggregates on every change to any
covered file -- ``summary``/``check_count``/``passed_count``, the positional
``checks[]`` array, item 1's combined ``provenance.input.content_hash`` -- so
two PRs that touch *different* covered files still collide textually. **Record
format** (opt in with ``--attest ... --records FILE -o ENVELOPE``) splits the
committed evidence in two:

* a **records file** -- NDJSON, one line per covered member, sorted by UTF-8
  path bytes (pinned Git sources follow the local lines): ``{"path",
  "role", "sha256"}``. The line carries its own hashing rule, so the grader
  can recompute the same digest: ``{"attest": "yaml", "select"?}`` binds the
  canonical parse of a YAML document (issue #5862) and ``{"attest":
  "presence"}`` binds existence alone (issue #5615) and pins nothing. A PR
  that changes a covered file changes exactly that file's line, so PRs on
  disjoint (non-adjacent) files merge with plain ``git merge``.
* the **judgment envelope** -- the ordinary ``generic`` envelope with the
  aggregates removed and every per-file ``present`` check moved to the
  records file. What remains (commands, pins, metric and citation checks) is
  keyed by a stable ``id`` and sorted by it, so entries two PRs each add
  occupy their own hunks. ``attestation.covered`` lists the members attested
  (paths only, so it moves only with the inventory), the manifest pin
  ``provenance.input.content_hash`` is the inventory's own hash, and
  ``provenance.input.records`` names the records file.

Counts and the summary are recomputed by every ``--attest``/``--check`` run,
never committed. The gate is unchanged: a covered file whose line was not
renewed fails ``--check`` (a changed, missing or extra line is drift) and, in
the manifest grader, makes the citation stale
(:func:`klayout_tools.signoff_input_set.fold_records` re-hashes each line as
the classic envelope's checks are re-hashed, and refuses a records file that
does not cover exactly ``attestation.covered``). The classic envelope is
untouched: ``--check`` reads the format off the committed envelope's own
``attestation.record_format``. This module reads and writes the format and
locates its file; it imports no producer and no grader.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping, Sequence
from typing import Any

from .env_provenance import find_repo_root
from .signoff_attest_drift import check_identity
from .signoff_base import AttestationError
from .signoff_git_source import git_scoped, member_label

#: ``attestation.record_format`` of an envelope whose per-file pins live in a
#: records file. Absent from every classic envelope.
RECORD_FORMAT = 2

#: Keys a records line may carry, and the per-line fields ``--check`` compares.
_LINE_KEYS = frozenset({"path", "role", "sha256", "attest", "select"})
_LINE_FIELDS = ("sha256", "role", "attest", "select")
_ATTEST_MODES = ("presence", "yaml")
_HEX = re.compile(r"[0-9a-f]{64}")
_COUNTS = re.compile(r": \d+/\d+ attestation checks")
#: The identity keys a judgment check is keyed by, after its kind and role.
_ID_KEYS = (
    "path",
    "target",
    "name",
    "testbench",
    "row",
    "corner",
    "metric",
    "tool",
    "key",
)


# --------------------------------------------------------------------------- #
# Where the records file lives, and the binding that names it
# --------------------------------------------------------------------------- #


def relative_path(records: str, root: str) -> str:
    """``records`` (a filesystem path) as a ``/``-separated path relative to
    the repository ``root``; refused (``ValueError``) for a symlink or a path
    outside it."""
    if os.path.islink(records):
        raise ValueError(
            f"records file '{records}' is a symlink -- write the real path "
            "so the envelope names the file that holds the lines"
        )
    rel = os.path.relpath(os.path.realpath(os.path.abspath(records)), root)
    rel = rel.replace(os.sep, "/")
    if rel == ".." or rel.startswith("../"):
        raise ValueError(f"records file '{records}' is outside the repository")
    return rel


def requested_path(
    records: str | None, root: str, inventory_path: str, inventory_rel: str
) -> str | None:
    """The repository-relative path of a requested ``--records`` file
    (``None`` without the flag); :class:`AttestationError` for a symlink, a
    path outside the repository, or the inventory itself."""
    if records is None:
        return None
    try:
        rel = relative_path(records, root)
    except ValueError as exc:
        raise AttestationError(f"{exc} (inventory '{inventory_path}')") from exc
    if rel == inventory_rel:
        raise AttestationError(
            f"--records must name a different file than the inventory "
            f"'{inventory_path}'"
        )
    return rel


def committed_file(records_rel: str | None, inventory_path: str) -> str | None:
    """The filesystem path of the records file a committed envelope names,
    resolved against the inventory's repository; ``None`` for a classic one."""
    if records_rel is None:
        return None
    root = find_repo_root(os.path.dirname(os.path.realpath(inventory_path)))
    return os.path.join(root, records_rel) if root else None


def read_text(path: str | None) -> str | None:
    """A committed records file's text, or ``None`` when it cannot be read
    (``--check`` reports that as drift, never as a match)."""
    if path is None:
        return None
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read()
    except (OSError, UnicodeDecodeError):
        return None


def input_binding(
    inventory_rel: str, inventory_hash: str, records_rel: str
) -> dict[str, Any]:
    """``provenance.input`` of a record-format envelope: the pin is the
    inventory's own hash, so an edit to a covered file moves none of it."""
    return {
        "path": {"path": inventory_rel, "scope": "repo"},
        "content_hash": inventory_hash,
        "records": {"path": records_rel, "scope": "repo"},
    }


def attach_lines(envelope: dict[str, Any], records_rel: str) -> None:
    """Add a live result's ``records`` block: the repo-relative records path
    and the per-member lines to write there."""
    envelope["records"] = {
        "path": records_rel,
        "lines": lines_from_checks(envelope["attestation"]["checks"]),
    }


# --------------------------------------------------------------------------- #
# The judgment checks: a stable id each
# --------------------------------------------------------------------------- #


def check_id(check: Mapping[str, Any]) -> str:
    """The stable id of one judgment check: its kind, its role, then whichever
    identity keys it carries -- the same keys a ``drift[]`` entry names a
    check by, so an id names exactly one entry across two PRs."""
    parts = [str(check.get("check")), str(check.get("role"))]
    parts += [str(check[key]) for key in _ID_KEYS if key in check]
    return ":".join(parts)


def key_judgment_checks(checks: list[dict[str, Any]]) -> None:
    """Give every non-``present`` check of ``checks`` its ``id``, in place
    and first, so a committed entry reads as ``id`` then what it judged."""
    for check in checks:
        if check.get("check") != "present":
            body = dict(check)
            check.clear()
            check["id"] = check_id(body)
            check.update(body)


def _check_order(check: Mapping[str, Any]) -> tuple[bytes, str]:
    return (
        str(check.get("id", "")).encode("utf-8"),
        json.dumps(check, sort_keys=True, default=str),
    )


# --------------------------------------------------------------------------- #
# Records lines
# --------------------------------------------------------------------------- #


def _sort_key(line: Mapping[str, Any]) -> tuple[Any, ...]:
    """Local lines by UTF-8 path bytes, then pinned Git lines by locator --
    the order the classic item-1 input set binds its members in."""
    path = line["path"]
    if git_scoped(path):
        return (1, path["repo"], path["commit"], path["path"])
    return (0, path.encode("utf-8"))


def _member_line(check: Mapping[str, Any]) -> dict[str, Any]:
    path = check["path"]
    line: dict[str, Any] = {
        "path": dict(path) if git_scoped(path) else path,
        "role": check["role"],
    }
    mode = check.get("attest")
    if mode == "presence":
        line["attest"] = "presence"
        return line
    if mode == "yaml":
        line["attest"] = "yaml"
        if check.get("select") is not None:
            line["select"] = check["select"]
    line["sha256"] = str(check["content_hash"]).removeprefix("sha256:")
    return line


def lines_from_checks(checks: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The record lines for the passing ``present`` checks in ``checks``,
    sorted: one line per covered member. Two checks of one member (a
    dependency two benches declare) agree by construction; two different
    lines for one member are a producer bug and raise ``ValueError``."""
    lines: dict[tuple[Any, ...], dict[str, Any]] = {}
    for check in checks:
        if check.get("check") != "present" or not check.get("passed"):
            continue
        line = _member_line(check)
        key = _sort_key(line)
        if key in lines and lines[key] != line:
            raise ValueError(
                f"two different record lines for {member_label(line['path'])}"
            )
        lines.setdefault(key, line)
    return [lines[key] for key in sorted(lines)]


def render_records(lines: Sequence[Mapping[str, Any]]) -> str:
    """The exact bytes of a records file: one compact, key-sorted JSON object
    per line (ASCII, so no path can break a line), sorted, newline each."""
    return "".join(
        json.dumps(line, sort_keys=True, separators=(",", ":")) + "\n"
        for line in sorted(lines, key=_sort_key)
    )


def _valid_local_path(value: Any) -> bool:
    if not isinstance(value, str) or not value or "\0" in value:
        return False
    return not value.startswith("/") and not any(
        part in ("", ".", "..") for part in value.split("/")
    )


def _valid_git_path(value: Any) -> bool:
    keys = ("scope", "repo", "commit", "path")
    return (
        isinstance(value, Mapping)
        and set(value) == set(keys)
        and value["scope"] == "git"
        and all(isinstance(value[key], str) and value[key] for key in keys[1:])
    )


def _valid_select(select: Any) -> bool:
    return isinstance(select, str) and bool(select)


def _valid_rule(line: Mapping[str, Any]) -> bool:
    """A presence line pins nothing (no digest, no select); a yaml line may
    name a ``select``; every other line is a raw-byte digest and names
    neither."""
    mode, select, digest = line.get("attest"), line.get("select"), line.get("sha256")
    if mode == "presence":
        return digest is None and select is None
    if not (isinstance(digest, str) and _HEX.fullmatch(digest)):
        return False
    if mode == "yaml":
        return select is None or _valid_select(select)
    return mode is None and select is None


def _valid_line(line: Any) -> bool:
    if not isinstance(line, dict) or not set(line) <= _LINE_KEYS:
        return False
    path, role = line.get("path"), line.get("role")
    if not (isinstance(role, str) and role):
        return False
    if not (_valid_local_path(path) or _valid_git_path(path)):
        return False
    return line.get("attest") in (None, *_ATTEST_MODES) and _valid_rule(line)


def parse_records(text: str) -> list[dict[str, Any]] | None:
    """The lines of a records file, or ``None`` when it is malformed: a
    non-object or ill-typed line, an unknown key, a non-hex digest, a
    ``select`` outside a yaml line, or a member listed twice. Blank lines are
    ignored. Closed like the inventory: an unknown key is a typo, never
    intent."""
    lines: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    for raw in text.splitlines():
        if not raw.strip():
            continue
        try:
            line = json.loads(raw)
        except (ValueError, RecursionError):
            return None
        if not _valid_line(line) or _sort_key(line) in seen:
            return None
        seen.add(_sort_key(line))
        lines.append(line)
    return lines


def write_records(lines: Sequence[Mapping[str, Any]], output: str) -> bool:
    """Write the records file **only if its bytes would change**; return
    whether it was written (unchanged inputs leave a committed file alone)."""
    rendered = render_records(lines).encode("utf-8")
    try:
        with open(output, "rb") as handle:
            if handle.read() == rendered:
                return False
    except OSError:
        pass
    os.makedirs(os.path.dirname(os.path.abspath(output)), exist_ok=True)
    with open(output, "wb") as handle:
        handle.write(rendered)
    return True


# --------------------------------------------------------------------------- #
# The committed judgment envelope
# --------------------------------------------------------------------------- #


def _judgment_block(attestation: Mapping[str, Any]) -> dict[str, Any]:
    """``attestation`` without the counts, its ``present`` checks gone (their
    pins are records lines) and the rest sorted by ``id``; classic key order
    otherwise, ``description`` last."""
    block: dict[str, Any] = {}
    for key, value in attestation.items():
        if key == "checks":
            block["checks"] = sorted(
                (check for check in value if check.get("check") != "present"),
                key=_check_order,
            )
            block["covered"] = [
                member_label(line["path"]) for line in lines_from_checks(value)
            ]
        elif key not in ("check_count", "passed_count", "description"):
            block[key] = value
    if "description" in attestation:
        block["description"] = attestation["description"]
    return block


def committed_view(result: Mapping[str, Any]) -> dict[str, Any]:
    """What is committed of a live record-format result: the envelope without
    the live-only keys and the counts, every per-file ``present`` check moved
    to the records file, and a summary that states no count."""
    view = {
        key: value
        for key, value in result.items()
        if key not in ("skipped_checks", "records")
    }
    view["attestation"] = _judgment_block(result["attestation"])
    view["summary"] = _COUNTS.sub(": attestation checks", result["summary"])
    return view


def committed_records_ref(
    committed: Mapping[str, Any], committed_path: str
) -> str | None:
    """The repo-relative records path the committed envelope at
    ``committed_path`` names, ``None`` for a classic envelope.
    :class:`AttestationError` for a record format this build does not read,
    or a record-format envelope naming no records file."""
    attestation = committed.get("attestation")
    if not isinstance(attestation, Mapping) or "record_format" not in attestation:
        return None
    declared = attestation["record_format"]
    if declared != RECORD_FORMAT:
        raise AttestationError(
            f"committed envelope '{committed_path}' declares record_format "
            f"{declared!r}; this build reads {RECORD_FORMAT} -- upgrade klt or "
            "check the path"
        )
    provenance = committed.get("provenance")
    input_block = provenance.get("input") if isinstance(provenance, Mapping) else None
    ref = input_block.get("records") if isinstance(input_block, Mapping) else None
    value = ref.get("path") if isinstance(ref, Mapping) else None
    if not isinstance(value, str) or not value:
        raise AttestationError(
            f"committed envelope '{committed_path}' names no records file "
            "(provenance.input.records) -- check the path"
        )
    return value


# --------------------------------------------------------------------------- #
# --check: the records file against a fresh attestation
# --------------------------------------------------------------------------- #


def _file_drift(records_rel: str, committed: str) -> dict[str, Any]:
    return {
        "field": f"records.{records_rel}",
        "committed": committed,
        "fresh": "sorted, compact, one line per covered member",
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
    old = {_sort_key(line): line for line in committed}
    new = {_sort_key(line): line for line in fresh_lines}
    identities = {
        _sort_key(_member_line(check)): check_identity(check)
        for check in fresh["attestation"]["checks"]
        if check.get("check") == "present" and check.get("passed")
    }
    drift = []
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
    if not drift and committed_text.replace("\r\n", "\n") != render_records(committed):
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
    ``fresh`` result) and settle ``status`` on them."""
    drift = diff_records(read_text(records_file), fresh, records_rel)
    result["drift"].extend(drift)
    if drift:
        result["status"] = "drifted"
