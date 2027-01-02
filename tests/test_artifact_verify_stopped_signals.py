"""SIGINT and SIGTERM stop a ``klt artifact verify`` with its results (issue
#12599).

The signal half of ``test_artifact_verify_stopped.py``. A verify that a signal
stops ends with code ``interrupted``, ``error.partial`` and exit ``128 + N``:
in process, and as a real process signalled while the broker hangs, for ``klt
artifact verify`` and for the standalone ``artifact_verify.py`` alike.

``stoppable`` leaves an ignored signal ignored, and a child process inherits
one. CI runs pytest as a shell background job, which starts it with SIGINT
ignored, so every test here first gives both signals their usual handlers
(``_signals_answered``).
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from http.server import ThreadingHTTPServer
from typing import Any

import pytest

from klayout_tools import artifact_objects as store
from klayout_tools import artifact_verify
from test_artifact_verify import FakeBroker, FakeClient, _entry, _manifest, _sha
from test_artifact_verify import broker as broker
from test_artifact_verify import no_url_leak as no_url_leak
from test_artifact_verify import vendor as vendor
from test_artifact_verify_stopped import (
    ENTRY_POINTS,
    PARTIAL_KEYS,
    _expected_partial,
    _four_entries,
    _payloads,
    _verify,
)
from test_cli_stderr_fd_closed import _WITH_FD_2_CLOSED

KLT = [sys.executable, "-m", "klayout_tools.cli", "artifact", "verify"]
USUAL_HANDLERS = {
    signal.SIGINT: signal.default_int_handler,
    signal.SIGTERM: signal.SIG_DFL,
}


@pytest.fixture(autouse=True)
def _signals_answered() -> Iterator[None]:
    """Give an ignored SIGINT or SIGTERM its usual handler for one test, so
    the check answers it here and in a child process however pytest began."""
    ignored = [s for s in USUAL_HANDLERS if signal.getsignal(s) == signal.SIG_IGN]
    for signum in ignored:
        signal.signal(signum, USUAL_HANDLERS[signum])
    yield
    for signum in ignored:
        signal.signal(signum, signal.SIG_IGN)


class _Signalling(FakeClient):
    """A client that sends this process ``signum`` when asked for ``at``."""

    def __init__(self, objects: dict[str, bytes], at: str, signum: int) -> None:
        super().__init__(objects)
        self.at = at
        self.signum = signum

    def presign(self, op, kind, repo, sha256, size=None):
        if sha256 == self.at:
            os.kill(os.getpid(), self.signum)
            for _ in range(2000):  # the handler raises out of this wait
                time.sleep(0.005)
            raise AssertionError("the signal did not stop the check")
        return super().presign(op, kind, repo, sha256, size)


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
@pytest.mark.parametrize("entry_point", ENTRY_POINTS)
def test_a_signal_stops_the_check_and_reports_what_it_had_checked(
    tmp_path, monkeypatch, capsys, entry_point, signum
):
    payloads = _payloads(4)
    entries = [_entry(_sha(data), len(data)) for data in payloads]
    manifest = _manifest(tmp_path, entries)
    client = _Signalling({_sha(d): d for d in payloads}, entries[2]["sha256"], signum)
    monkeypatch.setattr(store, "resolve_broker", lambda _: client)
    monkeypatch.setattr(artifact_verify, "resolve_broker", lambda _: client)
    before = {s: signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM)}

    code = _verify(entry_point, manifest)

    out, err = capsys.readouterr()
    name = signal.Signals(signum).name
    assert code == 128 + signum
    assert out == ""
    error = json.loads(err)["error"]
    assert (error["code"], error["signal"]) == ("interrupted", name)
    assert error["message"] == f"stopped by {name}"
    partial = error["partial"]
    assert set(partial) == PARTIAL_KEYS
    assert (partial["incomplete"], partial["entry_count"]) == (True, 4)
    assert (partial["checked_count"], partial["failed_count"]) == (2, 0)
    assert [row["sha256"] for row in partial["entries"]] == [
        entry["sha256"] for entry in entries[:2]
    ]
    assert {row["status"] for row in partial["entries"]} == {"ok"}
    after = {s: signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM)}
    assert after == before, "the handlers are put back when the check ends"


def test_a_signal_stops_a_text_run_with_the_same_exit_code(
    tmp_path, monkeypatch, capsys
):
    payloads = _payloads(3)
    entries = [_entry(_sha(data), len(data)) for data in payloads]
    manifest = _manifest(tmp_path, entries)
    client = _Signalling(
        {_sha(d): d for d in payloads}, entries[1]["sha256"], signal.SIGTERM
    )
    monkeypatch.setattr(store, "resolve_broker", lambda _: client)

    code = _verify("klt", manifest, "text")

    out, err = capsys.readouterr()
    assert (code, out) == (143, "")
    assert err.splitlines() == [
        "klt artifact verify: stopped by SIGTERM",
        "incomplete: 1 of 3 entries checked, 0 failed (--format json lists them)",
    ]


@pytest.mark.parametrize("entry_point", ENTRY_POINTS)
def test_a_signal_while_the_manifest_is_read_is_not_a_bad_manifest(
    tmp_path, monkeypatch, capsys, entry_point
):
    """Reading a manifest turns a bad key into a problem of its entry. A stop
    raised in the middle of that is no such problem."""
    payloads = _payloads(2)
    manifest = _manifest(tmp_path, [_entry(_sha(d), len(d)) for d in payloads])
    client = FakeClient({_sha(d): d for d in payloads})
    monkeypatch.setattr(store, "resolve_broker", lambda _: client)
    monkeypatch.setattr(artifact_verify, "resolve_broker", lambda _: client)

    def signalled(key: str) -> str:
        os.kill(os.getpid(), signal.SIGTERM)
        for _ in range(2000):  # the handler raises out of this wait
            time.sleep(0.005)
        raise AssertionError("the signal did not stop the check")

    monkeypatch.setattr(artifact_verify, "key_digest", signalled)
    outside: list[int] = []  # a signal sent outside the check would land here
    previous = signal.signal(signal.SIGTERM, lambda signum, _: outside.append(signum))
    try:
        code = _verify(entry_point, manifest)
    finally:
        signal.signal(signal.SIGTERM, previous)

    out, err = capsys.readouterr()
    error = json.loads(err)["error"]
    assert (code, out, outside) == (143, "", [])
    assert (error["code"], error["signal"]) == ("interrupted", "SIGTERM")
    assert "partial" not in error, "no entry had been checked"


def _hang_on(
    monkeypatch: pytest.MonkeyPatch, sha256: str
) -> dict[str, threading.Event]:
    """Make the broker hold its answer to the ``stat`` of ``sha256``. The
    answer it sends once released finds its client gone: that is not news."""
    events = {"reached": threading.Event(), "release": threading.Event()}
    monkeypatch.setattr(ThreadingHTTPServer, "handle_error", lambda *args: None)
    real = FakeBroker.answer

    def hanging(self, op, body):
        if op == "stat" and body["sha256"] == sha256:
            events["reached"].set()
            events["release"].wait(30)
        return real(self, op, body)

    monkeypatch.setattr(FakeBroker, "answer", hanging)
    return events


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
@pytest.mark.parametrize("entry_point", ENTRY_POINTS)
@pytest.mark.parametrize(
    "closed_stderr",
    [
        False,
        pytest.param(
            True, marks=pytest.mark.skipif(os.name != "posix", reason="POSIX fd 2")
        ),
    ],
)
def test_a_signalled_process_writes_its_results_and_exits_nonzero(
    broker, tmp_path, monkeypatch, vendor, entry_point, signum, closed_stderr
):
    """The reported failure, end to end: SIGINT and SIGTERM sent to a verify
    that was partway through a manifest left stdout and stderr with nothing
    about the entries it had checked. The broker holds the third entry's
    ``stat``; the process is signalled while it waits."""
    manifest, digests = _four_entries(broker, tmp_path)
    events = _hang_on(monkeypatch, digests[2])
    if entry_point == "klt":
        argv = [*KLT, str(manifest), "--broker", broker.base, "--format", "json"]
        cwd = None
    else:
        flags = ["-I", "-S", str(vendor), str(manifest)]
        argv = [sys.executable, *flags, "--broker", broker.base, "--format", "json"]
        cwd = vendor.parent
    if closed_stderr:
        argv = [*_WITH_FD_2_CLOSED, *argv]
    proc = subprocess.Popen(
        argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=cwd
    )
    try:
        assert events["reached"].wait(60), "the verify never reached the third entry"
        proc.send_signal(signum)
        out, err = proc.communicate(timeout=60)
    finally:
        events["release"].set()
        proc.kill()
        proc.wait(timeout=60)

    assert proc.returncode == 128 + signum
    assert out == ""
    if closed_stderr:
        assert err == ""
        return
    assert "fake0secret" not in err
    assert "Traceback" not in err
    error = json.loads(err[err.index("{") :])["error"]
    assert error["code"] == "interrupted"
    assert error["signal"] == signal.Signals(signum).name
    assert error["partial"] == _expected_partial(manifest, 2)


def test_stoppable_leaves_an_ignored_signal_ignored():
    """A background job started with SIGINT ignored is not made to answer it."""
    previous = signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        term = signal.getsignal(signal.SIGTERM)
        with artifact_verify.stoppable():
            assert signal.getsignal(signal.SIGINT) is signal.SIG_IGN
            assert signal.getsignal(signal.SIGTERM) is not term
        assert signal.getsignal(signal.SIGINT) is signal.SIG_IGN
        assert signal.getsignal(signal.SIGTERM) is term
    finally:
        signal.signal(signal.SIGINT, previous)


def test_stoppable_off_the_main_thread_changes_nothing():
    """Only the main thread may set a handler: elsewhere the block runs as it
    is, and a signal keeps whatever it did."""
    before = signal.getsignal(signal.SIGTERM)
    seen: list[Any] = []

    def run() -> None:
        with artifact_verify.stoppable():
            seen.append(signal.getsignal(signal.SIGTERM))

    thread = threading.Thread(target=run)
    thread.start()
    thread.join()

    assert seen == [before]
    assert signal.getsignal(signal.SIGTERM) is before
