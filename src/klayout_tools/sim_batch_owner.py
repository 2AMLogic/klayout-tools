"""Whether the invocation running a sharded batch sweep is still alive (#12049).

A shard map can be copied to another host and resumed there, and the copy
cannot say whether the run that wrote it is still going. So each invocation
keeps a heartbeat record where every host that can use the map can read it,
in the job bucket::

    <jobs-prefix>/_owners/<token>/<invocation>.json

``<token>`` is the map's ``owner_record``, a random value every copy carries.
An invocation writes only its own object, so none overwrites another's.

A record is ``live`` while it says ``running`` and was written within
:data:`STALE_AFTER_S`; ``exited`` once its run released it, or once this run
holds an output-directory lock that run held; ``stale`` once it fell silent.
What cannot be read is ``unknown``, never proof that the owner is gone.

A launcher (``--resume``, a ``--submit-only`` retry, an ``--attach`` about to
launch an unlaunched shard) looks, writes its own record, then looks again. S3
reads see every finished write, so of two launchers that start together at
least one sees the other, and that one refuses.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
import threading
import uuid
from collections.abc import Collection, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from . import _warn, env_provenance
from .output_lock_identity import held_lock_identities
from .sim_errors import SimError

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .sim_batch import BatchConfig

#: Shard-map key naming the map's heartbeat records.
RECORD_KEY = "owner_record"
#: ``environment.remote`` key describing the submitter a run found.
REPORT_KEY = "submitter"
#: ``error.code`` of a launch refused because another submitter is live.
LIVE_CODE = "batch_submitter_live"
#: Invocation ids (comma-separated) whose live records do not block this run.
TAKE_OVER_ENV = "KLT_BATCH_TAKE_OVER"
HEARTBEAT_INTERVAL_S = 30.0
#: Silence after which a ``running`` record no longer blocks a launcher.
STALE_AFTER_S = 300.0

_IO_TIMEOUT_S = 30.0
_KIND = "klt.sim.batch_submitter"
_TOKEN = re.compile(r"[0-9a-f]{32}")
_IDENTITY = ("invocation_id", "host", "pid", "operation", "started_at", "last_seen")


@dataclass(frozen=True)
class Submitter:
    """What a run knows about another invocation that held a shard map."""

    liveness: str
    record: Mapping[str, Any] = field(default_factory=dict)
    detail: str | None = None
    #: Live, but named in :data:`TAKE_OVER_ENV`.
    overridden: bool = False

    @property
    def blocks(self) -> bool:
        return self.liveness == "live" and not self.overridden

    def report(self) -> dict[str, Any]:
        block: dict[str, Any] = {"liveness": self.liveness}
        block.update({key: self.record.get(key) for key in _IDENTITY})
        if self.detail:
            block["detail"] = self.detail
        return block

    def describe(self) -> str:
        record = self.record
        return (
            f"invocation {record.get('invocation_id')} ({record.get('host')}, "
            f"pid {record.get('pid')}, last seen {record.get('last_seen')})"
        )


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _aws(config: BatchConfig, *args: str) -> str | None:
    """The stdout of one ``aws`` call, or ``None`` when it failed. A liveness
    record that cannot be read or written never fails the run; an interrupt
    of the run still does."""
    from . import sim_batch  # deferred: sim_batch's split modules import this one

    try:
        result = sim_batch._run_subprocess(
            sim_batch._aws_argv(config, *args), _IO_TIMEOUT_S
        )
    except sim_batch.BatchClientInterrupted:
        raise
    except Exception:  # - unreadable or unwritable, so "unknown"
        return None
    return (result.stdout or "") if result.returncode == 0 else None


def spawn_slot(
    argv: Sequence[str], slot: AbstractContextManager[Any]
) -> AbstractContextManager[Any]:
    """``slot``, the cap on concurrent CLI spawns, except for a heartbeat
    write: a run queued behind its own launches and polls must not fall silent."""
    if "put-object" in argv and any("/_owners/" in arg for arg in argv):
        return contextlib.nullcontext()
    return slot


def _prefix(config: BatchConfig, token: str) -> str:
    return f"{config.jobs_prefix}/_owners/{token}/"


def _put_record(config: BatchConfig, token: str, document: dict[str, Any]) -> bool:
    key = f"{_prefix(config, token)}{document['invocation_id']}.json"
    with tempfile.TemporaryDirectory(prefix="klt-batch-submitter-") as staging:
        body = os.path.join(staging, "submitter.json")
        with open(body, "w", encoding="utf-8") as handle:
            json.dump(document, handle, sort_keys=True)
        target = ("--bucket", config.bucket, "--key", key, "--body", body)
        return _aws(config, "s3api", "put-object", *target) is not None


def _parse_record(text: str | None) -> dict[str, Any] | None:
    try:
        document = json.loads(text or "")
        if (
            document["kind"] != _KIND
            or document["state"] not in ("running", "exited")
            or not isinstance(document["invocation_id"], str)
            or datetime.fromisoformat(document["last_seen"]).tzinfo is None
            or not isinstance(document.get("locks", []), list)
        ):
            return None
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    return document


def _records(config: BatchConfig, token: str) -> tuple[list[dict[str, Any]], bool]:
    """The records under ``token``, and whether every one of them was read."""
    listing = _aws(
        config,
        *("--output", "json", "s3api", "list-objects-v2"),
        *("--bucket", config.bucket, "--prefix", _prefix(config, token)),
    )
    if listing is None:
        return [], False
    try:
        rows = json.loads(listing or "{}").get("Contents") or []
        keys = [str(row["Key"]) for row in rows]
    except (ValueError, KeyError, TypeError, AttributeError):
        return [], False
    read = [
        _parse_record(_aws(config, "s3", "cp", f"s3://{config.bucket}/{key}", "-"))
        for key in keys
    ]
    records = [record for record in read if record is not None]
    return records, len(records) == len(read)


def _judge(record: Mapping[str, Any], locks: Collection[str]) -> str:
    """``live``, ``exited`` or ``stale`` for one parsed record."""
    held = [lock for lock in record.get("locks", []) if lock in locks]
    if record["state"] == "exited" or held:
        return "exited"
    age = datetime.now(UTC) - datetime.fromisoformat(record["last_seen"])
    return "live" if age.total_seconds() < STALE_AFTER_S else "stale"


def _latest(records: list[dict[str, Any]]) -> dict[str, Any]:
    return max(records, key=lambda r: datetime.fromisoformat(r["last_seen"]))


def observe(
    config: BatchConfig,
    token: str,
    *,
    locks: Collection[str] = (),
    own: str | None = None,
) -> Submitter:
    """The submitter of the map carrying ``token``, ignoring invocation ``own``."""
    records, complete = _records(config, token)
    others = [r for r in records if r["invocation_id"] != own]
    live = [r for r in others if _judge(r, locks) == "live"]
    taken = {t.strip() for t in os.environ.get(TAKE_OVER_ENV, "").split(",")}
    blocking = [r for r in live if r["invocation_id"] not in taken]
    if blocking:
        return Submitter("live", _latest(blocking))
    if live:
        detail = f"overridden by {TAKE_OVER_ENV}"
        return Submitter("live", _latest(live), detail, overridden=True)
    if not complete:
        return Submitter("unknown", detail="a submitter record could not be read")
    if not others:
        return Submitter("unknown", detail="no submitter record was found")
    newest = _latest(others)
    return Submitter(_judge(newest, locks), newest)


class _Heartbeat:
    """This invocation's record, rewritten every interval until released."""

    def __init__(
        self, config: BatchConfig, token: str, operation: str, locks: list[str]
    ) -> None:
        self.invocation_id = uuid.uuid4().hex
        self._config = config
        self._token = token
        self._identity: dict[str, Any] = {
            "kind": _KIND,
            "schema_version": 1,
            "invocation_id": self.invocation_id,
            "host": env_provenance.opaque_host_id(),
            "pid": os.getpid(),
            "operation": operation,
            "started_at": _now(),
            "locks": locks,
        }
        self._stop = threading.Event()
        self._warned = False
        self._publish("running")
        self._thread = threading.Thread(
            target=self._beat, name="klt-batch-submitter", daemon=True
        )
        self._thread.start()

    def _beat(self) -> None:
        while not self._stop.wait(HEARTBEAT_INTERVAL_S):
            self._publish("running")

    def _publish(self, state: str) -> None:
        document = {**self._identity, "state": state, "last_seen": _now()}
        try:
            written = _put_record(self._config, self._token, document)
        except OSError:  # the staged body; _aws reports its own failures
            written = False
        if not written and not self._warned:
            self._warned = True
            _warn.warn(
                "klt sim: warning: could not write the submitter heartbeat; "
                "a run elsewhere may not see this one as live"
            )

    def release(self) -> None:
        self._stop.set()
        self._thread.join(_IO_TIMEOUT_S)
        self._publish("exited")


