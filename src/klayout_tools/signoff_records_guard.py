"""Destination checks for classic and record-format attestation writers."""

from __future__ import annotations

import gzip
import json
import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ._jsongz import GZIP_MAGIC, READ_ERRORS
from .signoff_base import AttestationError
from .signoff_input_set import uses_record_format
from .signoff_records import parse_records, records_owner

#: The line git opens a conflict with, at any ``conflict-marker-size``.
_CONFLICT_OPENING = re.compile(r"(<+) ")


def file_uses_record_format(path: str | os.PathLike[str]) -> bool:
    """Recognize the destination like a committed envelope, including gzip.
    Absent or unparseable content can be replaced. If the file cannot be
    read, its format is unknown and a classic writer must stop."""
    try:
        data = Path(path).read_bytes()
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise AttestationError(f"could not read --output '{path}': {exc}") from exc
    try:
        if data.startswith(GZIP_MAGIC):
            data = gzip.decompress(data)
        envelope = json.loads(data)
    except READ_ERRORS + (ValueError, RecursionError):
        return False
    return isinstance(envelope, dict) and uses_record_format(envelope)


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


def ownership_problem(
    records_file: str, inventory: str, *, conflicted: bool = False
) -> str | None:
    """Why replacing ``records_file`` would take another audit's pins, or
    destroy a file that is no records file, else ``None``. An absent or empty
    file is free to take. ``conflicted`` (``--resolve``, issue #5946: the
    path is unmerged and both branches' copies are this audit's) also frees
    git's conflict rendering of them, which may open with a marker instead of
    the owner line."""
    if not os.path.isfile(records_file):
        return None
    with open(records_file, encoding="utf-8", errors="replace") as handle:
        text = handle.read()
    owner = records_owner(text)
    if not text.strip() or owner == inventory:
        return None
    if owner is None and conflicted and _own_conflict(text, inventory):
        return None
    if owner is None:
        return (
            f"--records '{records_file}' exists and is not a records file -- "
            "name another file, or delete it first"
        )
    return (
        f"--records '{records_file}' holds the pins of the audit of '{owner}', "
        f"not '{inventory}' -- name another file (after renaming an inventory, "
        "delete its old records file)"
    )


def _own_conflict(text: str, inventory: str) -> bool:
    """Whether ``text`` is a conflict between copies of ``inventory``'s own
    records: it opens with a marker, and every line that is not a marker of
    that width (in any ``merge.conflictStyle``) is this audit's owner line
    (at least one is) or a pin line."""
    lines = [line for line in text.splitlines() if line.strip()]
    opening = _CONFLICT_OPENING.match(lines[0]) if lines else None
    if opening is None:
        return False
    width = len(opening.group(1))
    marker = re.compile(rf"(<{{{width}}}|\|{{{width}}}|={{{width}}}|>{{{width}}})( |$)")
    body = [line for line in lines if not marker.match(line)]
    header = json.dumps({"inventory": inventory})
    return any(records_owner(line) == inventory for line in body) and all(
        records_owner(line) == inventory
        or parse_records(f"{header}\n{line}") is not None
        for line in body
    )
