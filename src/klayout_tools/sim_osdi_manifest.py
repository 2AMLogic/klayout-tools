"""Build manifests for compiled OSDI objects (issue #12279).

An ``.osdi`` digest says which binary ran, not which Verilog-A sources and
compiler settings produced it. A producer or installer can state that in a
sidecar, ``<object>.build.json`` (``docs/cli/sim.md``, "OSDI build
manifests"), and every report entry that names an object then carries a
``build`` block: ``{"status": "available", ...}`` or
``{"status": "unavailable", "reason": ...}``. The metadata is optional
evidence, so nothing here fails a run.

* The manifest names the object's own SHA-256. A sidecar left behind by a
  rebuild is ``digest_mismatch``, never attributed to the new bytes.
* The host that loads an object reads its sidecar (:func:`capture_build`).
  Staging ships the sidecar under the object's staged name
  (:func:`stage_manifests`), so a worker finds it the same way.
* Only the documented fields reach a report, and a manifest that states a
  host-local absolute path is refused whole (``host_path``).
* A batch runner's report is untrusted input: :func:`reported_build` applies
  the same rules again to what it says.
"""

from __future__ import annotations

import json
import os
import re
import stat
from typing import TYPE_CHECKING, Any

from ._digest import normalize_sha256, sha256_file_required

if TYPE_CHECKING:  # pragma: no cover - annotations only
    from .sim_staging import StagedFile, StagedModelAsset, _Stager

#: A manifest sits beside its object, under the object's name plus this.
MANIFEST_SUFFIX = ".build.json"

MANIFEST_SCHEMA_VERSION = 1

#: ``kind`` of a staged manifest in ``environment.staged_model_inputs``.
STAGED_KIND = "osdi_manifest"

_MAX_BYTES = 64 * 1024
_MAX_TEXT = 512
_MAX_ITEMS = 256
_MAX_NAME = 255

#: Every ``build.reason``.
REASONS = (
    "no_manifest",  # no sidecar beside the object
    "unreadable",  # not a regular file, or the read failed
    "malformed",  # not the documented JSON shape or over a bound
    "unsupported_schema",  # a schema_version this klt does not read
    "digest_mismatch",  # written for other bytes
    "host_path",  # states a host-local absolute path
    "object_unhashed",  # the object has no digest to bind to
    "not_reported",  # the batch runner reported no build block
    "not_established",  # no runner digest to attach a build block to
    "shards_disagree",  # see environment.remote.fleet[]
)

_URL_RE = re.compile(r"\b[a-z][a-z0-9+.-]+://\S*", re.IGNORECASE)
_FILE_URL_RE = re.compile(r"\bfile:", re.IGNORECASE)
#: A rooted path wherever a flag or a sentence can start one, including glued
#: to an include option (``-I/usr/include``, ``-isystem/usr/include``).
_HOST_PATH_RE = re.compile(
    r"""(?: ^ | [\s=,:;'"(\[{@|] | (?:^|\s)-(?:[A-Za-z]|isystem|iquote|idirafter) )
        (?: / \S | ~ [\w.-]* [\\/] | \\ [\\\w] | [A-Za-z] : [\\/] )""",
    re.VERBOSE,
)


class _Refused(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def unavailable(reason: str) -> dict[str, Any]:
    """The ``build`` block of an object whose metadata is unknown."""
    return {"status": "unavailable", "reason": reason}


def _text(value: Any) -> str | None:
    """A manifest string, ``None`` meaning unknown."""
    if value is None:
        return None
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > _MAX_TEXT
        or not value.isprintable()
    ):
        raise _Refused("malformed")
    if _FILE_URL_RE.search(value) or _HOST_PATH_RE.search(_URL_RE.sub("", value)):
        raise _Refused("host_path")
    return value


def _items(value: Any) -> list[Any] | None:
    if value is None:
        return None
    if not isinstance(value, list) or len(value) > _MAX_ITEMS:
        raise _Refused("malformed")
    return value


