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
* The host that loads an object reads its sidecar (:func:`capture_build`),
  once per run (:func:`reading_from`).
* A sidecar is never uploaded as it is. Staging writes a new one under the
  object's staged name (:func:`staged_manifest`, :func:`stage_manifests`)
  holding the documented fields, or only why the file was refused, so a
  worker finds it the same way.
* Only the documented fields reach a report, and a manifest that states a
  host-local absolute path is refused whole (``host_path``).
* A batch runner's report is untrusted input: :func:`reported_build` applies
  the same rules again to what it says.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import stat
from collections.abc import Iterator
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

from ._digest import normalize_sha256
from ._provenance import sha256_file

if TYPE_CHECKING:  # pragma: no cover - annotations only
    from .sim_staging import StagedFile, StagedModelAsset, _ModelRoot, _Stager

#: A manifest sits beside its object, under the object's name plus this.
MANIFEST_SUFFIX = ".build.json"

MANIFEST_SCHEMA_VERSION = 1

#: ``kind`` of a staged manifest in ``environment.staged_model_inputs``.
STAGED_KIND = "osdi_manifest"

#: Set in a staged manifest that stands in for a refused one: the reason.
_REFUSED_KEY = "klt_unavailable"

#: Sidecar path to what was read there (see :func:`_sidecar`).
Snapshot = dict[str, "bytes | str | None"]
_SNAPSHOT: ContextVar[Snapshot | None] = ContextVar("osdi_manifests", default=None)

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
    "staging_limit",  # no room to stage a copy with this entry's sidecar
)