class _Map:
    """One shard map a run has opened."""

    def __init__(self, config: BatchConfig | None, token: str | None) -> None:
        self.config = config
        #: Whether the map already named records that others may have written.
        self.shared = token is not None
        self.token = token or uuid.uuid4().hex
        self.locks = held_lock_identities()
        self.found: Submitter | None = None
        self._heartbeat: _Heartbeat | None = None
        self._lock = threading.Lock()

    def look(self, own: str | None = None) -> Submitter:
        if not self.shared or self.config is None:
            return Submitter("unknown", detail="the shard map records no submitter")
        return observe(self.config, self.token, locks=self.locks, own=own)

    def claim(self, operation: str) -> Submitter | None:
        """Start this run's heartbeat. Returns the live submitter in the way
        instead, leaving nothing running."""
        with self._lock:
            if self._heartbeat is not None or self.config is None:
                return None
            if self.found is not None and self.found.blocks:
                return self.found
            heartbeat = _Heartbeat(self.config, self.token, operation, self.locks)
            if self.shared and (found := self.look(heartbeat.invocation_id)).blocks:
                heartbeat.release()
                self.found = found
                return found
            self._heartbeat = heartbeat
            return None

    def release(self) -> None:
        with self._lock:
            if self._heartbeat is not None:
                self._heartbeat.release()
                self._heartbeat = None


