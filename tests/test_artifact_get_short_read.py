"""``klt artifact get`` and ``verify``: a download the store cuts short is a
transfer failure, not an integrity failure (issue #10474).

When the store closes its connection cleanly before the announced
``Content-Length`` has arrived, ``http.client`` ends the read without raising.
The fetched bytes then failed the digest check, so the caller was told
``hash_mismatch`` -- corruption or tampering, which nobody retries -- about a
download that was only short and that the next run would complete.
``artifact_verify._transfer`` now compares what arrived with what the store
announced, and a short body is ``transfer_failed`` before any integrity check
sees it.

Three callers read through that loop, and each is pinned here:

- a single ``get -o OUT`` exits ``1``; an existing ``OUT`` keeps its bytes and
  no temporary file is left;
- ``get --all`` stops at the short entry with exit ``1`` (it used to record a
  ``hash_mismatch`` row, carry on and exit ``3``): the entries before it stay
  restored, the ones after it are not asked for, and a re-run resumes;
- ``verify``, from ``klt`` and from the standalone module alike, stops there
  with exit ``1`` too, where it used to report a ``hash_mismatch`` row.

A complete body is still judged by its digest, so tampered bytes of the right
length are ``hash_mismatch`` as before. Only a download is checked: an
upload's ``200`` is the store's whole answer, and nothing reads the body that
follows it.

The fake store answers in HTTP/1.0, so a handler that announces a length,
writes fewer bytes and returns produces the clean close. The fixtures come
from ``test_artifact_store``, which sits at its file-size ceiling and so
cannot take these cases itself.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from klayout_tools import artifact_verify as av
from test_artifact_restore import (
    FILES,
    RUN1,
    RUN2,
    SUMMARY,
    _fetches,
    _manifest,
    _restore,
    _statuses,
)
from test_artifact_store import REPO, Handler, _key, _put, _run, _sha

# Fixtures pytest must find in *this* module's namespace: `broker` and `report`
# are requested by name below, `sleeps` records any retry backoff, and
# `no_url_leak` is autouse (the secret-leak guard every artifact test is under).
from test_artifact_store import broker as broker
from test_artifact_store import no_url_leak as no_url_leak
from test_artifact_store import report as report
from test_artifact_store import sleeps as sleeps

#: The client's read size here, so :data:`PAYLOAD` arrives in three reads and a
#: cut can fall before the first, inside one, or exactly between two.
_READ = 1024
PAYLOAD = bytes(range(256)) * 12
#: How many bytes of :data:`PAYLOAD` the store sends before it closes.
CUTS = [0, 1, _READ, 2500, len(PAYLOAD) - 1]
#: What an output path holds before the run, and must still hold after it.
STALE = b"what was there before\n"


@pytest.fixture(autouse=True)
def small_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(av, "_CHUNK", _READ)


def _cut_short(monkeypatch: pytest.MonkeyPatch, data: bytes, sent: int) -> None:
    """Make the store answer the download of ``data`` with ``200`` and the
    object's true ``Content-Length``, send only its first ``sent`` bytes, and
    close the connection cleanly. Every other download is served whole."""
    digest = _sha(data)
    real = Handler.do_GET

    def do_GET(self: Handler) -> None:
        key = self._object_key()
        if key is None or not key.endswith(digest):
            real(self)
            return
        self.fake.requests.append(("GET", key, {}))
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data[:sent])

    monkeypatch.setattr(Handler, "do_GET", do_GET)


def _assert_short_read(error: dict[str, Any], sent: int, announced: int) -> None:
    """The envelope's ``error`` names a transfer cut short, with its counts,
    after the one attempt a download gets."""
    assert error["code"] == "transfer_failed"
    assert error["message"] == (
        f"presigned GET transfer failed: short read, got {sent} of {announced} bytes"
    )
    assert error["attempts"] == 1


# --------------------------------------------------------------------------
# A single get
# --------------------------------------------------------------------------


@pytest.mark.parametrize("sent", CUTS)
def test_a_get_cut_short_is_a_transfer_failure_and_writes_nothing(
    broker, tmp_path, capsys, monkeypatch, sent
):
    digest = _sha(PAYLOAD)
    broker.objects[_key(REPO, digest)] = PAYLOAD
    _cut_short(monkeypatch, PAYLOAD, sent)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    out_path = out_dir / "fetched.bin"
    out_path.write_bytes(STALE)

    code, _, err = _run(
        [
            "artifact",
            "get",
            digest,
            "--repo",
            REPO,
            "-o",
            str(out_path),
            "--force",
            "--format",
            "json",
        ],
        capsys,
    )

    assert code == 1
    _assert_short_read(json.loads(err)["error"], sent, len(PAYLOAD))
    assert out_path.read_bytes() == STALE  # --force replaces only with verified bytes
    assert [p.name for p in out_dir.iterdir()] == ["fetched.bin"]  # no .part file
    assert _fetches(broker) == [_key(REPO, digest)]  # asked once: a GET is not retried


def test_tampered_bytes_of_the_right_length_are_still_a_hash_mismatch(
    broker, tmp_path, capsys
):
    """The length check passes a complete body on to the integrity check."""
    digest = _sha(PAYLOAD)
    broker.objects[_key(REPO, digest)] = PAYLOAD[::-1]  # all of it, and all wrong
    out_dir = tmp_path / "out"
    out_dir.mkdir()

    code, _, err = _run(
        [
            "artifact",
            "get",
            digest,
            "--repo",
            REPO,
            "-o",
            str(out_dir / "fetched.bin"),
            "--format",
            "json",
        ],
        capsys,
    )

    assert code == 1
    error = json.loads(err)["error"]
    assert error["code"] == "hash_mismatch"
    assert error["observed_sha256"] == _sha(PAYLOAD[::-1])
    assert list(out_dir.iterdir()) == []


# --------------------------------------------------------------------------
# get --all: the run stops at the short entry, and a re-run resumes
# --------------------------------------------------------------------------


def test_a_short_entry_stops_get_all_and_a_rerun_resumes(
    broker, tmp_path, capsys, monkeypatch
):
    manifest = _manifest(tmp_path, objects=broker.objects)
    whole = Handler.do_GET
    _cut_short(monkeypatch, FILES[SUMMARY], 5)
    out = tmp_path / "out"
    (out / SUMMARY).parent.mkdir(parents=True)
    (out / SUMMARY).write_bytes(STALE)

    code, payload = _restore(manifest, out, capsys, "--force")

    assert code == 1  # not 3: the run did not complete
    _assert_short_read(payload["error"], 5, len(FILES[SUMMARY]))
    assert (out / RUN1).read_bytes() == FILES[RUN1]  # restored before the failure
    assert (out / SUMMARY).read_bytes() == STALE  # the short entry's file is untouched
    assert not (out / RUN2).exists()  # the entry after it was never asked for
    assert _fetches(broker) == [
        _key(REPO, _sha(FILES[name])) for name in (RUN1, SUMMARY)
    ]
    assert not list(out.rglob(".klt-artifact-*"))  # and no temporary file remains

    monkeypatch.setattr(Handler, "do_GET", whole)  # the store answers in full again
    code, payload = _restore(manifest, out, capsys, "--force")

    assert code == 0
    assert _statuses(payload) == ["present", "restored", "restored"]
    assert (out / SUMMARY).read_bytes() == FILES[SUMMARY]


# --------------------------------------------------------------------------
# verify reads through the same loop
# --------------------------------------------------------------------------


@pytest.mark.parametrize("entry_point", ["klt", "standalone"])
def test_a_short_entry_stops_verify_with_a_transfer_failure(
    broker, tmp_path, capsys, monkeypatch, entry_point
):
    manifest = _manifest(tmp_path, objects=broker.objects)
    _cut_short(monkeypatch, FILES[SUMMARY], 5)

    if entry_point == "klt":
        code, out, err = _run(
            ["artifact", "verify", str(manifest), "--format", "json"], capsys
        )
    else:
        code = av.main([str(manifest), "--broker", broker.base, "--format", "json"])
        out, err = capsys.readouterr()
        assert "fake0secret" not in out + err

    assert code == 1  # not 3 with a hash_mismatch row: nothing was shown corrupt
    assert out == ""
    _assert_short_read(json.loads(err)["error"], 5, len(FILES[SUMMARY]))
    assert _fetches(broker) == [
        _key(REPO, _sha(FILES[name])) for name in (RUN1, SUMMARY)
    ]


# --------------------------------------------------------------------------
# Only a download is checked
# --------------------------------------------------------------------------


def test_an_upload_is_not_judged_by_the_length_of_its_acknowledgement(
    broker, report, tmp_path, capsys, monkeypatch, sleeps
):
    """A PUT's ``200`` is the store's answer and nothing reads the body after
    it, so an acknowledgement cut short neither fails the upload nor has the
    file sent again."""
    real = Handler.do_PUT

    def do_PUT(self: Handler) -> None:
        def cut_ack(status: int, body: bytes, ctype: str = "") -> None:
            self.send_response(status)
            self.send_header("Content-Length", "64")
            self.end_headers()
            self.wfile.write(b"cut")

        self._send = cut_ack  # type: ignore[method-assign]
        real(self)

    monkeypatch.setattr(Handler, "do_PUT", do_PUT)

    code, payload = _put(report, tmp_path / "m.json", capsys)

    assert code == 0
    assert payload["objects"][0]["uploaded"] is True
    assert [method for method, _, _ in broker.requests if method == "PUT"] == ["PUT"]
    assert sleeps == []
    assert broker.objects == {
        _key(REPO, _sha(report.read_bytes())): report.read_bytes()
    }
