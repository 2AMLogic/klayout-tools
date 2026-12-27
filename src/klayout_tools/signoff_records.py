"""Merge-friendly attestation records for ``klt signoff --attest`` (issue #5945).

The classic attestation envelope rewrites aggregates on every change to any
covered file -- ``summary``/``check_count``/``passed_count``, the positional
``checks[]`` array, item 1's combined ``provenance.input.content_hash`` -- so
two PRs that touch *different* covered files still collide textually. **Record
format** (opt in with ``--attest ... --records FILE -o ENVELOPE``) splits the
committed evidence in two:

* a **records file** -- NDJSON, one line per covered member (blank lines
  between them), sorted by UTF-8 path bytes (pinned Git sources follow the
  local lines): ``{"path", "role", "sha256"}``; ``role`` is a sorted list
  when one member is attested under several (an item-9 dependency that is
  also a bench). The line carries its own hashing rule, so the grader can
  recompute the same digest: ``{"attest": "yaml", "select"?}`` binds the
  canonical parse of a YAML document (issue #5862) and ``{"attest":
  "presence"}`` binds existence alone (issue #5615) and pins nothing. A PR
  that edits the content of an existing member renews that member's line.
  Edits to distinct members merge when the membership and judgments stay fixed.
* the **judgment envelope** -- the ordinary ``generic`` envelope under
  ``"kind": "generic-records"`` (so an older grader refuses it), with the
  aggregates removed and every per-file ``present`` check moved to the
  records file. What remains (commands, pins, metric and citation checks) is
  keyed by a stable ``id`` and sorted by it. ``attestation.covered`` lists the
  members after glob expansion (a path string, or a Git locator object).
  The manifest pin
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
``attestation.record_format``. This module defines the format and locates
its file; the ``--check`` comparison is :mod:`.signoff_records_drift`. It
imports no producer and no grader.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping, Sequence
from typing import Any

from .env_provenance import find_repo_root
from .signoff_attest_binding import CHECK_IDENTITY_KEYS
from .signoff_base import RECORDS_ENVELOPE_KIND, AttestationError
from .signoff_git_source import git_scoped, member_label

#: ``attestation.record_format`` of an envelope whose per-file pins live in a
#: records file. Absent from every classic envelope.
RECORD_FORMAT = 2

#: Keys a records line may carry.
_LINE_KEYS = frozenset({"path", "role", "sha256", "attest", "select"})
_HEX = re.compile(r"[0-9a-f]{64}")
_COUNTS = re.compile(r": \d+/\d+ attestation checks")
#: The identity keys a judgment check is keyed by, after its kind and role.
_ID_KEYS = (*CHECK_IDENTITY_KEYS, "tool", "key")


# --------------------------------------------------------------------------- #
# Where the records file lives, and the binding that names it
# --------------------------------------------------------------------------- #


def envelope_kind(records_rel: str | None) -> str:
    """The ``kind`` of an envelope attested with (or without) a records file."""
    return "generic" if records_rel is None else RECORDS_ENVELOPE_KIND


def relative_path(records: str, root: str) -> str:
    """``records`` (a filesystem path) as a ``/``-separated path relative to
    the repository ``root``; refused (``ValueError``) for an empty name, the
    root itself, a symlink or a path outside it."""
    if os.path.islink(records):
        raise ValueError(
            f"records file '{records}' is a symlink -- write the real path "
            "so the envelope names the file that holds the lines"
        )
    rel = os.path.relpath(os.path.realpath(os.path.abspath(records)), root)
    rel = rel.replace(os.sep, "/")
    if not records or rel == ".":
        raise ValueError(f"records file '{records}' is not a file name")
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
    resolved against the inventory's repository; ``None`` for a classic one.
    A symlink or a path resolving outside it is refused by the producer's own
    :func:`requested_path` when ``--check`` re-attests."""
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
        # ``newline=""``: universal newlines would hide a bare-CR file.
        with open(path, encoding="utf-8", newline="") as handle:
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


def _id_value(value: Any) -> str:
    return str(value).replace("%", "%25").replace(":", "%3A")


def check_id(check: Mapping[str, Any]) -> str:
    """The stable id of one judgment check: its kind, its role, then a
    ``key=value`` field for whichever identity keys it carries -- the same
    keys a ``drift[]`` entry names a check by, so an id names exactly one
    entry across two PRs. ``%`` and ``:`` in a value are percent-encoded, so
    no value can pose as a field boundary."""
    parts = [_id_value(check.get("check")), _id_value(check.get("role"))]
    parts += [f"{key}={_id_value(check[key])}" for key in _ID_KEYS if key in check]
    return ":".join(parts)


