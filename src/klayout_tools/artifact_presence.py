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
name the entry's own key and give a size. The fallback covers brokers with
no ``list`` route and repos where the caller lacks the grant. It also bounds
the cost of searching a large repo for a few keys.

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
) -> tuple[list[tuple[str, int]], str | None]:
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
    sizes: list[tuple[str, int]] = []
    for listed in objects:
        key = listed.get("key") if isinstance(listed, dict) else None
        size = listed.get("size") if isinstance(listed, dict) else None
        if not isinstance(key, str) or not verify._is_int(size) or size < 0:
            raise _bad_answer("list", "has an object without a key and a size")
        sizes.append((key, size))  # keep duplicates for the cross-page check
    if following is not None and not isinstance(following, str):
        raise _bad_answer("list", "has a cursor that is not a string")
    return sizes, following or None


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


def _result(entry: dict[str, Any], seen: int | str) -> dict[str, Any]:
    """Compare one entry with the observation shared by all entries of its key."""
    result = verify.verification_identity(entry)
    if isinstance(seen, str):
        return {**result, "status": seen}
    if seen != entry["size"]:
        return {**result, "status": "size_mismatch", "stored_size": seen}
    return {**result, "status": "ok"}


class _PresenceCheck:
    """Keep decisions by key as pages and stats arrive. Emit rows in manifest
    order even when a later request fails partway through a listing."""

    def __init__(
        self, entries: list[dict[str, Any]], progress: Callable[[str], None] | None
    ) -> None:
        self.entries: list[tuple[str, dict[str, Any]]] = []
        self.targets: dict[str, FetchTarget] = {}
        for entry in entries:
            target = verify.target_for_entry(entry)
            assert target.key is not None  # every manifest entry has a URI
            self.entries.append((target.key, entry))
            self.targets[target.key] = target
        self.stored: dict[str, int | str] = {}
        self.progress = progress
        self.last_line = verify._clock()

    def rows(self) -> list[dict[str, Any]]:
        return [
            _result(entry, self.stored[key])
            for key, entry in self.entries
            if key in self.stored
        ]

    def _heartbeat(self) -> None:
        if (
            self.progress is not None
            and verify._clock() - self.last_line >= verify.PROGRESS_INTERVAL_S
        ):
            done = sum(key in self.stored for key, _ in self.entries)
            total = len(self.entries)
            self.progress(f"klt artifact verify: {done} of {total} entries checked")
            self.last_line = verify._clock()

    def _list_repo(self, client: Any, repo: str, keys: set[str]) -> None:
        """Only a listing read to its end can establish absence. Stop once all
        keys are found, or one page short of the cost of a stat per key."""
        pending = keys.copy()
        cursor = None
        for _ in range(len(keys) - 1):
            page, cursor = _list_page(client, repo, cursor)
            conflicts = set()
            for key, size in page:
                if key in keys:
                    pending.discard(key)
                    if self.stored.setdefault(key, size) != size:
                        conflicts.add(key)
            if conflicts:
                for key in conflicts:
                    del self.stored[key]  # neither size can support a partial row
                raise _bad_answer("list", "gives conflicting sizes for the same key")
            if cursor is None:
                self.stored.update((key, "missing") for key in pending)
            self._heartbeat()
            if cursor is None or not pending:
                break

    def _list_repos(self, client: Any) -> None:
        by_repo: dict[str, set[str]] = {}
        for key, target in self.targets.items():
            by_repo.setdefault(target.repo, set()).add(key)
        for repo, keys in by_repo.items():
            try:
                self._list_repo(client, repo, keys)
            except ArtifactError as exc:
                if exc.code != "broker_refused":
                    raise
                status = exc.details.get("broker_status")
                if status in NO_ROUTE_STATUSES:
                    return  # the route is missing on the whole broker
                if status != 403 or exc.details.get("broker_error") != "not_granted":
                    raise
                # A denied grant applies only to this repo. Try the next one.

    def run(self, client: Any) -> None:
        if callable(getattr(client, "call", None)):
            self._list_repos(client)
        for key, target in self.targets.items():
            if key not in self.stored:
                self.stored[key] = _stat(client, target)
                self._heartbeat()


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
    check = _PresenceCheck(entries, progress)
    try:
        check.run(client)
        results = check.rows()
    except ArtifactError as exc:
        # The stopped-run block of a full verify (`_check_entries`), marked as
        # what it is: these entries were not re-hashed.
        results = check.rows()
        partial = {
            "incomplete": True,
            "rehashed": False,
            "entry_count": len(entries),
            "checked_count": len(results),
            "failed_count": sum(r["status"] != "ok" for r in results),
            "entries": results,
        }
        if results:
            exc.details = {**exc.details, "partial": partial}
        raise
    failed_count = sum(r["status"] != "ok" for r in results)
    return {
        "status": "failed" if failed_count else "ok",
        "mode": "presence",
        "rehashed": False,
        "entry_count": len(results),
        "failed_count": failed_count,
        "entries": results,
        **verify.store_marker(client, mode="test_store"),  # last: overrides the mode
    }
