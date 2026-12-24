"""``klt artifact get``: a local write that fails partway through a download is
``write_failed``, not ``transfer_failed`` (issue #10465).

Both forms of ``get`` stream an object into a ``.klt-artifact-*.part`` file
beside the destination. The loop that reads the response also calls the
file's ``write``, inside its own transport-error handler, so a disk that
filled on the second chunk was reported as ``presigned GET transfer failed:
OSError``: a network-shaped code for a local fault, naming neither the file
nor the reason. A caller that retries on ``transfer_failed`` retried for
nothing.

The two failures are injected at different seams, so each test can only be
one of them. The disk fails at the ``.part`` handle ``fetch_to`` opens, over
the real loopback transport; the connection fails at the presigned GET's
response, over a real file. The object is three ``_CHUNK`` reads long and
each fault fires on the second, after one chunk has gone through. ``klt sta``
fetches its stored inputs through the same ``fetch_to``, so one case checks
the code it quotes. The broker fixtures come from ``test_artifact_store``,
which sits at its file-size ceiling.
"""

from __future__ import annotations

import errno
import io
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

import pytest

from klayout_tools import artifact_objects as store
from klayout_tools import artifact_verify as av
from klayout_tools._sta_artifact_inputs import FETCH_SUBDIR, StoredInputs
from klayout_tools.post_route_sta_errors import PostRouteStaError
from test_artifact_store import REPO, FakeBroker, _key, _run, _sha

# Fixtures pytest must find in *this* module's namespace: `broker` is requested
# by name below, `no_url_leak` is autouse (the secret-leak guard every
# artifact test runs under).
from test_artifact_store import broker as broker
from test_artifact_store import no_url_leak as no_url_leak

CHUNK = 1 << 14
DATA = bytes(range(256)) * 160  # read as 16384, 16384 and 8192 bytes
SHA256 = _sha(DATA)
NAME = "sim/run1/wave.raw"
ORIGINAL = b"the earlier output\n"
PRODUCER = {"tool": "klt", "version": "0", "loom.repo": REPO, "commit": None}
NO_SPACE = os.strerror(errno.ENOSPC)
FORMS = ["single", "all"]
FORMATS = ["json", "text"]


@pytest.fixture(autouse=True)
def small_chunks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(av, "_CHUNK", CHUNK)


def _stage(form: str, broker: FakeBroker, tmp_path: Path) -> tuple[list[str], Path]:
    """Store ``DATA`` and put an earlier file where ``get`` would restore it.
    Returns the ``get --force`` argv of ``form`` and that file: ``OUT`` for
    the single-object form, the entry's file under ``DIR`` for ``--all``."""
    key = _key(REPO, SHA256)
    broker.objects[key] = DATA
    out = tmp_path / "out"
    dest = out / NAME
    dest.parent.mkdir(parents=True)
    dest.write_bytes(ORIGINAL)
    if form == "single":
        ref, target = SHA256, ["-o", str(dest), "--repo", REPO]
    else:
        entry = store.build_entry(
            sha256=SHA256,
            size=len(DATA),
            kind="evidence",
            producer=PRODUCER,
            uri=f"artifact:{key}",
            name=NAME,
        )
        manifest = tmp_path / "artifacts.manifest.json"
        manifest.write_text(json.dumps({"schema_version": 1, "entries": [entry]}))
        ref, target = str(manifest), ["--all", "-o", str(out)]
    return ["artifact", "get", ref, *target, "--force"], dest


class _Part:
    """A ``.part`` handle on a disk with ``room`` for that many writes
    (``None``: no limit). A write within the room goes to the real file; every
    later one is ``ENOSPC``. With ``close_fails`` the close is refused as
    well, as a buffered file's is when flushing what it still holds meets the
    same full disk. ``writes`` is the size of each write attempted."""

    def __init__(self, handle: Any, room: int | None, close_fails: bool) -> None:
        self._handle = handle
        self._room = room
        self._close_fails = close_fails
        self.writes: list[int] = []

    def write(self, chunk: bytes) -> int:
        self.writes.append(len(chunk))
        if self._room is not None and len(self.writes) > self._room:
            raise OSError(errno.ENOSPC, NO_SPACE)
        return self._handle.write(chunk)

    def close(self) -> None:
        self._handle.close()
        if self._close_fails:
            raise OSError(errno.ENOSPC, NO_SPACE)

    def __enter__(self) -> _Part:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()