def key_judgment_checks(checks: list[dict[str, Any]]) -> None:
    """Give every non-``present`` check of ``checks`` its ``id``, in place
    and first, so a committed entry reads as ``id`` then what it judged."""
    seen: set[str] = set()
    for check in checks:
        if check.get("check") == "present":
            continue
        judgment_id = check_id(check)
        if judgment_id in seen:
            raise AttestationError(f"duplicate judgment id '{judgment_id}'")
        seen.add(judgment_id)
        body = dict(check)
        body.pop("id", None)
        check.clear()
        check["id"] = judgment_id
        check.update(body)


# --------------------------------------------------------------------------- #
# Records lines
# --------------------------------------------------------------------------- #


def path_bytes(path: str) -> bytes | None:
    """The filesystem bytes of ``path`` -- a non-UTF-8 name keeps the bytes
    its surrogate escapes stand for -- or ``None`` for a string no file name
    decodes to."""
    try:
        return path.encode("utf-8", "surrogateescape")
    except UnicodeEncodeError:
        return None


def sort_key(line: Mapping[str, Any]) -> tuple[Any, ...]:
    """Local lines by UTF-8 path bytes, then pinned Git lines by locator --
    the order the classic item-1 input set binds its members in."""
    path = line["path"]
    if git_scoped(path):
        return (1, path["repo"], path["commit"], path["path"])
    return (0, path_bytes(path))


def member_line(check: Mapping[str, Any]) -> dict[str, Any]:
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


def line_roles(line: Mapping[str, Any]) -> list[str]:
    """The roles one records line attests its member under."""
    role = line["role"]
    return [role] if isinstance(role, str) else list(role)


def _merged_line(first: Mapping[str, Any], second: Mapping[str, Any]) -> dict[str, Any]:
    """One line for two checks of one member: both roles, under the rule that
    pins content -- a digest outranks presence-only (an item-9 document that a
    bench also depends on). Two content rules that disagree are refused."""
    pins = [line for line in (first, second) if line.get("attest") != "presence"]
    pins = pins or [first]
    if any({**line, "role": None} != {**pins[0], "role": None} for line in pins):
        raise AttestationError(
            f"two different record lines for {member_label(first['path'])}"
        )
    roles = sorted({*line_roles(first), *line_roles(second)})
    return {**pins[0], "role": roles[0] if len(roles) == 1 else roles}


