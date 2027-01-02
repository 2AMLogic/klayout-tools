"""A ``klt artifact verify`` that stops early says what it had checked (issue
#12599).

A verify of several thousand objects runs for an hour, and one that was
stopped -- by SIGINT or SIGTERM, or by a broker or transfer error partway
through -- used to report nothing about the entries it had already checked:
stdout empty, and at most one error on stderr. Now the error that ends such a
run carries ``error.partial``: the checked entries and the result of each,
marked ``incomplete``, with the manifest's total. These tests bite on:

- a mid-run broker error and a mid-run transfer error keep their code, their
  message and exit 1, and gain the block;
- SIGINT and SIGTERM, sent to a real process while the broker hangs, end the
  run with code ``interrupted``, the block, and exit ``128 + N``;
- stdout stays empty, so a stopped run is never taken for a report;
- an error before any entry is checked is byte-for-byte what it was;
- ``klt artifact verify`` and the standalone ``artifact_verify.py`` agree.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from klayout_tools import artifact_objects as store
from klayout_tools import artifact_presence as presence
from klayout_tools import artifact_verify
from klayout_tools.cli import main
from test_artifact_verify import (
    REPO,
    FakeBroker,
    FakeClient,
    Handler,
    _entry,
    _key,
    _manifest,
    _sha,
)
from test_artifact_verify import broker as broker
from test_artifact_verify import no_url_leak as no_url_leak
from test_artifact_verify import vendor as vendor

ENTRY_POINTS = ["klt", "standalone"]
KLT = [sys.executable, "-m", "klayout_tools.cli", "artifact", "verify"]
PARTIAL_KEYS = {
    "incomplete",
    "entry_count",
    "checked_count",
    "failed_count",
    "entries",
}


def _payloads(count: int) -> list[bytes]:
    return [json.dumps({"sample": i}).encode() for i in range(count)]


def _four_entries(broker: FakeBroker, tmp_path: Path) -> tuple[Path, list[str]]:
    """Four stored objects, the second then removed: a manifest whose first
    two entries are ``ok`` and ``missing``. Returns it and the digests."""
    payloads = _payloads(4)
    for data in payloads:
        broker.objects[_key(REPO, _sha(data))] = data
    del broker.objects[_key(REPO, _sha(payloads[1]))]
    entries = [_entry(_sha(data), len(data)) for data in payloads]
    for index, entry in enumerate(entries):
        entry["name"] = f"samples/{index}.json"
    return _manifest(tmp_path, entries), [e["sha256"] for e in entries]


def _verify(entry_point: str, manifest: Path, fmt: str = "json") -> int:
    if entry_point == "klt":
        return main(["artifact", "verify", str(manifest), "--format", fmt])
    return artifact_verify.main([str(manifest), "--format", fmt])


def _refuse_from(monkeypatch: pytest.MonkeyPatch, sha256: str, op: str = "stat"):
    """Make the broker refuse ``op`` for ``sha256`` with a 503."""
    real = FakeBroker.answer

    def refusing(self, called, body):
        if called == op and body["sha256"] == sha256:
            return 503, {"error": "fleet_unavailable", "message": "try again"}
        return real(self, called, body)

    monkeypatch.setattr(FakeBroker, "answer", refusing)


def _expected_partial(manifest: Path, checked: int) -> dict[str, Any]:
    entries = json.loads(manifest.read_text())["entries"]
    statuses = ["ok", "missing", "ok", "ok"]
    rows = [
        {
            "sha256": entry["sha256"],
            "name": entry["name"],
            "size": entry["size"],
            "uri": entry["uri"],
            "status": statuses[index],
        }
        for index, entry in enumerate(entries[:checked])
    ]
    return {
        "incomplete": True,
        "entry_count": len(entries),
        "checked_count": checked,
        "failed_count": sum(row["status"] != "ok" for row in rows),
        "entries": rows,
    }


@pytest.mark.parametrize("entry_point", ENTRY_POINTS)
def test_a_mid_run_broker_error_reports_the_entries_already_checked(
    broker, tmp_path, monkeypatch, capsys, entry_point
):
    manifest, digests = _four_entries(broker, tmp_path)
    _refuse_from(monkeypatch, digests[2])

    code = _verify(entry_point, manifest)

    out, err = capsys.readouterr()
    assert code == 1
    assert out == "", "a stopped run is never a report"
    envelope = json.loads(err)
    error = envelope["error"]
    assert envelope["schema_version"] == 1
    assert error["code"] == "broker_refused"
    assert error["broker_status"] == 503
    assert error["message"] == (
        "artifact broker refused stat (HTTP 503): fleet_unavailable: try again"
    )
    assert error["partial"] == _expected_partial(manifest, 2)
    assert set(error["partial"]) == PARTIAL_KEYS
    assert "mode" not in error["partial"] and "status" not in error["partial"]


def test_both_entry_points_write_the_same_stopped_run_error(
    broker, tmp_path, monkeypatch, capsys
):
    manifest, digests = _four_entries(broker, tmp_path)
    _refuse_from(monkeypatch, digests[3])

    codes, envelopes = [], []
    for entry_point in ENTRY_POINTS:
        codes.append(_verify(entry_point, manifest))
        envelopes.append(json.loads(capsys.readouterr().err))

    assert codes == [1, 1]
    assert envelopes[0] == envelopes[1]
    assert envelopes[0]["error"]["partial"]["checked_count"] == 3


@pytest.mark.parametrize("entry_point", ENTRY_POINTS)
def test_a_mid_run_transfer_error_reports_the_entries_already_checked(
    broker, tmp_path, monkeypatch, capsys, entry_point
):
    """The download of the third entry fails in transit: ``transfer_failed``
    as before, and the two entries checked ahead of it are kept."""
    manifest, digests = _four_entries(broker, tmp_path)
    real = Handler.do_GET

    def failing(self):
        if self.path.split("?")[0].endswith(digests[2]):
            self._send(500, b"<Error><Code>InternalError</Code></Error>")
            return
        real(self)

    monkeypatch.setattr(Handler, "do_GET", failing)

    code = _verify(entry_point, manifest)

    out, err = capsys.readouterr()
    error = json.loads(err)["error"]
    assert (code, out) == (1, "")
    assert error["code"] == "transfer_failed"
    assert error["http_status"] == 500
    assert error["partial"] == _expected_partial(manifest, 2)


@pytest.mark.parametrize("entry_point", ENTRY_POINTS)
def test_an_error_before_any_entry_is_checked_is_what_it_was(
    broker, tmp_path, monkeypatch, capsys, entry_point
):
    manifest, digests = _four_entries(broker, tmp_path)
    _refuse_from(monkeypatch, digests[0])

    for fmt in ("json", "text"):
        code = _verify(entry_point, manifest, fmt)
        out, err = capsys.readouterr()
        assert (code, out) == (1, "")
        if fmt == "text":
            assert len(err.splitlines()) == 1
            assert "incomplete" not in err
            continue
        assert json.loads(err) == {
            "schema_version": 1,
            "error": {
                "command": "artifact verify",
                "message": (
                    "artifact broker refused stat (HTTP 503): "
                    "fleet_unavailable: try again"
                ),
                "code": "broker_refused",
                "broker_status": 503,
                "broker_error": "fleet_unavailable",
                "broker_message": "try again",
            },
        }


@pytest.mark.parametrize("entry_point", ENTRY_POINTS)
def test_text_names_how_far_a_stopped_run_got(
    broker, tmp_path, monkeypatch, capsys, entry_point
):
    manifest, digests = _four_entries(broker, tmp_path)
    _refuse_from(monkeypatch, digests[2])

    code = _verify(entry_point, manifest, "text")

    out, err = capsys.readouterr()
    assert (code, out) == (1, "")
    first, last = err.splitlines()
    assert first.endswith(
        "artifact verify: artifact broker refused stat (HTTP 503): "
        "fleet_unavailable: try again"
    )
    assert last == (
        "incomplete: 2 of 4 entries checked, 1 failed (--format json lists them)"
    )


def test_one_selected_entry_that_fails_has_nothing_to_report(
    broker, tmp_path, monkeypatch, capsys
):
    manifest, digests = _four_entries(broker, tmp_path)
    _refuse_from(monkeypatch, digests[2])

    code = main(["artifact", "verify", f"{manifest}#{digests[2]}", "--format", "json"])

    error = json.loads(capsys.readouterr().err)["error"]
    assert (code, error["code"]) == (1, "broker_refused")
    assert "partial" not in error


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
def test_a_signalled_process_writes_its_results_and_exits_nonzero(
    broker, tmp_path, monkeypatch, vendor, entry_point, signum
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


def test_a_library_caller_sees_the_partial_results_on_the_error(tmp_path):
    """``verify_manifest`` itself raises the error with what it had checked:
    the two command lines only print it."""
    payloads = _payloads(3)
    entries = [_entry(_sha(data), len(data)) for data in payloads]
    manifest = _manifest(tmp_path, entries)

    class Refusing(FakeClient):
        def fetch_into(self, target, sink):
            if target.sha256 == entries[2]["sha256"]:
                raise artifact_verify.ArtifactError("refused", "broker_refused")
            return super().fetch_into(target, sink)

    client = Refusing({_sha(d): d for d in payloads})
    with pytest.raises(artifact_verify.ArtifactError) as stopped:
        artifact_verify.verify_manifest(client, str(manifest))

    partial = stopped.value.details["partial"]
    assert (partial["entry_count"], partial["checked_count"]) == (3, 2)
    assert artifact_verify.exit_code(stopped.value) == 1
    assert artifact_verify.error_text(stopped.value).splitlines() == [
        "refused",
        "incomplete: 2 of 3 entries checked, 0 failed (--format json lists them)",
    ]


def test_a_stopped_presence_check_marks_its_results_as_not_rehashed(tmp_path):
    """Without ``list`` a presence check asks for each entry in turn, and one
    that stops reports the same block, marked as the weaker check it is."""
    payloads = _payloads(3)
    entries = [_entry(_sha(data), len(data)) for data in payloads]
    manifest = _manifest(tmp_path, entries)

    class Refusing(FakeClient):
        def presign(self, op, kind, repo, sha256, size=None):
            if sha256 == entries[2]["sha256"]:
                raise artifact_verify.ArtifactError("refused", "broker_refused")
            return super().presign(op, kind, repo, sha256, size)

    client = Refusing({_sha(d): d for d in payloads})
    with pytest.raises(artifact_verify.ArtifactError) as stopped:
        presence.verify_presence(client, str(manifest))

    partial = stopped.value.details["partial"]
    assert set(partial) == PARTIAL_KEYS | {"rehashed"}
    assert partial["rehashed"] is False
    assert (partial["entry_count"], partial["checked_count"]) == (3, 2)
    assert [row["status"] for row in partial["entries"]] == ["ok", "ok"]