def _watch_parts(
    monkeypatch: pytest.MonkeyPatch, room: int | None, close_fails: bool = False
) -> list[_Part]:
    """Put every file opened for binary writing through :class:`_Part`, and
    return the handles as they are opened. ``get`` opens one: its ``.part``."""
    opened: list[_Part] = []
    real = os.fdopen

    def fdopen(fd: int, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        handle = real(fd, mode, *args, **kwargs)
        if mode != "wb":
            return handle
        opened.append(_Part(handle, room, close_fails))
        return opened[-1]

    monkeypatch.setattr(os, "fdopen", fdopen)
    return opened


def _reset_on_second_read(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Make the presigned GET's response serve one read and reset the
    connection on the next. Returns the sizes of the reads it served. The
    broker's own JSON calls, on their shorter timeout, are left alone."""
    served: list[int] = []
    real = av._connection

    class Response:
        def __init__(self, response: Any) -> None:
            self._response = response
            self.status = response.status

        @property
        def length(self) -> int | None:
            """What is still unread, counted down by the real response."""
            return self._response.length

        def read(self, amt: int) -> bytes:
            if served:
                raise ConnectionResetError(
                    errno.ECONNRESET, os.strerror(errno.ECONNRESET)
                )
            chunk = self._response.read(amt)
            served.append(len(chunk))
            return chunk

    class Connection:
        def __init__(self, conn: Any) -> None:
            self._conn = conn

        def request(self, *args: Any, **kwargs: Any) -> None:
            self._conn.request(*args, **kwargs)

        def getresponse(self) -> Response:
            return Response(self._conn.getresponse())

        def close(self) -> None:
            self._conn.close()

    def connection(parts: Any, timeout: float) -> Any:
        conn = real(parts, timeout)
        return Connection(conn) if timeout == av.TRANSFER_TIMEOUT_S else conn

    monkeypatch.setattr(av, "_connection", connection)
    return served


def _assert_nothing_changed(dest: Path) -> None:
    """The earlier file keeps its bytes and no ``.part`` file is left by it."""
    assert dest.read_bytes() == ORIGINAL
    assert [path.name for path in dest.parent.iterdir()] == [dest.name]


@pytest.mark.parametrize("fmt", FORMATS)
@pytest.mark.parametrize("form", FORMS)
def test_a_disk_that_fills_on_the_second_write_is_write_failed(
    form, fmt, broker, tmp_path, capsys, monkeypatch
):
    argv, dest = _stage(form, broker, tmp_path)
    opened = _watch_parts(monkeypatch, room=1)

    code, out, err = _run([*argv, "--format", fmt], capsys)

    message = f"cannot write {dest}: {NO_SPACE}"
    assert (code, out) == (1, "")
    if fmt == "json":
        error = json.loads(err)["error"]
        assert (error["code"], error["message"]) == ("write_failed", message)
    else:
        assert err == f"klt artifact get: {message}\n"
    # The first chunk reached the temporary file; the second write was refused.
    [part] = opened
    assert part.writes == [CHUNK, CHUNK]
    _assert_nothing_changed(dest)


@pytest.mark.parametrize("form", FORMS)
def test_a_close_that_fails_as_well_does_not_replace_the_write_failure(
    form, broker, tmp_path, capsys, monkeypatch
):
    argv, dest = _stage(form, broker, tmp_path)
    _watch_parts(monkeypatch, room=1, close_fails=True)

    code, out, err = _run([*argv, "--format", "json"], capsys)

    error = json.loads(err)["error"]
    assert (code, out, error["code"]) == (1, "", "write_failed")
    assert error["message"] == f"cannot write {dest}: {NO_SPACE}"
    _assert_nothing_changed(dest)


@pytest.mark.parametrize("form", FORMS)
def test_a_connection_reset_on_the_second_read_is_still_transfer_failed(
    form, broker, tmp_path, capsys, monkeypatch
):
    argv, dest = _stage(form, broker, tmp_path)
    opened = _watch_parts(monkeypatch, room=None)
    served = _reset_on_second_read(monkeypatch)

    code, out, err = _run([*argv, "--format", "json"], capsys)

    error = json.loads(err)["error"]
    assert (code, out, error["code"]) == (1, "", "transfer_failed")
    assert error["message"] == "presigned GET transfer failed: ConnectionResetError"
    # One chunk was read and the file took it: the transport is what failed.
    [part] = opened
    assert (served, part.writes) == ([CHUNK], [CHUNK])
    _assert_nothing_changed(dest)


def test_a_stream_output_names_the_temporary_file(broker, tmp_path, monkeypatch):
    """``-o -`` has no destination file. What could not be written is the
    temporary file in the system temp directory, so the error names that."""
    broker.objects[_key(REPO, SHA256)] = DATA
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    _watch_parts(monkeypatch, room=1)
    stream = io.BytesIO()
    target = store.FetchTarget(kind="evidence", repo=REPO, sha256=SHA256)

    with pytest.raises(store.ArtifactError) as raised:
        store.fetch_to(store.resolve_broker(None), target, stream)

    assert raised.value.code == "write_failed"
    part = rf"{re.escape(str(scratch))}/\.klt-artifact-\S+\.part"
    assert re.fullmatch(f"cannot write {part}: {NO_SPACE}", str(raised.value))
    assert stream.getvalue() == b""
    assert list(scratch.iterdir()) == []


def test_klt_sta_quotes_write_failed_for_a_stored_input(broker, tmp_path, monkeypatch):
    """``klt sta`` refuses a stored input it cannot fetch with the artifact
    client's code, so a disk that fills under its scratch copy is not reported
    there as a failed download either."""
    uri = f"artifact:{_key(REPO, SHA256)}"
    broker.objects[_key(REPO, SHA256)] = DATA
    _watch_parts(monkeypatch, room=1)

    with StoredInputs(str(tmp_path)) as inputs, pytest.raises(PostRouteStaError) as e:
        inputs.fetch("spef", uri)

    copy = tmp_path / FETCH_SUBDIR / f"{SHA256}.spef"
    assert str(e.value) == (
        f"request.spef: cannot use {uri} (write_failed): "
        f"cannot write {copy}: {NO_SPACE}"
    )
    assert list(copy.parent.iterdir()) == []
