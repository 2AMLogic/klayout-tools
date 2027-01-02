"""The submitter heartbeat records of a fake job bucket (issue #12049), and a
gate that holds a fake run part-way so another can look at it."""

from __future__ import annotations

import functools
import json
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

from helpers.subprocess_fakes import fake_completed

_OWNERS = "/_owners/"


class FakeRecords:
    """An in-memory ``_owners/`` tree in front of a fake ``transport``, which
    every other command still reaches. ``failing`` names the operations
    (``put``, ``list``, ``get``) that fail, as on an unreachable bucket."""

    def __init__(
        self, transport: Callable[[list[str], float], object] | None = None
    ) -> None:
        self.transport = transport
        self.objects: dict[str, str] = {}
        self.failing: set[str] = set()
        self.after_put: Callable[[str], None] | None = None

    def __call__(self, argv: list[str], timeout_s: float) -> object:
        if (answer := self.answer(argv)) is not None:
            return answer
        assert self.transport is not None
        return self.transport(argv, timeout_s)

    def answer(self, argv: list[str]) -> object | None:
        """The bucket's reply to a heartbeat command, ``None`` for any other."""
        if "put-object" in argv and _OWNERS in argv[argv.index("--key") + 1]:
            return self._put(argv)
        if "list-objects-v2" in argv and _OWNERS in argv[argv.index("--prefix") + 1]:
            return self._list(argv[argv.index("--prefix") + 1])
        if argv[-1] == "-" and _OWNERS in argv[-2]:
            return self._get(argv[-2].split("/", 3)[3])
        return None

    def _put(self, argv: list[str]) -> object:
        if "put" in self.failing:
            return fake_completed(returncode=1, stderr="AccessDenied")
        key = argv[argv.index("--key") + 1]
        body = Path(argv[argv.index("--body") + 1]).read_text(encoding="utf-8")
        self.objects[key] = body
        if self.after_put is not None:
            self.after_put(key)
        return fake_completed("{}")

    def _list(self, prefix: str) -> object:
        if "list" in self.failing:
            return fake_completed(returncode=1, stderr="AccessDenied")
        rows = [{"Key": key} for key in list(self.objects) if key.startswith(prefix)]
        return fake_completed(json.dumps({"Contents": rows}))

    def _get(self, key: str) -> object:
        if "get" in self.failing or key not in self.objects:
            return fake_completed(returncode=1, stderr="NoSuchKey")
        return fake_completed(self.objects[key])

    def records(self) -> list[dict]:
        return [json.loads(body) for body in list(self.objects.values())]

    def rewrite(self, *, age_s: float = 0.0, **fields: object) -> dict:
        """Edit the one record, ``last_seen`` set ``age_s`` seconds ago."""
        ((key, body),) = self.objects.items()
        seen = datetime.now(UTC) - timedelta(seconds=age_s)
        record = {**json.loads(body), "last_seen": seen.isoformat(), **fields}
        self.objects[key] = json.dumps(record)
        return record


def answers_heartbeats(call: Callable) -> Callable:
    """Decorate a job fake's ``__call__``: heartbeat traffic (#12049) is answered
    from a bucket of the fake's own, out of its log of job traffic. So is the
    size listing before an outputs download (#12637), which finds no objects: a
    failure queued for ``<job>/outputs/`` is the download's."""

    @functools.wraps(call)
    def _call(self: object, argv: list[str], timeout_s: float) -> object:
        if "Contents[].Size" in argv:
            return fake_completed("null")
        bucket = self.__dict__.setdefault("heartbeats", FakeRecords())
        answer = bucket.answer(argv)
        return call(self, argv, timeout_s) if answer is None else answer

    return _call


class Gate:
    """Hold the first ``count`` calls that ``matches`` until :meth:`open`."""

    def __init__(self, inner: Callable, matches: Callable, count: int) -> None:
        self.inner = inner
        self.matches = matches
        self.left = count
        self.arrived = threading.Semaphore(0)
        self.opened = threading.Event()
        self._count = count
        self._lock = threading.Lock()

    def __call__(self, *args, **kwargs):
        with self._lock:
            hold = self.left > 0 and self.matches(*args)
            self.left -= hold
        if hold:
            self.arrived.release()
            assert self.opened.wait(timeout=60), "the gate was never opened"
        return self.inner(*args, **kwargs)

    def wait_until_held(self) -> None:
        for _ in range(self._count):
            assert self.arrived.acquire(timeout=60), "no call reached the gate"

    def open(self) -> None:
        self.opened.set()


@contextmanager
def held_run(gate: Gate, run: Callable):
    """``run`` on another thread, stopped at ``gate`` for the ``with`` body;
    the yielded future holds its report once the body has ended."""
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(run)
        try:
            gate.wait_until_held()
            yield future
        finally:
            gate.open()
        future.result(timeout=60)


def wait_for(condition: Callable[[], bool]) -> None:
    deadline = time.perf_counter() + 30
    while not condition():
        assert time.perf_counter() < deadline, "condition never became true"
        threading.Event().wait(0.01)  # ``time.sleep`` is faked in these runs
