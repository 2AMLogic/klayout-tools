"""``klt artifact get MANIFEST --all -o DIR``: how a restore fails (issue
#9017), split out of ``test_artifact_restore.py`` to keep that file under its
per-file size ratchet ceiling (issue #5464). Nothing unverified ever lands.

- an entry that **fails its own check** -- the fetched bytes do not re-hash
  to the manifest's digest, the broker key's or the entry's size -- is
  recorded, nothing is written for it, and the run goes on (exit ``3``);
- a whole-run refusal **before any fetch**: a manifest ``name`` that would
  escape the output directory, two entries with different digests claiming
  one file, an output path that cannot be a directory (exit ``1``);
- an abort **at an entry**: a broker refusal, a rate limit that outlasted the
  retries, an unreachable broker, an unfetchable kind, a file that cannot be
  written (exit ``1``). What was restored before it stays on disk, verified,
  so a re-run resumes.

They reuse ``test_artifact_restore``'s manifest helpers and, through them,
the fake broker of ``test_artifact_store``.
"""

from __future__ import annotations

import json
import os
import socket
from urllib.parse import urlsplit

import pytest

from klayout_tools import artifact_objects as store
from klayout_tools import artifact_verify as av
from test_artifact_restore import (
    FILES,
    RUN1,
    RUN2,
    SUMMARY,
    _entry,
    _manifest,
    _restore,
    _row,
    _statuses,
)
from test_artifact_store import Handler, _sha

# Fixtures pytest must find in *this* module's namespace: `broker` is requested
# by name below, `no_url_leak` is autouse (the secret-leak guard every
# artifact test runs under).
from test_artifact_store import broker as broker
from test_artifact_store import no_url_leak as no_url_leak


def _append(manifest, name, data, objects):
    """Add an entry for ``data`` (stored in ``objects``) to the manifest."""
    doc = json.loads(manifest.read_text())
    doc["entries"].append(_entry(name, data, objects))
    manifest.write_text(json.dumps(doc))


# --------------------------------------------------------------------------
# An entry fails its own check: recorded, nothing written, the run goes on
# --------------------------------------------------------------------------


def test_corrupted_bytes_leave_nothing_behind_and_the_run_goes_on(
    broker, tmp_path, capsys, monkeypatch
):
    manifest = _manifest(tmp_path, objects=broker.objects)
    tampered = _sha(FILES[RUN1])
    real = Handler.do_GET

    def do_GET(self):
        if urlsplit(self.path).path.endswith(tampered):
            self.fake.requests.append(("GET", tampered, {}))
            self._send(200, b"tampered bytes", "application/octet-stream")
            return
        real(self)

    monkeypatch.setattr(Handler, "do_GET", do_GET)
    out = tmp_path / "out"

    code, payload = _restore(manifest, out, capsys)

    assert code == 3
    assert (payload["status"], payload["failed_count"]) == ("failed", 1)
    assert payload["entries"] == [
        _row(RUN1, "hash_mismatch", out),
        _row(SUMMARY, "restored", out),
        _row(RUN2, "restored", out),
    ]
    assert not (out / RUN1).exists()  # the unverified bytes were never written
    assert not list(out.rglob(".klt-artifact-*"))  # and no temporary file remains
    assert (out / SUMMARY).read_bytes() == FILES[SUMMARY]


def test_a_size_that_disagrees_with_the_bytes_writes_nothing(broker, tmp_path, capsys):
    """The same check as for a single ``get``: the entry's ``size`` too."""
    manifest = _manifest(tmp_path, objects=broker.objects)
    doc = json.loads(manifest.read_text())
    doc["entries"][0]["size"] += 1
    manifest.write_text(json.dumps(doc))
    out = tmp_path / "out"

    code, payload = _restore(manifest, out, capsys)

    assert code == 3
    assert _statuses(payload) == ["size_mismatch", "restored", "restored"]
    assert not (out / RUN1).exists()
    assert not list(out.rglob(".klt-artifact-*"))


def test_a_broker_key_naming_another_digest_writes_nothing(broker, tmp_path, capsys):
    """The same check as for a single ``get``: the broker key's digest too."""
    manifest = _manifest(tmp_path, objects=broker.objects)
    broker.wrong_key = True
    out = tmp_path / "out"

    code, payload = _restore(manifest, out, capsys)

    assert code == 3
    assert _statuses(payload) == ["key_mismatch"] * 3
    assert not [p for p in out.rglob("*") if p.is_file()]


# --------------------------------------------------------------------------
# Refused before any fetch
# --------------------------------------------------------------------------


@pytest.mark.parametrize("shape", ["dotdot", "absolute", "symlink", "dir_symlink"])
def test_a_name_escaping_the_output_dir_refuses_before_any_fetch(
    broker, tmp_path, capsys, shape
):
    secret = tmp_path / "secret.txt"
    secret.write_bytes(b"secret bytes")
    names = {
        "dotdot": "../secret.txt",
        "absolute": str(secret),
        "symlink": "link.txt",  # the entry's own file is a link out
        "dir_symlink": "elsewhere/report.json",  # so is a parent of it
    }
    manifest = _manifest(
        tmp_path, {**FILES, names[shape]: b"secret bytes"}, broker.objects
    )
    out = tmp_path / "out"
    (out / "sim").mkdir(parents=True)
    if shape == "symlink":
        (out / "link.txt").symlink_to(secret)
    if shape == "dir_symlink":
        (out / "elsewhere").symlink_to(tmp_path, target_is_directory=True)

    code, error = _restore(manifest, out, capsys)

    assert code == 1
    assert error["error"]["code"] == "name_escapes_root"
    assert not broker.requests  # refused before any fetch
    assert not list(out.rglob("*.json"))  # and nothing was restored


