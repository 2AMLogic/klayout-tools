"""Completion records and runner-time content hashes for deck unit reports,
and the resume key a record carries (``unit_input_key``)."""

from __future__ import annotations

import contextlib
import json
import os
import uuid
from collections.abc import Callable, Iterable
from typing import Any

from . import _provenance
from ._digest import normalize_sha256

#: Unit-relative stream artifact names -- written raw (binary), always,
#: success or failure.
DECK_STDOUT_FILENAME = "stdout.bin"
DECK_STDERR_FILENAME = "stderr.bin"

#: A deck reducer's own streams (issue #12336), published beside the engine's.
REDUCER_STDOUT_FILENAME = "reducer_stdout.bin"
REDUCER_STDERR_FILENAME = "reducer_stderr.bin"

#: Unit-relative completion record (issue #3957): written atomically after a
#: unit's streams and declared outputs are on disk, and consulted by
#: ``--resume`` to decide whether a valid result already exists.
UNIT_RECORD_FILENAME = "unit.json"

#: Bumped only when the record's own shape changes incompatibly; a record
#: carrying any other value is "not complete" (the unit re-runs).
UNIT_RECORD_VERSION = 1

#: Row and ``result`` field of the files the executing host supplied to a unit
#: (issue #12323): ``{"complete", "sha256"}``, ``null`` when unknown.
HOST_FILES_FIELD = "host_resolved_files"

#: Record field a ``batch`` client adds beside ``result``: the PDK stamp of
#: the worker that ran the unit (issue #11978). The runner never writes it.
WORKER_PDK_FIELD = "worker_pdk"


def _host_file_digest(path: str | None) -> str | None:
    """:func:`_provenance.sha256_file` for a file klt did not stage: ``None``
    also when it exists but cannot be read. The engine reports that file on
    the unit that loads it; raising here would end the whole run."""
    try:
        return _provenance.sha256_file(path)
    except OSError:
        return None


def unit_input_key(
    unit: dict[str, Any],
    *,
    staging_root: str,
    path_field: str = "staged",
    hash_host_resolved: bool = True,
    hash_file: Callable[[str], str | None] | None = None,
) -> dict[str, Any]:
    """The engine-independent part of a unit's resume key: the content
    hashes of its deck, declared inputs and staged include closure (by
    unit-relative name), its declared outputs, and its timeout. A seed the
    caller bakes into the deck is part of ``deck_sha256``. Resume checks
    the source paths. Execution hashes the copies staged in the unit directory
    before launch configuration or the engine can modify them. An attach
    supplies a cached ``hash_file`` for files shared across decks.

    ``hash_host_resolved`` (issue #10656) also keys ``host_resolved``: one
    ``{"target", "sha256"}`` per target the deck leaves to this host, in the
    unit's ``host_resolved`` order -- an ``.include``/``.lib`` file under the
    PDK root or behind ``$VAR`` is read in place, never staged, so nothing
    else in the key covers what it holds. The digest is of the file
    ``sim_deck_expand.host_target_path`` resolved for the target when the
    unit was planned (``unit["host_resolved_paths"]``; ``None`` where the
    target names none here, or a file that is missing or cannot be read).
    Only a unit that lists such a target gains the field, so a record written
    without it still matches every other unit. A worker-form unit (an
    off-host job's request document) carries no paths and gains none either.
    A lookup on a host that cannot vouch for those files passes ``False``: on
    ``batch`` they are the worker's (issue #10639)."""

    digest = hash_file or _provenance.sha256_file

    def hashes(refs: list[dict[str, Any]]) -> dict[str, str | None]:
        return {
            ref["name"]: digest(os.path.join(staging_root, ref[path_field]))
            for ref in refs
        }

    key: dict[str, Any] = {
        "engine": "ngspice",
        "deck": unit["deck"]["name"],
        "deck_sha256": hashes([unit["deck"]])[unit["deck"]["name"]],
        "inputs": hashes(unit["inputs"]),
        "includes": hashes(unit["includes"]),
        "outputs": sorted(unit.get("outputs", ())),
        "timeout_s": unit["timeout_s"],
    }
    if "reduce" in unit:  # the reducer's bytes are among ``inputs``
        key["reduce"] = unit["reduce"]
    paths = unit.get("host_resolved_paths") if hash_host_resolved else None
    if paths:
        key["host_resolved"] = [
            {"target": target, "sha256": _host_file_digest(path)}
            for target, path in zip(unit["host_resolved"], paths, strict=True)
        ]
    return key


