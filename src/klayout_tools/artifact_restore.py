"""Whole-manifest restore for ``klt artifact get MANIFEST --all -o DIR`` (issue
#9017), a sibling of :mod:`artifact_verify` and :mod:`artifact_verify_local`
kept separate so neither :mod:`artifact_objects` nor the verify modules grow
past their per-file size ratchet ceiling (issue #5464). The single-object
``get`` restores one object per process, so bringing back a run's N stored
outputs was N interpreter starts and a hand-rolled loop over the manifest;
this loop restores every selected entry through one broker client, so N
entries cost N broker round trips. The semantics and exit codes are
documented in ``docs/cli/artifact.md`` (§ Restoring a whole manifest).

Each entry lands at ``DIR/<name>``, the layout ``get MANIFEST#NAME -o NAME``
gives one entry at a time, and goes through :func:`artifact_objects.fetch_to`,
so the per-object guarantee of the single-object form holds for every entry:
the bytes are streamed to a temporary file beside the destination and moved
into place only once they re-hash to the manifest's digest, the broker key's
and the entry's size. Nothing unverified is ever written.

A file that already re-hashes to its entry is left alone (``present``), which
is what makes an interrupted restore resumable: a second run fetches only
what is missing or mismatched. A long run reports its progress to the
caller's ``progress`` callable, as :func:`artifact_verify.verify_manifest`
does (issue #8985).
"""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any

from . import artifact_verify
from .artifact_objects import fetch_to, hash_file, target_for_entry
from .artifact_verify import ArtifactError, load_manifest
from .artifact_verify_local import entry_path_under_root

#: Entry statuses that mean the file at ``path`` re-hashes to its entry.
RESTORED_STATUSES = ("restored", "present")


def _select(
    entries: list[dict[str, Any]], prefix: str | None, path: str
) -> list[dict[str, Any]]:
    """The entries whose ``name`` starts with ``prefix`` (all of them without
    one). An empty selection is refused: it must never read as success."""
    selected = [
        e for e in entries if prefix is None or (e.get("name") or "").startswith(prefix)
    ]
    if not selected:
        what = "" if prefix is None else f" with a name starting with {prefix!r}"
        raise ArtifactError(f"manifest {path} has no entry{what}", "entry_not_found")
    return selected


def _plan(
    entries: list[dict[str, Any]], output: str, root_real: str, path: str
) -> list[str | None]:
    """Where each selected entry lands under ``output`` (``None`` for one with
    no ``name``), refusing the whole run before any fetch: a ``name`` that
    escapes the directory (``name_escapes_root``), or two entries with
    different digests claiming one file (``duplicate_name``)."""
    claimed: dict[str, str] = {}
    paths: list[str | None] = []
    for entry in entries:
        name = entry.get("name")
        if not name:
            paths.append(None)
            continue
        candidate = entry_path_under_root(
            name, output, root_real, what="output directory"
        )
        first = claimed.setdefault(candidate, entry["sha256"])
        if first != entry["sha256"]:
            raise ArtifactError(
                f"manifest {path} has 2 entries with different sha256 "
                f"restoring to {name!r}",
                "duplicate_name",
                {"name": name, "path": candidate, "sha256": [first, entry["sha256"]]},
            )
        paths.append(candidate)
    return paths


def _already_restored(path: str, entry: dict[str, Any]) -> bool:
    """True when ``path`` is a regular file re-hashing to ``entry``. One that
    cannot be read is not: it cannot be shown to match, so it is in the way."""
    if not os.path.isfile(path):
        return False
    try:
        sha256, size = hash_file(path)
    except ArtifactError:
        return False
    return sha256 == entry["sha256"] and size == entry["size"]


def _recorded_status(exc: ArtifactError) -> str | None:
    """The per-entry status of a failed fetch that is recorded while the run
    goes on; ``None`` for one that aborts it, as with ``verify``."""
    if exc.code in ("hash_mismatch", "key_mismatch", "size_mismatch"):
        return exc.code
    if exc.details.get("broker_status") == 404:
        return "missing"
    return None


def _restore_entry(
    client: Any, entry: dict[str, Any], path: str, *, force: bool
) -> str:
    """Fetch ``entry`` to ``path`` unless the verified bytes are already
    there; the entry's status."""
    if _already_restored(path, entry):
        return "present"
    if os.path.lexists(path) and not force:
        return "output_exists"
    try:
        fetch_to(client, target_for_entry(entry), path)
    except ArtifactError as exc:
        status = _recorded_status(exc)
        if status is None:
            raise
        return status
    except OSError as exc:
        raise ArtifactError(
            f"cannot write {path}: {exc.strerror}", "write_failed"
        ) from None
    return "restored"


def restore_manifest(
    client: Any,
    path: str,
    output: str,
    *,
    prefix: str | None = None,
    force: bool = False,
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Restore the selected entries of the manifest at ``path`` under the
    directory ``output``, each at its manifest ``name``, and return
    ``{status, manifest, output, entry_count, failed_count, entries}``. A test
    store's report also carries ``test_store: true``.

    ``client`` is a :class:`~artifact_verify.BrokerClient` or any object with
    its ``fetch_into`` method (the offline CI seam). ``prefix`` selects the
    entries whose ``name`` starts with it. An entry already restored to its
    file is left alone (``present``), so the run resumes; a file that exists
    but does not re-hash to its entry is replaced only with ``force``.
    A missing object or an integrity failure is that entry's status and the
    run goes on; anything else (a broker refusal, a rate limit, an unfetchable
    kind) aborts it, leaving what was restored before on disk and verified.

    ``progress``, when given, gets one line per
    :data:`~artifact_verify.PROGRESS_INTERVAL_S` of run time, after an entry
    completes; ``None`` keeps the function silent.
    """
    selected = _select(load_manifest(path)["entries"], prefix, path)
    if os.path.lexists(output) and not os.path.isdir(output):
        raise ArtifactError(f"{output} exists and is not a directory", "write_failed")
    paths = _plan(selected, output, os.path.realpath(output), path)
    results: list[dict[str, Any]] = []
    last_line = artifact_verify._clock()
    for done, (entry, target) in enumerate(zip(selected, paths, strict=True), start=1):
        status = (
            "no_name"
            if target is None
            else _restore_entry(client, entry, target, force=force)
        )
        results.append(
            {
                "sha256": entry["sha256"],
                "name": entry.get("name"),
                "size": entry["size"],
                "status": status,
                "path": target,
            }
        )
        if progress is not None and artifact_verify._clock() - last_line >= (
            artifact_verify.PROGRESS_INTERVAL_S
        ):
            progress(f"klt artifact get: {done} of {len(selected)} entries restored")
            last_line = artifact_verify._clock()
    failed = [r for r in results if r["status"] not in RESTORED_STATUSES]
    return {
        "status": "ok" if not failed else "failed",
        "manifest": path,
        "output": output,
        "entry_count": len(results),
        "failed_count": len(failed),
        "entries": results,
        **artifact_verify.store_marker(client),
    }