def _members(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise _Refused("malformed")
    return value


def _input(value: Any) -> dict[str, str | None]:
    entry = _members(value)
    name = _text(entry.get("name"))
    digest = normalize_sha256(entry.get("sha256"))
    if name is None or (digest is None and entry.get("sha256") is not None):
        raise _Refused("malformed")
    return {"name": name, "sha256": digest}


def _documented(document: dict[str, Any]) -> dict[str, Any]:
    """The ``available`` block: the documented fields and nothing else, every
    key present, ``None`` where the producer did not say."""
    try:
        source = _members(document.get("source"))
        inputs = _items(source.get("inputs"))
        compiler = _members(document.get("compiler"))
        flags = _items(document.get("flags"))
        if flags is not None and None in flags:
            raise _Refused("malformed")
        return {
            "status": "available",
            "source": {
                "revision": _text(source.get("revision")),
                "inputs": None if inputs is None else [_input(i) for i in inputs],
            },
            "compiler": {
                key: _text(compiler.get(key)) for key in ("name", "version", "build_id")
            },
            "target": _text(document.get("target")),
            "flags": None if flags is None else [_text(flag) for flag in flags],
            "pdk_bundle": _text(document.get("pdk_bundle")),
        }
    except _Refused as exc:
        return unavailable(exc.reason)


def _read_manifest(path: str) -> bytes:
    # Stat first: opening a FIFO would block the run.
    if not stat.S_ISREG(os.stat(path).st_mode):
        raise _Refused("unreadable")
    with open(path, "rb") as handle:
        raw = handle.read(_MAX_BYTES + 1)
    if len(raw) > _MAX_BYTES:
        raise _Refused("malformed")
    return raw


def capture_build(object_path: str, object_sha256: str | None) -> dict[str, Any]:
    """The ``build`` block for the object at ``object_path``, whose digest is
    ``object_sha256``, from the sidecar on this host."""
    try:
        raw = _read_manifest(object_path + MANIFEST_SUFFIX)
        document = json.loads(raw.decode("utf-8"))
    except FileNotFoundError:
        return unavailable("no_manifest")
    except OSError:
        return unavailable("unreadable")
    except _Refused as exc:
        return unavailable(exc.reason)
    except (ValueError, RecursionError):
        return unavailable("malformed")
    if not isinstance(document, dict):
        return unavailable("malformed")
    version = document.get("schema_version")
    if type(version) is not int or version != MANIFEST_SCHEMA_VERSION:
        return unavailable("unsupported_schema")
    bound_to = normalize_sha256(document.get("object_sha256"))
    if bound_to is None:
        return unavailable("malformed")
    if object_sha256 is None:
        return unavailable("object_unhashed")
    if bound_to != object_sha256:
        return unavailable("digest_mismatch")
    return _documented(document)


def reported_build(raw: Any, object_sha256: str | None) -> dict[str, Any]:
    """A batch runner's ``build`` block, re-validated. An older runner reports
    none (``not_reported``)."""
    if raw is None:
        return unavailable("not_reported")
    if not isinstance(raw, dict):
        return unavailable("malformed")
    status = raw.get("status")
    if status == "unavailable":
        reason = raw.get("reason")
        return unavailable(reason if reason in REASONS else "malformed")
    if status != "available":
        return unavailable("malformed")
    if object_sha256 is None:
        return unavailable("object_unhashed")
    return _documented(raw)


def _objects(shard: list[Any]) -> list[Any]:
    return [
        {k: v for k, v in e.items() if k != "build"} if isinstance(e, dict) else e
        for e in shard
    ]


def agreed_preload(shards: list[list[Any]]) -> list[Any] | None:
    """The preload array every shard agrees on by object (name and digest), or
    ``None``. Shards that loaded the same object but describe its build
    differently keep the digest; only that slot's ``build`` is unavailable."""
    first = shards[0]
    if any(_objects(shard) != _objects(first) for shard in shards):
        return None
    agreed = []
    for index, entry in enumerate(first):
        if isinstance(entry, dict) and any(
            shard[index].get("build") != entry.get("build") for shard in shards
        ):
            entry = {**entry, "build": unavailable("shards_disagree")}
        agreed.append(entry)
    return agreed


def joined_build(
    sha256: str | None, index: Any, lifted: list[Any] | None
) -> dict[str, Any]:
    """The runner's ``build`` block for the declared entry at ``index``.
    ``sha256`` is the digest already joined onto that entry: without one the
    slot cannot be attributed, so neither can its metadata."""
    if sha256 is None or lifted is None:
        return unavailable("not_established")
    return lifted[index].get("build") or unavailable("not_reported")


def stage_manifests(
    stager: _Stager, files: list[StagedFile], assets: list[StagedModelAsset]
) -> None:
    """Ship each staged object's sidecar as ``<staged name>.build.json``,
    appending to ``files`` and ``assets``, so metadata follows its object
    through a rename. The bytes go unchanged: the worker judges them. A
    sidecar that does not fit the staging limits is left behind."""
    from .sim_staging import (
        MAX_STAGED_MODEL_BYTES,
        MAX_STAGED_MODEL_FILES,
        StagedFile,
        StagedModelAsset,
    )

    for asset in [a for a in assets if a.kind == "osdi"]:
        source = asset.source_path + MANIFEST_SUFFIX
        name = asset.name + MANIFEST_SUFFIX
        if name in stager.used_names or len(name) > _MAX_NAME:
            continue
        try:
            size = len(_read_manifest(source))
            digest = sha256_file_required(source)
        except (OSError, _Refused):
            continue
        if (
            stager.total_files >= MAX_STAGED_MODEL_FILES
            or stager.total_bytes + size > MAX_STAGED_MODEL_BYTES
        ):
            continue
        stager.used_names.add(name)
        stager.total_files += 1
        stager.total_bytes += size
        files.append(
            StagedFile(
                staged_name=name,
                label=f"model {name}",
                local_path=source,
                source_path=source,
            )
        )
        assets.append(
            StagedModelAsset(
                name=name,
                field=asset.field,
                kind=STAGED_KIND,
                source_path=source,
                sha256=digest,
                rewritten=False,
                source_sha256=digest,
            )
        )