def test_two_entries_with_one_name_and_different_digests_are_refused(
    broker, tmp_path, capsys
):
    manifest = _manifest(tmp_path, objects=broker.objects)
    _append(manifest, RUN1, b'{"run": 1, "edited": true}\n', broker.objects)
    out = tmp_path / "out"

    code, error = _restore(manifest, out, capsys)

    assert code == 1
    assert error["error"]["code"] == "duplicate_name"
    assert RUN1 in error["error"]["message"]
    assert not broker.requests and not out.exists()

    # Only the selected entries are compared: a prefix that excludes both.
    code, payload = _restore(manifest, out, capsys, "--prefix", "sim/run2/")
    assert code == 0 and _statuses(payload) == ["restored"]


def test_an_exact_duplicate_entry_is_not_a_conflict(broker, tmp_path, capsys):
    """Same ``name`` and same digest: the second entry finds the first one's
    verified file already in place."""
    manifest = _manifest(tmp_path, objects=broker.objects)
    _append(manifest, SUMMARY, FILES[SUMMARY], broker.objects)
    out = tmp_path / "out"

    code, payload = _restore(manifest, out, capsys)

    assert code == 0
    assert _statuses(payload) == ["restored", "restored", "restored", "present"]
    assert (out / SUMMARY).read_bytes() == FILES[SUMMARY]


def test_an_output_that_is_a_file_is_refused(broker, tmp_path, capsys):
    manifest = _manifest(tmp_path, objects=broker.objects)
    out = tmp_path / "out"
    out.write_bytes(b"not a directory")

    code, error = _restore(manifest, out, capsys)

    assert code == 1
    assert error["error"]["code"] == "write_failed"
    assert not broker.requests and out.read_bytes() == b"not a directory"


# --------------------------------------------------------------------------
# Aborted at an entry
# --------------------------------------------------------------------------


def test_an_output_path_that_cannot_be_written_fails_cleanly(broker, tmp_path, capsys):
    manifest = _manifest(tmp_path, objects=broker.objects)
    out = tmp_path / "out"
    (out / SUMMARY).mkdir(parents=True)  # a directory where the entry's file goes

    code, payload = _restore(manifest, out, capsys)

    assert code == 3  # without --force it is simply in the way
    assert _statuses(payload) == ["restored", "output_exists", "restored"]

    code, error = _restore(manifest, out, capsys, "--force")

    assert code == 1
    assert error["error"]["code"] == "write_failed"
    assert not list(out.rglob(".klt-artifact-*"))  # no temporary file left behind


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads chmod-000 files")
def test_an_unreadable_file_in_the_way_is_replaced_only_with_force(
    broker, tmp_path, capsys
):
    """A file that cannot be read cannot be shown to match its entry."""
    manifest = _manifest(tmp_path, objects=broker.objects)
    out = tmp_path / "out"
    assert _restore(manifest, out, capsys)[0] == 0
    (out / SUMMARY).chmod(0o000)

    code, payload = _restore(manifest, out, capsys)

    assert code == 3
    assert _statuses(payload) == ["present", "output_exists", "present"]

    code, payload = _restore(manifest, out, capsys, "--force")

    assert code == 0
    assert _statuses(payload) == ["present", "restored", "present"]
    assert (out / SUMMARY).read_bytes() == FILES[SUMMARY]


@pytest.mark.parametrize(
    ("refusal", "code"),
    [
        ((403, "repo_firewalled", "this repo is firewalled"), "broker_refused"),
        ((429, "rate_limited", "slow down"), "broker_rate_limited"),
    ],
)
def test_a_broker_refusal_aborts_the_run(
    broker, tmp_path, capsys, monkeypatch, refusal, code
):
    monkeypatch.setattr(av, "_sleep", lambda seconds: None)  # no real backoff
    manifest = _manifest(tmp_path, objects=broker.objects)
    broker.refuse["get"] = refusal
    out = tmp_path / "out"

    code_, error = _restore(manifest, out, capsys)

    assert code_ == 1
    assert error["error"]["code"] == code
    assert not [p for p in out.rglob("*") if p.is_file()]  # nothing written


def test_an_unreachable_broker_aborts_the_run(broker, tmp_path, capsys, monkeypatch):
    with socket.socket() as probe:  # a port nothing listens on
        probe.bind(("127.0.0.1", 0))
        closed = probe.getsockname()[1]
    monkeypatch.setenv(store.ENV_BROKER, f"http://127.0.0.1:{closed}")
    manifest = _manifest(tmp_path, objects=broker.objects)

    code, error = _restore(manifest, tmp_path / "out", capsys)

    assert code == 1
    assert error["error"]["code"] == "broker_unreachable"


def test_an_unfetchable_kind_aborts_at_that_entry(broker, tmp_path, capsys):
    manifest = _manifest(tmp_path, objects=broker.objects)
    doc = json.loads(manifest.read_text())
    doc["entries"][1]["kind"] = "log"
    manifest.write_text(json.dumps(doc))
    out = tmp_path / "out"

    code, error = _restore(manifest, out, capsys)

    assert code == 1
    assert error["error"]["code"] == "bad_kind"  # as for a single-object get
    assert (out / RUN1).is_file()  # restored before the refusal, and verified
    assert not (out / RUN2).exists()  # the run stopped there