def content_hashes(
    outputs: Iterable[str], record: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Project only completion-time evidence. Every declared output has a slot,
    including missing outputs. Version 1 records predating stream digests
    still carry output and closure hashes, and those predating the
    executing-host files do not know them. Without a record, all are unknown."""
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
        HOST_FILES_FIELD: _host_files(result.get(HOST_FILES_FIELD)),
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
    try:
        _replace_record(unit_dir, record)
    except (OSError, TypeError, ValueError) as exc:
        diagnostics.append(
            {
                "severity": "warning",
                "code": "unit_record_unwritten",
                "message": f"could not write {UNIT_RECORD_FILENAME} ({exc}) -- "
                "this unit cannot be skipped by --resume",
            }
        )


def _replace_record(unit_dir: str, record: dict[str, Any]) -> None:
    """Put ``record`` in place of ``<unit_dir>/unit.json`` whole or not at all."""
    final = os.path.join(unit_dir, UNIT_RECORD_FILENAME)
    temp = f"{final}.tmp-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    try:
        with open(temp, "w", encoding="utf-8") as handle:
            json.dump(record, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, final)
    finally:
        with contextlib.suppress(OSError):
            os.remove(temp)


def set_worker_pdk(unit_dir: str, stamp: dict[str, str] | None) -> None:
    """Make :data:`WORKER_PDK_FIELD` of the record under ``unit_dir`` be
    ``stamp``, ``None`` removing it. Best effort: a unit with no readable
    record, or one that cannot be rewritten, gets no stamp and so re-runs under
    a gated ``--resume``."""
    try:
        path = os.path.join(unit_dir, UNIT_RECORD_FILENAME)
        with open(path, encoding="utf-8") as handle:
            record = json.load(handle)
        if record.get(WORKER_PDK_FIELD) == stamp:
            return
        record.pop(WORKER_PDK_FIELD, None)
        if stamp:
            record[WORKER_PDK_FIELD] = stamp
        _replace_record(unit_dir, record)
    except (OSError, ValueError, TypeError, AttributeError):
        pass


def worker_pdk(unit_dir: str) -> Any:
    """The :data:`WORKER_PDK_FIELD` of the record under ``unit_dir``, unchecked;
    ``None`` when there is none to read."""
    try:
        path = os.path.join(unit_dir, UNIT_RECORD_FILENAME)
        with open(path, encoding="utf-8") as handle:
            return json.load(handle).get(WORKER_PDK_FIELD)
    except (OSError, ValueError, AttributeError):
        return None


def _valid_closure(hashes: Any) -> bool:
    """Only expose a recorded closure as a map of file names to nullable digests."""
    return isinstance(hashes, dict) and all(
        value is None or normalize_sha256(value) is not None
        for value in hashes.values()
    )


def _host_files(value: Any) -> dict[str, Any] | None:
    """A runner's :data:`HOST_FILES_FIELD` when it has the documented shape,
    else ``None``: nothing on the reporting host can supply it."""
    if not isinstance(value, dict):
        return None
    complete, digests = value.get("complete"), value.get("sha256")
    if not isinstance(complete, bool) or not _valid_closure(digests):
        return None
    return {"complete": complete, "sha256": digests}


def _streams_intact(result: dict[str, Any], unit_dir: str) -> bool:
    """Both engine streams are beside the record, and a started reducer's too,
    each matching its digest when one was recorded."""
    streams = [
        (DECK_STDOUT_FILENAME, result, "stdout_sha256"),
        (DECK_STDERR_FILENAME, result, "stderr_sha256"),
    ]
    reduced = result.get("reduce") or {}  # ordinary decks have no block
    for stream, name in (
        ("stdout", REDUCER_STDOUT_FILENAME),
        ("stderr", REDUCER_STDERR_FILENAME),
    ):
        if reduced.get(stream) is not None:  # else the reducer never started
            streams.append((name, reduced, f"{stream}_sha256"))
    for name, recorded, field in streams:
        path = os.path.join(unit_dir, name)
        if not os.path.isfile(path):
            return False
        if field in recorded and _provenance.sha256_file(path) != recorded[field]:
            return False
    return True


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
    streams exist and match their digests when recorded -- as do a started
    reducer's. Incomplete or inconsistent records are ineligible for resume and
    recovery."""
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
        if not _streams_intact(result, unit_dir):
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


#: The five hash fields of a deck report row, as :func:`content_hashes`
#: projects them.
CONTENT_HASH_FIELDS = (
    "output_sha256",
    "input_sha256",
    "include_sha256",
    "stdout_sha256",
    "stderr_sha256",
)

#: Unit diagnostic (``warning``, evidence only) of a row whose hash fields
#: are ``null`` because the runner reported none and no completion record
#: vouched for by the collected tree could supply them (issue #11902).
CONTENT_HASHES_UNAVAILABLE = "content_hashes_unavailable"


def fill_missing_row_hashes(
    report: dict[str, Any] | None,
    units: list[dict[str, Any]],
    *,
    collected_root: str,
) -> None:
    """Give every row of a collected ``report`` a :data:`HOST_FILES_FIELD`,
    ``None`` where the runner reported no well-formed one, and add the five
    hash fields to every row the worker gave without them: a runner that
    predates the content hashes
    (before ``0.10.11``) reports paths alone. ``collected_root`` is the fresh
    directory holding only what this job's collection downloaded -- never the
    reusable ``outdir``, where a unit tree an earlier run left (one that could
    not be removed) would verify against its own files. The row of a unit the
    request declares takes the digests of its
    ``<collected_root>/<id>/unit.json`` exactly as
    :func:`content_hashes` projects them when that record verifies as
    :func:`verified_unit_record` requires and its ``result`` agrees with the
    row on every other field both carry -- so a stream digest the record
    does not carry stays ``None``, and nothing is hashed here beyond what
    verifying the record reads. Any other such row gets ``None`` throughout
    plus one ``warning`` diagnostic saying so: the row is never silently
    unverified. A row that already carries ``output_sha256`` is left alone,
    and no unit's ``status`` changes. ``report=None`` (a pull that recovers a
    failed job's trees) has no rows to complete."""
    plans = {unit["id"]: unit for unit in units}
    for row in (report or {}).get("units", []):
        row[HOST_FILES_FIELD] = _host_files(row.get(HOST_FILES_FIELD))
        if "output_sha256" in row:
            continue
        names = [*row.get("outputs", ()), *row.get("missing_outputs", ())]
        unit = plans.get(row.get("id"))
        unit_dir = os.path.join(collected_root, unit["id"]) if unit else ""
        record = verified_unit_record(unit, unit_dir=unit_dir) if unit else None
        reason = None
        if unit is None:
            reason = "the request does not declare this unit"
        elif record is None:
            reason = (
                f"its {UNIT_RECORD_FILENAME} is missing from the collected tree"
                if not os.path.isfile(os.path.join(unit_dir, UNIT_RECORD_FILENAME))
                else f"its {UNIT_RECORD_FILENAME} does not verify against the "
                "collected tree"
            )
        else:
            differing = sorted(
                field
                for field in row.keys() & record["result"].keys()
                if field not in CONTENT_HASH_FIELDS
                and row[field] != record["result"][field]
            )
            if differing:
                record = None
                reason = (
                    f"its {UNIT_RECORD_FILENAME} disagrees with this row on "
                    f"{', '.join(differing)}"
                )
        if record is None:
            row.update(content_hashes(names))
            row.setdefault("diagnostics", []).append(
                {
                    "severity": "warning",
                    "code": CONTENT_HASHES_UNAVAILABLE,
                    "message": f"the runner reported no content hashes and {reason}: "
                    "output_sha256, input_sha256, include_sha256, stdout_sha256 and "
                    "stderr_sha256 are null in this row",
                }
            )
        else:
            row.update(content_hashes(names, record))
