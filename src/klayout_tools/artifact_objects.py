"""Client for the fleet artifact store: ``put``, ``get`` and ``delete``
(issue #4063).

Large evidence (sim outputs, signoff campaign bytes) does not belong in git:
a repo commits a small **manifest** that names each object by its sha256, and
the bytes live in an object store reached only through an *artifact broker*.
This module is the storing/fetching/deleting side of ``klt artifact``; the
verify side -- broker client, presigned-URL handling, manifest validation
and verification -- lives in :mod:`.artifact_verify`, a stdlib-only module
that also runs standalone so chip repos can vendor it (issue #5958). This
module imports the shared broker machinery from there and adds everything
``put``/``get``/``delete`` need around it; the upload of one object to a
presigned URL, with its retry on a refused URL, is :mod:`.artifact_put`.
``klt artifact put|get|verify|delete`` (:mod:`.cli.artifact_cmd`) is a thin
adapter over them.

Broker wire contract (the broker is not part of this repo):

- ``POST <broker>/v1/{put,get,stat,delete}`` with a JSON body ``{"kind", "repo",
  "sha256", "size"}`` (``size`` for put only). The broker identifies the
  caller by its network identity, so the client sends **no credential** and
  holds none.
- A success answer is ``{"key", "exists", "url"?, "method"?, "headers"?,
  "expires_at"?, "size"?}``. ``put`` of an object that already exists answers
  ``exists: true`` with no URL -- objects are immutable and named by their
  digest, so that is success. ``get`` answers a presigned GET URL (or a 404).
  ``stat`` answers ``{exists, size}``. ``delete`` takes the ``stat`` body and
  answers any 200 JSON object; the broker owns authorization and retention.
- A refusal is ``{"error", "message"}`` with a 4xx/5xx status, surfaced
  verbatim as :class:`ArtifactError` code ``broker_refused`` -- except a
  route-level 404/405/501 on ``delete`` (no ``/v1/delete``), re-raised as
  ``unsupported_operation``. HTTP 429 is
  retried with bounded backoff (honoring ``Retry-After``); when the retries run
  out it is code ``broker_rate_limited`` instead. There is no
  local fallback and no direct object-store path (no cloud SDK, no cloud
  credential).

Two invariants hold everywhere in this module (as in :mod:`.artifact_verify`):

1. **A presigned URL is a bearer credential for five minutes.** It is held in
   memory, handed to :mod:`http.client` in-process, and never logged,
   printed, put in an exception message, written to a manifest or passed in
   argv. :class:`Presigned` keeps it out of its ``repr``.
2. **Bytes are trusted only after re-hashing.** A fetch is streamed to a
   temporary file beside the destination and moved into place only when the
   recomputed sha256 matches both the digest that was asked for (the
   manifest's) and the digest the broker's object key names.

``put`` writes the manifest documented in ``docs/cli/artifact.md#manifest``.
Each ``artifact:<key>`` URI records the broker's key verbatim.
Manifest validation and verification live in :mod:`.artifact_verify`.
"""

from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import re
import subprocess
import tempfile
from typing import IO, Any

from . import build_identity
from .artifact_put import upload
from .artifact_verify import (
    _CHUNK,
    _SHA256_RE,
    CLIENT_KINDS,
    MANIFEST_SCHEMA_VERSION,
    ArtifactError,
    BrokerClient,
    FetchTarget,
    _check_key,
    _integrity_problem,
    check_repo,
    key_digest,
    load_manifest,
    repo_from_key,
    uri_for_key,
    uri_key,
)

# Re-exported (`X as X`) because importers reach them through this module:
# `cli/artifact_cmd.py` calls `store.verify_manifest`/`store.resolve_broker`,
# `cli/parser.py` and the test suite read `ENV_BROKER`, the rate-limit
# ceilings and the manifest validators off `store`.
from .artifact_verify import ENTRY_OPTIONAL_FIELDS as ENTRY_OPTIONAL_FIELDS
from .artifact_verify import ENTRY_REQUIRED_FIELDS as ENTRY_REQUIRED_FIELDS
from .artifact_verify import ENV_BROKER as ENV_BROKER
from .artifact_verify import KINDS as KINDS
from .artifact_verify import PRODUCER_FIELDS as PRODUCER_FIELDS
from .artifact_verify import RATE_LIMIT_ATTEMPTS as RATE_LIMIT_ATTEMPTS
from .artifact_verify import RATE_LIMIT_MAX_SLEEP_S as RATE_LIMIT_MAX_SLEEP_S
from .artifact_verify import RATE_LIMIT_TOTAL_WAIT_S as RATE_LIMIT_TOTAL_WAIT_S
from .artifact_verify import URI_SCHEME as URI_SCHEME
from .artifact_verify import Presigned as Presigned
from .artifact_verify import entry_problems as entry_problems
from .artifact_verify import progress_to_stderr as progress_to_stderr
from .artifact_verify import resolve_broker as resolve_broker
from .artifact_verify import target_for_entry as target_for_entry
from .artifact_verify import verify_manifest as verify_manifest

