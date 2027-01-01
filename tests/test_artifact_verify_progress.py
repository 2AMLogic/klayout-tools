"""The stderr heartbeat of a long broker-backed ``klt artifact verify`` (issue
#8985).

``verify`` checks one entry at a time and prints its report only when the last
one is done, so a 553-entry manifest spent ten minutes with stdout and stderr
both empty and looked exactly like a hung run. While entries are being
checked, a run still going after 30 s now writes one line to **stderr** every
30 s -- ``klt artifact verify: <done> of <total> entries checked`` -- and
nothing else changes: stdout is the report alone, the exit codes are the same,
and a run that finishes inside 30 s leaves stderr empty.

The clock is a module seam (``artifact_verify._clock``), so no test sleeps.
One test reproduces the reported failure itself: the broker hangs on an
entry, and the line is read off the stderr pipe while the run is still alive.
The broker fixtures and helpers come from ``test_artifact_verify`` (a top-level
module: ``tests/`` has no ``__init__.py``).
"""

from __future__ import annotations

import json
import queue
import subprocess
import sys
import threading
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from klayout_tools import artifact_verify
from klayout_tools.cli import main
from test_artifact_verify import (
    PAYLOAD,
    REPO,
    FakeBroker,
    FakeClient,
    Handler,
    _entry,
    _key,
    _manifest,
    _run_vendored,
    _sha,
)
from test_artifact_verify import broker as broker
from test_artifact_verify import no_url_leak as no_url_leak
from test_artifact_verify import vendor as vendor

TWO_ENTRY_LINES = [
    "klt artifact verify: 1 of 2 entries checked",
    "klt artifact verify: 2 of 2 entries checked",
]


class FakeClock:
    """A monotonic clock the test advances by hand: no real sleep."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class SlowClient(FakeClient):
    """``FakeClient`` whose ``fetch_into`` takes ``step_s`` of ``clock`` time,
    the way a real object fetch does."""

    def __init__(
        self, objects: dict[str, bytes], clock: FakeClock, step_s: float
    ) -> None:
        super().__init__(objects)
        self.clock = clock
        self.step_s = step_s

    def fetch_into(self, target, sink):
        self.clock.now += self.step_s
        return super().fetch_into(target, sink)


def _payloads(count: int) -> list[bytes]:
    return [json.dumps({"sample": i}).encode() for i in range(count)]


def _two_entry_manifest(broker: FakeBroker, tmp_path: Path) -> Path:
    """Store two distinct objects in ``broker``; return a manifest naming both."""
    payloads = _payloads(2)
    for data in payloads:
        broker.objects[_key(REPO, _sha(data))] = data
    return _manifest(tmp_path, [_entry(_sha(data), len(data)) for data in payloads])


def _stepping_broker(monkeypatch: pytest.MonkeyPatch, clock: FakeClock) -> None:
    """Make every broker call (``stat`` and ``get`` alike) advance ``clock`` by
    30 s, so each entry of a verify spans 60 s of fake time."""
    real = FakeBroker.answer

    def slow(self, op, body):
        clock.now += 30.0
        return real(self, op, body)

    monkeypatch.setattr(FakeBroker, "answer", slow)


def _verify(entry_point: str, manifest: Path, fmt: str) -> int:
    """A broker-backed verify run in-process, through ``klt artifact verify``
    or the standalone module's own ``main``."""
    if entry_point == "klt":
        return main(["artifact", "verify", str(manifest), "--format", fmt])
    return artifact_verify.main([str(manifest), "--format", fmt])


def _vendored_with_interval(tmp_path: Path, interval_s: float) -> Path:
    """A vendored copy whose heartbeat interval is ``interval_s``. A separate
    process cannot be handed a fake clock, so the constant is rewritten in
    the source instead."""
    source = Path(artifact_verify.__file__).read_text()
    declaration = f"PROGRESS_INTERVAL_S = {artifact_verify.PROGRESS_INTERVAL_S!r}"
    assert declaration in source
    directory = tmp_path / "vendor-rewritten"
    directory.mkdir()
    path = directory / "artifact_verify.py"
    path.write_text(
        source.replace(declaration, f"PROGRESS_INTERVAL_S = {interval_s!r}")
    )
    return path