class _Run:
    def __init__(self) -> None:
        self.maps: dict[str, _Map] = {}
        self.latest: _Map | None = None
        self.open = True


_current: ContextVar[_Run | None] = ContextVar("klt_sim_batch_submitter", default=None)
#: The open maps by path, for shard threads, which have no run of their own.
_open_maps: dict[str, _Map] = {}


def _run() -> _Run | None:
    run = _current.get()
    return run if run is not None and run.open else None


@contextlib.contextmanager
def session() -> Iterator[None]:
    """One ``klt sim`` invocation: every heartbeat started inside the block is
    released when it ends. Joins the session this thread is already in."""
    if _run() is not None:
        yield
        return
    run = _Run()
    _current.set(run)
    try:
        yield
    finally:
        run.open = False
        for path, entry in run.maps.items():
            if _open_maps.get(path) is entry:
                del _open_maps[path]
            entry.release()


def admit(
    path: str,
    document: Mapping[str, Any],
    config: BatchConfig | None,
    operation: str,
) -> str | None:
    """Admit this run to the shard map at ``path``, whose content (or location
    block) is ``document``, and return the token the map is to carry.

    ``operation`` is ``"run"`` (a new plan), ``"--resume"``,
    ``"--submit-only"`` (a retry) or ``"--attach"``. Every operation but the
    last starts this run's heartbeat, and ``--resume`` and ``--submit-only``
    refuse with :data:`LIVE_CODE` while another submitter is live. Outside a
    :func:`session` nothing is read or written, and an ``--attach`` of a map
    that names no records writes nothing and gives it none.
    """
    value = document.get(RECORD_KEY)
    recorded = (
        value
        if isinstance(value, str) and _TOKEN.fullmatch(value) is not None
        else None
    )
    run = _run()
    if run is None:
        return recorded
    key = os.path.realpath(path)
    entry = run.maps.get(key)
    if entry is None:
        entry = run.maps[key] = _open_maps[key] = _Map(config, recorded)
        if operation != "run":
            entry.found = entry.look()
            _announce(path, operation, entry.found, shared=entry.shared)
    run.latest = entry
    if operation != "--attach" and (live := entry.claim(operation)) is not None:
        raise SimError(
            f"{operation}: shard map {path}: its submitter is still running: "
            f"{live.describe()}. Nothing was launched. Collect with --attach, or "
            f"retry once it has exited or been silent for {STALE_AFTER_S:g}s. If "
            f"you know it is gone, set {TAKE_OVER_ENV}="
            f"{live.record['invocation_id']}",
            code=LIVE_CODE,
            carried=(path,),
        )
    return None if operation == "--attach" and not entry.shared else entry.token


def _announce(path: str, operation: str, found: Submitter, *, shared: bool) -> None:
    lead = f"klt sim: warning: {operation}: "
    if found.overridden:
        _warn.warn(
            f"{lead}taking over shard map {path} from {found.describe()} "
            f"({TAKE_OVER_ENV})"
        )
    elif found.blocks and operation == "--attach":
        _warn.warn(
            f"{lead}the submitter of shard map {path} is still running: "
            f"{found.describe()}; collecting only, unlaunched shards are left to it"
        )
    elif found.liveness == "unknown" and shared:
        _warn.warn(
            f"{lead}cannot tell whether the submitter of shard map {path} is "
            f"still running ({found.detail}); continuing"
        )


def hold_back(path: str) -> str | None:
    """Ask before ``--attach`` launches a shard of the map at ``path``:
    ``None`` to launch it, else why it is left to the live submitter."""
    entry = _open_maps.get(os.path.realpath(path))
    if entry is None or not entry.shared or (live := entry.claim("--attach")) is None:
        return None
    return f"its submitter is still running: {live.describe()}"


def report_fields() -> dict[str, Any]:
    """``environment.remote``'s ``submitter``, for a run that opened an
    existing shard map; empty for any other."""
    run = _run()
    if run is None or run.latest is None or run.latest.found is None:
        return {}
    return {REPORT_KEY: run.latest.found.report()}