#: Environment variable naming the ``owner/name`` repo objects are stored under.
ENV_REPO = "KLT_ARTIFACT_REPO"

#: The store's single-PUT ceiling (5 GiB); larger objects need multipart,
#: which the broker does not mint.
MAX_PUT_SIZE = 5 << 30

_REMOTE_RE = re.compile(r"[:/]([A-Za-z0-9._-]+)/([A-Za-z0-9._-]+?)(?:\.git)?/?$")


def hash_file(path: str) -> tuple[str, int]:
    """``(sha256 lowercase hex, size)`` of ``path``, streamed."""
    hasher = hashlib.sha256()
    size = 0
    try:
        with open(path, "rb") as handle:
            while chunk := handle.read(_CHUNK):
                hasher.update(chunk)
                size += len(chunk)
    except OSError as exc:
        raise ArtifactError(
            f"cannot read {path}: {exc.strerror}", "unreadable_input"
        ) from None
    return hasher.hexdigest(), size


# --------------------------------------------------------------------------
# Configuration: repo, producer
# --------------------------------------------------------------------------


def _git(cwd: str | None, *args: str) -> str | None:
    try:
        completed = subprocess.run(
            ["git", *args], cwd=cwd, capture_output=True, text=True, timeout=30
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    out = completed.stdout.strip()
    return out if completed.returncode == 0 and out else None


def resolve_repo(explicit: str | None, cwd: str | None = None) -> str:
    """``--repo``, else ``$KLT_ARTIFACT_REPO``, else the git ``origin`` remote."""
    repo = explicit or os.environ.get(ENV_REPO)
    if not repo:
        remote = _git(cwd, "remote", "get-url", "origin")
        match = _REMOTE_RE.search(remote or "")
        if match is None:
            raise ArtifactError(
                "cannot tell which repo to store under: pass --repo or set "
                f"${ENV_REPO}",
                "repo_unconfigured",
            )
        repo = f"{match.group(1)}/{match.group(2)}"
    return check_repo(repo)


def target_for_uri(uri: str, repo: str | None) -> FetchTarget:
    """Fetch target for an ``artifact:<key>`` REF, the form a manifest entry's
    ``uri`` takes. The digest, and the repo of an ``evidence/<owner>__<name>/``
    key, come from the key; ``repo`` is only the fallback for any other shape.
    A URI carries no size, so ``size`` stays unset: the fetch is still re-hashed
    against the digest and checked against the key."""
    key = uri_key(uri)
    sha256 = key_digest(key)
    if not _SHA256_RE.match(sha256):
        raise ArtifactError(
            f"uri {uri!r} key does not end in a sha256 (64 lowercase hex digits)",
            "invalid_manifest",
        )
    in_key = repo_from_key(key)
    return FetchTarget(
        kind="evidence",
        repo=check_repo(in_key) if in_key else resolve_repo(repo),
        sha256=sha256,
        key=key,
    )


def producer_block(
    repo: str,
    *,
    tool: str | None = None,
    version: str | None = None,
    commit: str | None = None,
    cwd: str | None = None,
) -> dict[str, Any]:
    """The entry's ``producer``: tool and version (default this ``klt``),
    ``loom.repo`` and the git commit of ``cwd``'s checkout."""
    return {
        "tool": tool or "klt",
        "version": version or build_identity.build_version(),
        "loom.repo": repo,
        "commit": commit or _git(cwd, "rev-parse", "HEAD"),
    }


def default_name(path: str) -> str:
    """The entry's ``name``: the path relative to its git checkout, else the
    bare file name -- never an absolute (host-identifying) path."""
    absolute = os.path.realpath(path)
    top = _git(os.path.dirname(absolute), "rev-parse", "--show-toplevel")
    if top is not None:
        rel = os.path.relpath(absolute, os.path.realpath(top))
        if not rel.startswith(".."):
            return rel.replace(os.sep, "/")
    return os.path.basename(absolute)


def build_entry(
    *,
    sha256: str,
    size: int,
    kind: str,
    producer: dict[str, Any],
    uri: str,
    name: str | None = None,
    media_type: str | None = None,
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "sha256": sha256,
        "size": size,
        "kind": kind,
        "producer": producer,
        "uri": uri,
    }
    if name:
        entry["name"] = name
    if media_type:
        entry["media_type"] = media_type
    return entry


# --------------------------------------------------------------------------
# Manifest
# --------------------------------------------------------------------------


def add_entries(
    path: str, entries: list[dict[str, Any]], *, keep_existing: bool = False
) -> dict[str, Any]:
    """Merge ``entries`` into the manifest at ``path`` (created if absent,
    rewritten atomically) and return them as written, plus counts: ``appended``,
    or ``restamped`` when one replaces the entry of its ``sha256`` and ``name``
    under another producer. ``keep_existing`` leaves such an entry as it is."""
    if os.path.exists(path):
        manifest = load_manifest(path)
    else:
        manifest = {"schema_version": MANIFEST_SCHEMA_VERSION, "entries": []}
    current: list[dict[str, Any]] = manifest["entries"]
    where: dict[tuple[str, str | None], int] = {}
    for index, existing in enumerate(current):
        where.setdefault((existing["sha256"], existing.get("name")), index)
    merged: dict[str, Any] = {"entries": [], "appended": 0, "restamped": 0}
    for new in entries:
        index = where.setdefault((new["sha256"], new.get("name")), len(current))
        if index == len(current):
            current.append(new)
            merged["appended"] += 1
        elif not keep_existing:
            merged["restamped"] += current[index]["producer"] != new["producer"]
            current[index] = new
        merged["entries"].append(current[index])
    directory = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix=".manifest-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            json.dump(manifest, handle, indent=2)
            handle.write("\n")
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return merged


def select_entry(
    manifest: dict[str, Any], selector: str | None, path: str
) -> dict[str, Any]:
    """The one entry ``selector`` names (a sha256 or a ``name``); with no
    selector the manifest must hold exactly one entry."""
    entries: list[dict[str, Any]] = manifest["entries"]
    if selector is None:
        matches = entries
    else:
        matches = [e for e in entries if selector in (e["sha256"], e.get("name"))]
        matches = list({e["sha256"]: e for e in matches}.values())
    if len(matches) != 1:
        what = "no entry" if not matches else f"{len(matches)} entries"
        target = f"matching {selector!r}" if selector else "(pass PATH#<sha256|name>)"
        raise ArtifactError(f"manifest {path} has {what} {target}", "entry_not_found")
    return matches[0]


# --------------------------------------------------------------------------
# Operations
# --------------------------------------------------------------------------


def put_file(
    client: BrokerClient,
    path: str,
    *,
    repo: str,
    producer: dict[str, Any],
    kind: str = "evidence",
    name: str | None = None,
    media_type: str | None = None,
) -> dict[str, Any]:
    """Store ``path`` and return ``{"entry", "key", "uploaded"}``.

    An object the store already holds is not re-sent (``uploaded: false``)
    and is still a success. A 403 on the first wire PUT triggers one fresh
    presign (:mod:`.artifact_put`)."""
    if kind not in CLIENT_KINDS:
        raise ArtifactError(
            f"klt artifact stores kind evidence only, not {kind!r}", "bad_kind"
        )
    sha256, size = hash_file(path)
    if size < 1 or size > MAX_PUT_SIZE:
        raise ArtifactError(
            f"{path} is {size} bytes; the store takes 1 to {MAX_PUT_SIZE}", "bad_size"
        )
    name = name if name is not None else default_name(path)
    answer = client.presign("put", kind, repo, sha256, size)
    _check_key(answer.key, sha256)
    uri = uri_for_key(answer.key)
    uploaded = upload(
        client,
        answer,
        path,
        kind=kind,
        repo=repo,
        sha256=sha256,
        size=size,
        name=name,
    )
    if media_type is None:
        media_type = mimetypes.guess_type(path)[0]
    entry = build_entry(
        sha256=sha256,
        size=size,
        kind=kind,
        producer=producer,
        uri=uri,
        name=name,
        media_type=media_type,
    )
    return {"entry": entry, "key": answer.key, "uploaded": uploaded}


def fetch_to(
    client: BrokerClient, target: FetchTarget, output: IO[bytes] | str
) -> dict[str, Any]:
    """Fetch ``target`` and deliver it to ``output`` (a path or a binary
    stream) **only** once its recomputed sha256 matches the requested digest
    and the key's. The bytes land in a temporary file first; a mismatch
    deletes it and raises, so nothing unverified is ever written out."""
    directory = (
        os.path.dirname(os.path.abspath(output)) if isinstance(output, str) else None
    )
    if directory is not None:
        os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".klt-artifact-", suffix=".part", dir=directory)
    try:
        with os.fdopen(fd, "wb") as handle:
            observed = client.fetch_into(target, handle.write)
        problem = _integrity_problem(target, observed)
        if problem is not None:
            raise ArtifactError(
                f"refusing to write {target.sha256}: fetched bytes fail "
                f"{problem.replace('_', ' ')} "
                f"(got sha256 {observed['sha256']}, {observed['size']} bytes)",
                problem,
                {
                    "expected_sha256": target.sha256,
                    "observed_sha256": observed["sha256"],
                },
            )
        if isinstance(output, str):
            os.replace(tmp, output)
        else:
            with open(tmp, "rb") as handle:
                while chunk := handle.read(_CHUNK):
                    output.write(chunk)
            output.flush()
        return observed
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def referenced_digests(keep_manifests: list[str]) -> dict[str, str]:
    """sha256 -> the first ``--keep`` manifest path that names it."""
    referenced: dict[str, str] = {}
    for path in keep_manifests:
        for entry in load_manifest(path)["entries"]:
            referenced.setdefault(entry["sha256"], path)
    return referenced