@pytest.mark.parametrize(
    ("step_s", "count", "expected_done"),
    [
        (30.0, 4, [1, 2, 3, 4]),
        (45.0, 3, [1, 2, 3]),
        (20.0, 5, [2, 4]),
        (10.0, 7, [3, 6]),
        (5.0, 4, []),
        (0.0, 50, []),
    ],
)
def test_heartbeat_writes_one_line_per_interval_of_clock_time(
    tmp_path, monkeypatch, step_s, count, expected_done
):
    """Through the injected client and a fake clock: a line follows an entry
    only once 30 s of clock time have passed since the start or the previous
    line -- one per entry at 30 s and 45 s a fetch, every second entry at
    20 s, every third at 10 s, and none for a run that fits inside one
    interval, however many entries it has. The report is the one a run with no
    progress sink returns."""
    clock = FakeClock()
    monkeypatch.setattr(artifact_verify, "_clock", clock)
    payloads = _payloads(count)
    objects = {_sha(data): data for data in payloads}
    manifest = _manifest(tmp_path, [_entry(_sha(data), len(data)) for data in payloads])
    lines: list[str] = []

    report = artifact_verify.verify_manifest(
        SlowClient(objects, clock, step_s), str(manifest), progress=lines.append
    )

    assert lines == [
        f"klt artifact verify: {done} of {count} entries checked"
        for done in expected_done
    ]
    assert report["status"] == "ok"
    assert report == artifact_verify.verify_manifest(FakeClient(objects), str(manifest))


@pytest.mark.parametrize("fmt", ["text", "json"])
def test_selected_entry_heartbeats_one_of_one(
    broker, tmp_path, capsys, monkeypatch, fmt
):
    """``MANIFEST#SELECTOR`` (issue #12452) counts the selected entry alone:
    on a two-entry manifest the heartbeat says ``1 of 1``, never ``of 2``, and
    stdout is the one-entry report."""
    manifest = _two_entry_manifest(broker, tmp_path)
    second = json.loads(manifest.read_text())["entries"][1]["sha256"]

    clock = FakeClock()
    monkeypatch.setattr(artifact_verify, "_clock", clock)
    _stepping_broker(monkeypatch, clock)
    code = main(["artifact", "verify", f"{manifest}#{second}", "--format", fmt])

    out, err = capsys.readouterr()
    assert code == 0
    assert err.splitlines() == ["klt artifact verify: 1 of 1 entries checked"]
    payload = json.loads(out) if fmt == "json" else None
    if payload is not None:
        assert payload["entry_count"] == 1 and payload["failed_count"] == 0
        assert payload["entries"][0]["sha256"] == second
    else:
        assert out.endswith(f"{manifest}: ok (0 of 1 failed)\n")


@pytest.mark.parametrize("fmt", ["text", "json"])
def test_short_run_leaves_stderr_empty(broker, tmp_path, capsys, vendor, fmt):
    """A verify that finishes inside one interval writes nothing to stderr,
    from ``klt artifact verify`` and from the vendored copy under ``python -I``
    alike: stderr stays free for the error envelope."""
    manifest = _manifest(tmp_path, [_entry(_sha(PAYLOAD), len(PAYLOAD))])

    code = _verify("klt", manifest, fmt)
    out, err = capsys.readouterr()
    vendored_code, vendored_out, vendored_err = _run_vendored(
        vendor, manifest, broker.base, fmt
    )

    assert (code, vendored_code) == (0, 0)
    assert out and vendored_out
    assert (err, vendored_err) == ("", "")


@pytest.mark.parametrize("fmt", ["text", "json"])
@pytest.mark.parametrize("entry_point", ["klt", "standalone"])
def test_long_run_heartbeats_on_stderr_and_keeps_stdout(
    broker, tmp_path, capsys, monkeypatch, fmt, entry_point
):
    """Both entry points pass a stderr writer: a run past 30 s shows life on
    stderr, while stdout and the exit code are those of the same run on the
    real clock."""
    manifest = _two_entry_manifest(broker, tmp_path)

    quiet_code = _verify(entry_point, manifest, fmt)
    quiet_out, quiet_err = capsys.readouterr()

    clock = FakeClock()
    monkeypatch.setattr(artifact_verify, "_clock", clock)
    _stepping_broker(monkeypatch, clock)
    code = _verify(entry_point, manifest, fmt)
    out, err = capsys.readouterr()

    assert (quiet_code, quiet_err) == (0, "")
    assert (code, out) == (quiet_code, quiet_out)
    assert err.splitlines() == TWO_ENTRY_LINES


