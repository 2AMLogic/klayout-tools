"""The quick presence check of ``klt artifact verify --presence`` (issue #12599).

A full ``verify`` makes two broker calls and one download per entry, and the
broker limits each caller to about two calls a second: a manifest of several
thousand objects takes over an hour. This check answers a narrower question
in a handful of calls: **is every entry in the store, under its exact key,
with its recorded size?** It downloads nothing and re-hashes nothing, so it is
no proof of an object's contents. Its report says so (``mode: "presence"``,
``rehashed: false``), and ``klt signoff`` does not take it for the store
verification a full ``verify`` records.

The broker's ``list`` op (``POST /v1/list`` with ``{kind, repo, limit,
cursor}``, answering ``{objects: [{key, size}], next}``) names up to
:data:`LIST_LIMIT` objects of one repo per call. Each repo the manifest names
is listed until all of its entries are found or the listing ends. An entry
the listing could not decide is asked for with ``stat``, whose answer must
name the entry's own key and give a size. That covers a broker or a caller
without ``list`` (see :func:`_no_list`), and a repo holding far more objects
than the manifest names: a repo is never listed for more pages than a ``stat``
of each of its entries would cost.

Kept out of :mod:`artifact_verify`, which is at its per-file size ceiling and
is vendored as a single file: the standalone verifier has no presence check.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from . import artifact_verify as verify
from .artifact_objects import select_entry
from .artifact_verify import ArtifactError, FetchTarget

#: Objects asked for per ``list`` call: the broker's ceiling.
LIST_LIMIT = 1000
#: A ``list`` refused with one of these statuses has no route on this broker.
NO_ROUTE_STATUSES = (404, 405, 501)
#: The last line of a presence report's text.
NOT_REHASHED_NOTICE = (
    "presence check: keys and sizes were compared with the store; "
    "contents were not re-hashed"
)


def _bad_answer(op: str, problem: str) -> ArtifactError:
    message = f"the artifact broker's {op} answer {problem}"
    return ArtifactError(message, "broker_bad_response")


def _list_page(
    client: Any, repo: str, cursor: str | None
) -> tuple[dict[str, int], str | None]:
    """One ``list`` call: the size of each object named, and the cursor of the
    next page (``None`` on the last). An object with no key or no size makes
    the whole answer unusable: it is never read as a match."""
    body: dict[str, Any] = {
        "kind": verify.CLIENT_KINDS[0],
        "repo": repo,
        "limit": LIST_LIMIT,
    }
    if cursor is not None:
        body["cursor"] = cursor
    answer = client.call("list", body)
    objects, following = answer.get("objects"), answer.get("next")
    if not isinstance(objects, list):
        raise _bad_answer("list", "names no objects")
    sizes: dict[str, int] = {}
    for listed in objects:
        key = listed.get("key") if isinstance(listed, dict) else None
        size = listed.get("size") if isinstance(listed, dict) else None
        if not isinstance(key, str) or not verify._is_int(size) or size < 0:
            raise _bad_answer("list", "has an object without a key and a size")
        sizes[key] = size
    if following is not None and not isinstance(following, str):
        raise _bad_answer("list", "has a cursor that is not a string")
    return sizes, following or None


def _listed(client: Any, repo: str, keys: set[str]) -> tuple[dict[str, int], bool]:
    """The stored size of each of ``keys`` that ``repo``'s listing names, and
    whether the listing was read to its end, which makes a key it did not name
    absent. Stops once every key is found, and after one page fewer than there
    are keys: from there a ``stat`` of each is no dearer than more pages."""
    found: dict[str, int] = {}
    cursor = None
    for _ in range(len(keys) - 1):
        sizes, cursor = _list_page(client, repo, cursor)
        found.update((key, sizes[key]) for key in keys & sizes.keys())
        if cursor is None:
            return found, True
        if len(found) == len(keys):
            break
    return found, False


def _no_list(exc: ArtifactError) -> bool:
    """Whether ``exc`` is the refusal of a broker with no ``list`` route, or of
    a caller the roster does not grant ``list``. Either may still answer
    ``stat``, so the check goes on with that. Any other refusal stands."""
    status = exc.details.get("broker_status")
    not_granted = status == 403 and exc.details.get("broker_error") == "not_granted"
    return exc.code == "broker_refused" and (status in NO_ROUTE_STATUSES or not_granted)


def _from_listings(client: Any, targets: list[FetchTarget]) -> dict[str, int | str]:
    """What the listings decide: each key's stored size, or ``"missing"`` for
    one that a listing read to its end does not name. A key left out is
    undecided."""
    stored: dict[str, int | str] = {}
    by_repo: dict[str, set[str]] = {}
    for target in targets:
        by_repo.setdefault(target.repo, set()).add(target.key or "")
    can_list = callable(getattr(client, "call", None))
    for repo, keys in by_repo.items():
        if not can_list:
            break
        try:
            found, complete = _listed(client, repo, keys)
        except ArtifactError as exc:
            if not _no_list(exc):
                raise
            can_list = False
            continue
        stored.update(found)
        if complete:
            stored.update((key, "missing") for key in keys - found.keys())
    return stored


def _stat(client: Any, target: FetchTarget) -> int | str:
    """The stored size of ``target`` from ``stat``, or the status of an entry
    that is not there. An answer for another key is ``key_mismatch``, and one
    that gives an existing object no size is unusable: neither is a match."""
    answer = client.presign("stat", target.kind, target.repo, target.sha256)
    if answer.key != target.key:
        return "key_mismatch"
    if not answer.exists:
        return "missing"
    if answer.size is None:
        raise _bad_answer("stat", "gives an existing object no size")
    return int(answer.size)


def _result(
    client: Any,
    entry: dict[str, Any],
    target: FetchTarget,
    stored: dict[str, int | str],
) -> dict[str, Any]:
    """One entry's row: decided by a listing, else by a ``stat`` whose answer
    is kept for any other entry of the same key."""
    key = target.key or ""
    if key not in stored:
        stored[key] = _stat(client, target)
    seen = stored[key]
    result = verify.verification_identity(entry)
    if isinstance(seen, str):
        return {**result, "status": seen}
    if seen != entry["size"]:
        return {**result, "status": "size_mismatch", "stored_size": seen}
    return {**result, "status": "ok"}


def verify_presence(
    client: Any,
    path: str,
    selector: str | None = None,
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Check that the store holds every entry of the manifest at ``path``
    (or the one ``selector`` names) under its exact key with its recorded
    size, without downloading any object (module docstring).

    Per-entry statuses are ``ok``, ``missing``, ``size_mismatch`` (with the
    ``stored_size``) and ``key_mismatch``. ``ok`` here means present with the
    recorded size, not re-hashed: the report carries ``mode: "presence"`` and
    ``rehashed: false``. A refusal, an unusable answer or a throttle that
    outlasts its retries aborts, as in :func:`artifact_verify.verify_manifest`,
    and the error carries the same ``details["partial"]``.

    ``client`` is a :class:`~artifact_verify.BrokerClient`, or any object with
    its ``presign`` method: one with no ``call`` method is asked with ``stat``
    alone. ``progress`` gets the heartbeat lines of a full verify."""
    manifest = verify.load_manifest(path)
    entries: list[dict[str, Any]] = manifest["entries"]
    if selector is not None:
        entries = [select_entry(manifest, selector, path)]
    targets = [verify.target_for_entry(entry) for entry in entries]
    results: list[dict[str, Any]] = []
    try:
        stored = _from_listings(client, targets)
        last_line, total = verify._clock(), len(targets)
        for done, target in enumerate(targets, start=1):
            results.append(_result(client, entries[done - 1], target, stored))
            waited = verify._clock() - last_line
            if progress is not None and waited >= verify.PROGRESS_INTERVAL_S:
                progress(f"klt artifact verify: {done} of {total} entries checked")
                last_line = verify._clock()
    except ArtifactError as exc:
        # The stopped-run block of a full verify (`_check_entries`), marked as
        # what it is: these entries were not re-hashed.
        partial = {
            "incomplete": True,
            "rehashed": False,
            "entry_count": len(targets),
            "checked_count": len(results),
            "failed_count": sum(r["status"] != "ok" for r in results),
            "entries": results,
        }
        if results:
            exc.details = {**exc.details, "partial": partial}
        raise
    failed = [r for r in results if r["status"] != "ok"]
    return {
        "status": "ok" if not failed else "failed",
        "mode": "presence",
        "rehashed": False,
        "entry_count": len(results),
        "failed_count": len(failed),
        "entries": results,
        **verify.store_marker(client, mode="test_store"),  # last: overrides the mode
    }