UNIMPLEMENTED_DELETE_STATUSES = (404, 405, 501)


def _delete_failure(exc: ArtifactError, objects: list[dict[str, Any]]) -> ArtifactError:
    """Keep the broker details and identify any deletes confirmed before the refusal."""
    code, message = exc.code, str(exc)
    status = exc.details.get("broker_status")
    if code == "broker_refused" and status in UNIMPLEMENTED_DELETE_STATUSES:
        code = "unsupported_operation"
        message = (
            "the artifact broker does not implement the delete op for this object "
            f"(HTTP {status}: {exc.details.get('broker_error')}: "
            f"{exc.details.get('broker_message')})"
        )
    deleted = [row["sha256"] for row in objects if row["status"] == "deleted"]
    if deleted:
        message += "; previously deleted: " + ", ".join(deleted)
    elif code == "unsupported_operation":
        message += "; nothing was deleted"
    return ArtifactError(message, code, dict(exc.details))


def delete_objects(
    client: BrokerClient,
    targets: list[FetchTarget],
    *,
    keep_manifests: list[str],
    yes: bool,
    force_referenced: bool = False,
) -> dict[str, Any]:
    """Delete the named objects through the broker's ``delete`` op.

    Without ``yes`` only ``stat`` is called (a dry run). Before any deletion,
    each supplied key must match the broker's stat. A target referenced by a
    keep manifest refuses the batch with ``still_referenced`` unless
    ``force_referenced``. An absent object is success.

    A route-level 404/405/501 refusal on the ``delete`` call (no
    ``/v1/delete`` route; ``stat`` had already confirmed the object present)
    is re-raised as code ``unsupported_operation``; other refusals (403
    authorization, 5xx) stay ``broker_refused``. A stat→delete race would be
    misreported as it -- acceptable, since such a race deletes nothing anyway.
    """
    referenced = referenced_digests(keep_manifests)
    if not force_referenced:
        hits = {
            t.sha256: referenced[t.sha256] for t in targets if t.sha256 in referenced
        }
        if hits:
            first = next(iter(hits))
            raise ArtifactError(
                f"refusing to delete {len(hits)} object(s) still referenced by a "
                f"--keep manifest (e.g. {first} in {hits[first]}); pass "
                "--force-referenced to override",
                "still_referenced",
                {"referenced": [{"sha256": s, "manifest": m} for s, m in hits.items()]},
            )
    stats: dict[tuple[str, str, str], Presigned] = {}
    for target in targets:
        identity = (target.kind, target.repo, target.sha256)
        if identity not in stats:
            stats[identity] = client.presign("stat", *identity)
        _check_key(stats[identity].key, target.sha256, target.key)
    objects: list[dict[str, Any]] = []
    for (kind, repo, sha256), stat in stats.items():
        item: dict[str, Any] = {"sha256": sha256, "key": stat.key}
        if not yes:
            objects.append(
                {
                    **item,
                    "status": "would_delete" if stat.exists else "absent",
                    "exists": stat.exists,
                    "size": stat.size,
                    "would_delete": stat.exists,
                }
            )
            continue
        if stat.exists:
            body = {"kind": kind, "repo": repo, "sha256": sha256}
            try:
                client.call("delete", body)
            except ArtifactError as exc:
                raise _delete_failure(exc, objects) from exc
        objects.append({**item, "status": "deleted" if stat.exists else "absent"})
    return {
        "status": "deleted" if yes else "dry_run",
        "objects": objects,
        "guard": {
            "keep_manifests": len(keep_manifests),
            "checked": bool(keep_manifests),
            "forced": force_referenced,
        },
    }