@pytest.mark.parametrize("fmt", ["text", "json"])
def test_vendored_copy_heartbeats_on_a_long_run(broker, tmp_path, vendor, fmt):
    """The isolated copy writes the same lines from its own ``main``: with its
    interval rewritten to zero every entry writes one, and stdout is still the
    report the unmodified copy prints."""
    manifest = _two_entry_manifest(broker, tmp_path)
    eager = _vendored_with_interval(tmp_path, 0.0)

    code, out, err = _run_vendored(eager, manifest, broker.base, fmt)
    quiet_code, quiet_out, quiet_err = _run_vendored(vendor, manifest, broker.base, fmt)

    assert (code, quiet_code) == (0, 0)
    assert out == quiet_out
    assert err.splitlines() == TWO_ENTRY_LINES
    assert quiet_err == ""


@pytest.mark.parametrize("error", [OSError, ValueError])
def test_heartbeat_never_fails_a_verify_on_a_broken_stderr(
    broker, tmp_path, capsys, monkeypatch, error
):
    """A closed or unusable stderr (a bad file descriptor, a closed stream)
    must not turn a passing verify into a traceback: the lines are dropped and
    the report and exit code stand."""

    class Broken:
        def write(self, text: str) -> int:
            raise error("stderr is closed")

        def flush(self) -> None:
            pass

    manifest = _two_entry_manifest(broker, tmp_path)

    quiet_code = _verify("klt", manifest, "json")
    quiet_out, _ = capsys.readouterr()

    clock = FakeClock()
    monkeypatch.setattr(artifact_verify, "_clock", clock)
    _stepping_broker(monkeypatch, clock)
    monkeypatch.setattr(sys, "stderr", Broken())
    code = _verify("klt", manifest, "json")
    out, _ = capsys.readouterr()

    assert quiet_code == 0
    assert (code, out) == (quiet_code, quiet_out)


def test_heartbeat_precedes_the_error_envelope_on_stderr(
    broker, tmp_path, capsys, monkeypatch
):
    """A run that heartbeats and then hits a broker refusal leaves its lines
    ahead of the ``--format json`` error envelope: the envelope is intact from
    its first ``{`` and nothing reached stdout."""
    manifest = _two_entry_manifest(broker, tmp_path)
    refused = json.loads(manifest.read_text())["entries"][1]["sha256"]
    real = FakeBroker.answer
    clock = FakeClock()

    def refusing(self, op, body):
        if body["sha256"] == refused:
            return 403, {
                "error": "repo_firewalled",
                "message": "this repo is firewalled",
            }
        clock.now += 30.0
        return real(self, op, body)

    monkeypatch.setattr(artifact_verify, "_clock", clock)
    monkeypatch.setattr(FakeBroker, "answer", refusing)

    code = _verify("klt", manifest, "json")
    out, err = capsys.readouterr()

    assert (code, out) == (1, "")
    line, newline, envelope = err.partition("\n")
    assert line == TWO_ENTRY_LINES[0]
    assert newline
    assert json.loads(envelope)["error"]["code"] == "broker_refused"


def _vendored_argv(script: Path, manifest: Path, base: str, fmt: str) -> list[str]:
    return [
        sys.executable,
        "-I",
        "-S",
        str(script),
        str(manifest),
        "--broker",
        base,
        "--format",
        fmt,
    ]


def test_heartbeat_reaches_stderr_while_the_broker_hangs(broker, tmp_path, monkeypatch):
    """The reported failure, end to end: a run killed while it was still
    working left its stderr file empty. Here the broker never answers the
    second entry's fetch, and the vendored script's first heartbeat line is
    read off its stderr pipe while the process is still alive, with nothing
    yet on stdout."""
    manifest = _two_entry_manifest(broker, tmp_path)
    hung = json.loads(manifest.read_text())["entries"][1]["sha256"]
    release = threading.Event()
    real = Handler.do_GET

    def hanging(self):
        if urlsplit(self.path).path.endswith(hung):
            release.wait(20)
            return
        real(self)

    monkeypatch.setattr(Handler, "do_GET", hanging)
    eager = _vendored_with_interval(tmp_path, 0.0)
    proc = subprocess.Popen(
        _vendored_argv(eager, manifest, broker.base, "json"),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=eager.parent,
    )
    first_line: queue.Queue[str] = queue.Queue()
    threading.Thread(
        target=lambda: first_line.put(proc.stderr.readline()), daemon=True
    ).start()
    try:
        line = first_line.get(timeout=20)
        still_running = proc.poll() is None
    finally:
        release.set()
        proc.kill()
        out, _ = proc.communicate(timeout=20)

    assert line.strip() == TWO_ENTRY_LINES[0]
    assert still_running
    assert out == ""