_URL_RE = re.compile(r"\b[a-z][a-z0-9+.-]+://\S*", re.IGNORECASE)
_FILE_URL_RE = re.compile(r"\bfile:", re.IGNORECASE)
#: A rooted path wherever a flag or a sentence can start one, including glued
#: to a path option (``-I/usr/include``), also one forwarded to another tool
#: (``-Wl,-L/opt/lib``).
_HOST_PATH_RE = re.compile(
    r"""(?: ^ | [\s=,:;'"(\[{@|]
          | (?: ^ | [\s=,:;'"(\[{@|] )
            -(?: [A-Za-z] | isystem | isysroot | iframework | iquote | idirafter
               | imacros | include | iprefix | iwithprefix | iwithprefixbefore
               | rpath )
          | \+incdir\+ (?: [^\s+]* \+ )* )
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
    # A FIFO can block during open. Check the same descriptor we read.
    with open(
        path,
        "rb",
        opener=lambda name, flags: os.open(name, flags | getattr(os, "O_NONBLOCK", 0)),
    ) as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise _Refused("unreadable")
        raw = handle.read(_MAX_BYTES + 1)
    if len(raw) > _MAX_BYTES:
        raise _Refused("malformed")
    return raw


@contextlib.contextmanager
def reading_from(snapshot: Snapshot | None) -> Iterator[None]:
    """Read sidecars through ``snapshot``: each path once, so the report, the
    job's content identity and its upload all describe the same bytes."""
    token = _SNAPSHOT.set(snapshot)
    try:
        yield
    finally:
        _SNAPSHOT.reset(token)


def current_snapshot() -> Snapshot | None:
    """The snapshot in use, to carry to a thread that does not see it."""
    return _SNAPSHOT.get()


def loaded_path(object_path: str) -> str:
    """``object_path`` made absolute, still naming the file the OS opens.
    ``abspath`` drops ``dir/..`` as text, which names another place when ``dir``
    is a directory link. The final name is kept: a linked object has its own
    sidecar."""
    written = os.path.abspath(object_path)
    parent = os.path.realpath(os.path.dirname(object_path))
    if os.path.realpath(os.path.dirname(written)) == parent:
        return written
    return os.path.join(parent, os.path.basename(object_path))


def _sidecar(object_path: str) -> bytes | str | None:
    """The sidecar of the object at ``object_path``: its bytes, the reason it
    could not be read, or ``None`` when there is none."""
    path = loaded_path(object_path) + MANIFEST_SUFFIX
    snapshot = _SNAPSHOT.get()
    if snapshot is not None and path in snapshot:
        return snapshot[path]
    found: bytes | str | None
    try:
        found = _read_manifest(path)
    except FileNotFoundError:
        found = None
    except OSError:
        found = "unreadable"
    except _Refused as exc:
        found = exc.reason
    return found if snapshot is None else snapshot.setdefault(path, found)


def _projection(object_sha256: str | None, block: dict[str, Any]) -> str:
    """The sidecar staging writes for ``block``."""
    body = {k: v for k, v in block.items() if k != "status"}
    if block["status"] != "available":
        body = {_REFUSED_KEY: block["reason"]}
    body["schema_version"] = MANIFEST_SCHEMA_VERSION
    body["object_sha256"] = object_sha256
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _parsed(raw: bytes) -> dict[str, Any] | None:
    """The JSON object in ``raw``, or ``None``."""
    try:
        document = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        return None
    return document if isinstance(document, dict) else None


def _judged(found: bytes | str | None, object_sha256: str | None) -> dict[str, Any]:
    """The ``build`` block of what :func:`_sidecar` found, for the object
    whose digest is ``object_sha256``."""
    if found is None:
        return unavailable("no_manifest")
    if isinstance(found, str):
        return unavailable(found)
    document = _parsed(found)
    if document is None:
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
    if _REFUSED_KEY in document:
        reason = document[_REFUSED_KEY]
        return unavailable(reason if reason in REASONS else "malformed")
    block = _documented(document)
    # A worker must be able to read the staged copy of what is reported here.
    if len(_projection(object_sha256, block).encode("utf-8")) > _MAX_BYTES:
        return unavailable("malformed")
    return block


def capture_build(object_path: str, object_sha256: str | None) -> dict[str, Any]:
    """The ``build`` block for the object at ``object_path``, whose digest is
    ``object_sha256``, from the sidecar on this host."""
    return _judged(_sidecar(object_path), object_sha256)


def staged_manifest(object_path: str) -> tuple[str, str | None] | None:
    """What leaves this host for the object's sidecar, as ``(content,
    source_sha256)``, or ``None`` when there is no sidecar. ``content`` is
    written from the judged block, never copied from the file, which may be
    anything (or a link to anything). ``source_sha256`` is None when the file
    was not read."""
    found = _sidecar(object_path)
    if found is None:
        return None  # without hashing the object: there is nothing to bind
    object_sha256 = sha256_file(object_path)
    content = _projection(object_sha256, _judged(found, object_sha256))
    digest = hashlib.sha256(found).hexdigest() if isinstance(found, bytes) else None
    return content, digest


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


def split_by_sidecar(
    stager: _Stager, slots: list[tuple[_ModelRoot, str]]
) -> tuple[list[str], dict[str, tuple[str, str | None] | None]]:
    """The staged name of each OSDI preload slot (given as its root and the
    required copy of its file), and the sidecar to ship under each name.

    A worker reads the sidecar beside the staged name, so slots of one file
    with different sidecars need a copy each. Those copies are optional: they
    come out of what the required inputs, then their sidecars, leave of the
    staging limits. A copy that has to stay shared carries no slot's metadata.
    """
    from .sim_staging import MAX_STAGED_MODEL_BYTES, MAX_STAGED_MODEL_FILES
    from .sim_staging_directives import _MODE_BINARY

    sidecars = [staged_manifest(root.path) for root, _ in slots]
    manifests: dict[str, tuple[str, str | None] | None] = {}
    for (_, required), sidecar in zip(slots, sidecars, strict=True):
        manifests.setdefault(required, sidecar)
    files = MAX_STAGED_MODEL_FILES - stager.total_files
    room = MAX_STAGED_MODEL_BYTES - stager.total_bytes
    copies: dict[tuple[str, str | None], str] = {}
    for required, sidecar in manifests.items():
        copies[required, sidecar and sidecar[0]] = required
        if sidecar is not None:
            files -= 1
            room -= len(sidecar[0].encode("utf-8"))
    names: list[str] = []
    shared: dict[str, str] = {}  # required names that could not split, to a path
    for (root, required), sidecar in zip(slots, sidecars, strict=True):
        key = (required, sidecar and sidecar[0])
        if key not in copies:
            count = 1 if sidecar is None else 2
            size = os.path.getsize(root.path)
            size += 0 if sidecar is None else len(sidecar[0].encode("utf-8"))
            if count <= files and size <= room:
                files, room = files - count, room - size
                real = os.path.realpath(root.path)
                stager.name_by_key.pop((real, _MODE_BINARY), None)
                where = f"declared by {root.field}"
                copies[key] = stager.stage(
                    root.path, mode=_MODE_BINARY, field=root.field, where=where
                )
                manifests[copies[key]] = sidecar
            else:
                shared[required] = root.path
        names.append(copies.get(key, required))
    for name, path in shared.items():
        first = manifests[name]
        if first is not None:  # with no sidecar, the name stays without one
            record = _projection(sha256_file(path), unavailable("staging_limit"))
            manifests[name] = (record, first[1])
    return names, manifests


def stage_manifests(
    stager: _Stager,
    files: list[StagedFile],
    assets: list[StagedModelAsset],
    manifests: dict[str, tuple[str, str | None] | None],
) -> None:
    """Ship ``manifests`` (:func:`staged_manifest` by staged object name) as
    ``<staged name>.build.json``, appending to ``files`` and ``assets``, so
    metadata follows its object through a rename. One that does not fit the
    staging limits is left behind."""
    from .sim_staging import (
        MAX_STAGED_MODEL_BYTES,
        MAX_STAGED_MODEL_FILES,
        StagedFile,
        StagedModelAsset,
    )

    for asset in [a for a in assets if a.kind == "osdi"]:
        manifest = manifests.get(asset.name)
        name = asset.name + MANIFEST_SUFFIX
        if manifest is None or name in stager.used_names or len(name) > _MAX_NAME:
            continue
        content, source_sha256 = manifest
        data = content.encode("utf-8")
        if (
            stager.total_files >= MAX_STAGED_MODEL_FILES
            or stager.total_bytes + len(data) > MAX_STAGED_MODEL_BYTES
        ):
            continue
        source = asset.source_path + MANIFEST_SUFFIX
        stager.used_names.add(name)
        stager.total_files += 1
        stager.total_bytes += len(data)
        files.append(
            StagedFile(
                staged_name=name,
                label=f"model {name}",
                content=content,
                source_path=source,
            )
        )
        assets.append(
            StagedModelAsset(
                name=name,
                field=asset.field,
                kind=STAGED_KIND,
                source_path=source,
                sha256=hashlib.sha256(data).hexdigest(),
                rewritten=True,
                source_sha256=source_sha256,
            )
        )
