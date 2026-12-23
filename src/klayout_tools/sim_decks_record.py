"""Completion records and runner-time content hashes for deck unit reports."""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import Iterable
from typing import Any

from . import _provenance
from ._digest import normalize_sha256

#: Unit-relative stream artifact names -- written raw (binary), always,
#: success or failure.
DECK_STDOUT_FILENAME = "stdout.bin"
DECK_STDERR_FILENAME = "stderr.bin"

#: Unit-relative completion record (issue #3957): written atomically after a
#: unit's streams and declared outputs are on disk, and consulted by
#: ``--resume`` to decide whether a valid result already exists.
UNIT_RECORD_FILENAME = "unit.json"

#: Bumped only when the record's own shape changes incompatibly; a record
#: carrying any other value is "not complete" (the unit re-runs).
UNIT_RECORD_VERSION = 1


def content_hashes(
    outputs: Iterable[str], record: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Project only completion-time evidence. Every declared output has a slot,
    including missing outputs. Version 1 records predating stream digests
    still carry output and closure hashes. Without a record, all are unknown."""
    record = record or {}
    hashes = record.get("output_sha256", {})
    key = record.get("key", {})
    result = record.get("result", {})
    return {
        "output_sha256": {name: hashes.get(name) for name in outputs},
        "input_sha256": key.get("inputs"),
        "include_sha256": key.get("includes"),
        "stdout_sha256": result.get("stdout_sha256"),
        "stderr_sha256": result.get("stderr_sha256"),
    }


def write_unit_record(
    unit_dir: str,
    *,
    key: dict[str, Any],
    result: dict[str, Any],
    diagnostics: list[dict[str, str]],
) -> None:
    """Write ``<unit_dir>/unit.json`` atomically (temp file + ``os.replace``,
    the discipline ``sim._Checkpoint._flush_locked`` uses), so an interrupted
    run leaves either no record or a whole one. A write failure costs only
    the unit's resumability: it is a warning diagnostic, never a failed
    unit."""
    record = {
        "record_version": UNIT_RECORD_VERSION,
        "key": key,
        "output_sha256": {
            relative: _provenance.sha256_file(os.path.join(unit_dir, relative))
            for relative in result["outputs"]
        },
        "result": result,
    }
    result.update(content_hashes(key["outputs"], record))
    final = os.path.join(unit_dir, UNIT_RECORD_FILENAME)
    temp = f"{final}.tmp-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    try:
        with open(temp, "w", encoding="utf-8") as handle:
            json.dump(record, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, final)
    except (OSError, TypeError, ValueError) as exc:
        diagnostics.append(
            {
                "severity": "warning",
                "code": "unit_record_unwritten",
                "message": f"could not write {UNIT_RECORD_FILENAME} ({exc}) -- "
                "this unit cannot be skipped by --resume",
            }
        )
        try:
            os.remove(temp)
        except OSError:
            pass


def _valid_closure(hashes: Any) -> bool:
    """Only expose a recorded closure as a map of file names to nullable digests."""
    return isinstance(hashes, dict) and all(
        value is None or normalize_sha256(value) is not None
        for value in hashes.values()
    )


def verified_unit_record(
    unit: dict[str, Any],
    *,
    unit_dir: str,
    statuses: tuple[str, ...] = ("pass", "error", "timeout"),
) -> dict[str, Any] | None:
    """``<unit_dir>/unit.json`` when it is verifiably this ``unit``'s complete
    record, else ``None``. Complete means the record parses, is this record
    version, names ``unit["id"]``, recorded one of ``statuses``, and still
    agrees with the tree beside it: the recorded hashes cover exactly the
    reported ``outputs``, those and ``missing_outputs`` partition the unit's
    declared outputs, every hashed output is there with its hash, and both
    streams exist and match their digests when recorded. Incomplete or
    inconsistent records are ineligible for resume and recovery."""
    try:
        with open(
            os.path.join(unit_dir, UNIT_RECORD_FILENAME), encoding="utf-8"
        ) as handle:
            record = json.load(handle)
        result = record["result"]
        hashes = record["output_sha256"]
        if (
            record["record_version"] != UNIT_RECORD_VERSION
            or not all(
                _valid_closure(record["key"][field]) for field in ("inputs", "includes")
            )
            or result["id"] != unit["id"]
            or result["status"] not in statuses
            or sorted(hashes) != sorted(result["outputs"])
            or sorted([*result["outputs"], *result["missing_outputs"]])
            != sorted(unit.get("outputs", ()))
        ):
            return None
        for relative, digest in hashes.items():
            if (
                digest is None
                or _provenance.sha256_file(os.path.join(unit_dir, relative)) != digest
            ):
                return None
        for stream, field in (
            (DECK_STDOUT_FILENAME, "stdout_sha256"),
            (DECK_STDERR_FILENAME, "stderr_sha256"),
        ):
            path = os.path.join(unit_dir, stream)
            if not os.path.isfile(path):
                return None
            if field in result and _provenance.sha256_file(path) != result[field]:
                return None
        fields = content_hashes(unit.get("outputs", ()), record)
        if any(
            name in result and result[name] != value for name, value in fields.items()
        ):
            return None
        result.update(fields)
        return record
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