def lines_from_checks(checks: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The record lines for the passing ``present`` checks in ``checks``,
    sorted: one line -- one digest -- per covered member, carrying every role
    it is checked under (:func:`_merged_line`). Content pins of one member
    that disagree are a producer bug (or a file that moved mid-run) and are
    refused with :class:`AttestationError`."""
    lines: dict[tuple[Any, ...], dict[str, Any]] = {}
    for check in checks:
        if check.get("check") != "present" or not check.get("passed"):
            continue
        line = member_line(check)
        key = sort_key(line)
        lines[key] = _merged_line(lines[key], line) if key in lines else line
    return [lines[key] for key in sorted(lines)]


def render_records(lines: Sequence[Mapping[str, Any]]) -> str:
    """The exact bytes of a records file: one compact, key-sorted JSON object
    per line (ASCII, so no path can break a line), sorted, with a blank line
    between neighbors -- git's line merge conflicts on adjacent changes, so
    the separator is what lets two PRs renew neighboring members."""
    return "\n".join(
        json.dumps(line, sort_keys=True, separators=(",", ":")) + "\n"
        for line in sorted(lines, key=sort_key)
    )


def _valid_local_path(value: Any) -> bool:
    if not isinstance(value, str) or not value or "\0" in value:
        return False
    if path_bytes(value) is None:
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
    mode = line.get("attest")
    if mode == "presence":
        return "sha256" not in line and "select" not in line
    digest = line.get("sha256")
    if not (isinstance(digest, str) and _HEX.fullmatch(digest)):
        return False
    if mode == "yaml":
        return "select" not in line or _valid_select(line["select"])
    return "attest" not in line and "select" not in line


def _valid_role(role: Any) -> bool:
    """A non-empty string, or -- only for two or more -- a sorted, repeat-free
    list of them."""
    if isinstance(role, list):
        if len(role) < 2 or not all(isinstance(r, str) and r for r in role):
            return False
        return role == sorted(set(role))
    return isinstance(role, str) and bool(role)


def _valid_line(line: Any) -> bool:
    if not isinstance(line, dict) or not set(line) <= _LINE_KEYS:
        return False
    path = line.get("path")
    if not _valid_role(line.get("role")):
        return False
    if not (_valid_local_path(path) or _valid_git_path(path)):
        return False
    return _valid_rule(line)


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
        if not _valid_line(line) or sort_key(line) in seen:
            return None
        seen.add(sort_key(line))
        lines.append(line)
    return lines


def overlap_problem(
    result: Mapping[str, Any], records_file: str, output: str
) -> str | None:
    """Why writing a live record-format ``result`` would destroy something it
    attests, else ``None``: the records file and ``--output`` must be two
    files, neither of them the inventory or a file a check read -- by any
    spelling, symlink or hard link."""
    real = os.path.realpath(os.path.abspath(records_file))
    root = real[: -len(result["records"]["path"])]
    inputs = [result["source"]]
    for check in result["attestation"]["checks"]:
        owners = check.get("resolved_from", {}).values()  # item-9 pin owners
        inputs += [check.get("path"), *(owner["from"] for owner in owners)]
    destinations = (("--records", records_file), ("--output", output))
    for flag, destination in destinations:
        for name in inputs:
            if isinstance(name, str) and _same_file(destination, root + name):
                return (
                    f"{flag} '{destination}' is the attested input '{name}' -- "
                    "writing it would destroy what was just attested; name "
                    "another file"
                )
    if _same_file(records_file, output):
        return f"--records and --output name the same file ('{records_file}')"
    return None


def _same_file(first: str, second: str) -> bool:
    if os.path.realpath(first) == os.path.realpath(second):
        return True
    try:
        return os.path.samefile(first, second)
    except (OSError, ValueError):
        return False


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
                key=lambda check: check["id"],
            )
            # Structured, not labels: a local name can spell a Git locator.
            block["covered"] = [line["path"] for line in lines_from_checks(value)]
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


def declared_records(envelope: Mapping[str, Any]) -> str | None:
    """The repo-relative records path a record-format ``envelope`` names,
    ``None`` for a classic one -- the one format check ``--check`` and the
    manifest grader share. ``ValueError`` (with the reason) for anything in
    between: an unread ``record_format``, a record-format envelope naming no
    records file or also declaring a ``paths`` set, or a records-format key
    on an envelope that declares no format."""
    attestation = envelope.get("attestation")
    attestation = attestation if isinstance(attestation, Mapping) else {}
    provenance = envelope.get("provenance")
    block = provenance.get("input") if isinstance(provenance, Mapping) else None
    block = block if isinstance(block, Mapping) else {}
    records_kind = envelope.get("kind") == RECORDS_ENVELOPE_KIND
    if "record_format" not in attestation:
        if records_kind or "records" in block or "covered" in attestation:
            raise ValueError("carries records-format keys but no record_format")
        return None
    declared = attestation["record_format"]
    if type(declared) is not int or declared != RECORD_FORMAT:
        raise ValueError(
            f"declares record_format {declared!r}; this build reads "
            f"{RECORD_FORMAT} -- upgrade klt or check the path"
        )
    if not records_kind:
        raise ValueError(
            f'declares record_format without "kind": "{RECORDS_ENVELOPE_KIND}"'
        )
    ref = block.get("records")
    ref = ref if isinstance(ref, Mapping) else {}
    value = ref.get("path")
    if not isinstance(value, str) or not value or ref.get("scope") != "repo":
        raise ValueError(
            "names no records file (provenance.input.records) -- check the path"
        )
    if not _valid_local_path(value):
        raise ValueError(
            f"names a records file {value!r} that is not a canonical "
            "repository-relative path -- check the path"
        )
    if "paths" in block:
        raise ValueError("declares both a paths set and a records file")
    return value


def committed_records_ref(
    committed: Mapping[str, Any], committed_path: str
) -> str | None:
    """:func:`declared_records` of the committed envelope at
    ``committed_path``, refusing with :class:`AttestationError`."""
    try:
        return declared_records(committed)
    except ValueError as exc:
        raise AttestationError(f"committed envelope '{committed_path}' {exc}") from exc
