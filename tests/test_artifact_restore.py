"""``klt artifact get MANIFEST --all -o DIR``: the whole-manifest restore
(issue #9017).

The single-object ``get`` restores one object per process, so bringing back a
run's N stored outputs was N interpreter starts and a hand-rolled loop over
the manifest. ``--all`` restores every selected entry at its manifest
``name`` under ``DIR`` in one process, through one broker client, and keeps
the single-object guarantee per entry: nothing unverified is written. The
failure modes live in ``test_artifact_restore_refusals.py`` (the file-size
ratchet, issue #5464).

The broker fixtures and helpers come from ``test_artifact_store`` (a top-level
module: ``tests/`` has no ``__init__.py``), which sits at its file-size
ceiling and so cannot take these cases itself.
"""

from __future__ import annotations

import hashlib
import json
import socket
from pathlib import Path
from typing import Any

import pytest

from klayout_tools import artifact_objects as store
from klayout_tools import artifact_verify as av
from klayout_tools.cli import main
from test_artifact_store import REPO, FakeBroker, _key, _run, _sha

# Fixtures pytest must find in *this* module's namespace: `broker` is requested
# by name below, `no_url_leak` is autouse (the secret-leak guard every
# artifact test runs under).
from test_artifact_store import broker as broker
from test_artifact_store import no_url_leak as no_url_leak

PRODUCER = {"tool": "klt", "version": "0", "loom.repo": REPO, "commit": None}
RUN1 = "sim/run1/report.json"
SUMMARY = "sim/run1/summary.json"
RUN2 = "sim/run2/report.json"
FILES: dict[str | None, bytes] = {
    RUN1: b'{"run": 1}\n',
    SUMMARY: b'{"worst": -86.4}\n',
    RUN2: b'{"run": 2, "x": [1, 2, 3]}\n',
}
ORPHAN = b'{"orphan": true}\n'
BYTES = {**FILES, None: ORPHAN}


def _entry(name: str | None, data: bytes, objects: dict[str, bytes]) -> dict[str, Any]:
    """A manifest entry for ``data``, which is also placed in the store."""
    sha256 = _sha(data)
    objects[_key(REPO, sha256)] = data
    return store.build_entry(
        sha256=sha256,
        size=len(data),
        kind="evidence",
        producer=PRODUCER,
        uri=f"artifact:{_key(REPO, sha256)}",
        name=name,
    )


def _manifest(tmp_path: Path, files=FILES, objects=None) -> Path:
    """A manifest naming ``files`` (name -> bytes; a ``None`` name is an entry
    with no name), each object stored in ``objects`` when given."""
    stored = objects if objects is not None else {}
    entries = [_entry(name, data, stored) for name, data in files.items()]
    path = tmp_path / "artifacts.manifest.json"
    path.write_text(json.dumps({"schema_version": 1, "entries": entries}))
    return path


def _row(name: str | None, status: str, out: Path) -> dict[str, Any]:
    """The report row ``--format json`` gives that entry."""
    data = BYTES[name]
    return {
        "sha256": _sha(data),
        "name": name,
        "size": len(data),
        "status": status,
        "path": str(out / name) if name else None,
    }


def _argv(ref, out, *extra: str, fmt: str = "json") -> list[str]:
    return ["artifact", "get", str(ref), "-o", str(out), "--format", fmt, *extra]


def _restore(manifest: Path, out: Path, capsys, *extra: str, fmt: str = "json"):
    """A ``--all`` run: the parsed report (or error envelope); text as is."""
    code, out_text, err = _run(_argv(manifest, out, "--all", *extra, fmt=fmt), capsys)
    if fmt == "text":
        return code, out_text
    return code, json.loads(out_text if code in (0, 3) else err)


def _statuses(payload: dict[str, Any]) -> list[str]:
    return [entry["status"] for entry in payload["entries"]]


def _fetches(broker: FakeBroker) -> list[str]:
    """The object downloads asked of the store, in order."""
    return [key for method, key, _ in broker.requests if method == "GET"]


def test_all_restores_every_entry_at_its_manifest_name(broker, tmp_path, capsys):
    manifest = _manifest(tmp_path, objects=broker.objects)
    out = tmp_path / "restored"

    code, payload = _restore(manifest, out, capsys)

    assert code == 0
    assert payload == {
        "schema_version": 1,
        "status": "ok",
        "manifest": str(manifest),
        "output": str(out),
        "entry_count": 3,
        "failed_count": 0,
        "entries": [_row(name, "restored", out) for name in FILES],
    }
    assert (
        list(payload)
        == (
            "schema_version status manifest output entry_count failed_count entries"
        ).split()
    )
    assert list(payload["entries"][0]) == "sha256 name size status path".split()
    for name, data in FILES.items():
        assert (out / name).read_bytes() == data  # parents created, full name kept


class OfflineClient:
    """The offline CI seam of ``test_artifact_verify``: an in-process broker
    stand-in with the ``BrokerClient`` surface a fetch needs, counting its
    fetches and answering a missing object the way the broker does (404)."""

    def __init__(self, objects: dict[str, bytes]) -> None:
        self.objects = objects
        self.fetches: list[str] = []

    def fetch_into(self, target, sink):
        data = self.objects.get(target.sha256)
        if data is None:
            raise store.ArtifactError(
                "artifact broker refused get (HTTP 404): not_found: no such object",
                "broker_refused",
                {
                    "broker_status": 404,
                    "broker_error": "not_found",
                    "broker_message": "no such object",
                },
            )
        self.fetches.append(target.sha256)
        if sink is not None:
            sink(data)
        return {
            "key": target.key,
            "sha256": hashlib.sha256(data).hexdigest(),
            "size": len(data),
        }


def test_one_client_serves_every_entry_and_no_socket_is_opened(
    tmp_path, monkeypatch, capsys
):
    manifest = _manifest(tmp_path)
    client = OfflineClient({_sha(data): data for data in FILES.values()})
    resolved: list = []

    def resolve(explicit):
        resolved.append(explicit)
        return client

    def no_sockets(*args, **kwargs):
        raise AssertionError("a socket was opened by the offline seam")

    monkeypatch.setattr(store, "resolve_broker", resolve)
    monkeypatch.setattr(socket, "socket", no_sockets)
    monkeypatch.setattr(socket, "create_connection", no_sockets)

    code, payload = _restore(manifest, tmp_path / "out", capsys)

    assert code == 0 and payload["status"] == "ok"
    assert len(resolved) == 1  # one client for N entries
    assert client.fetches == [entry["sha256"] for entry in payload["entries"]]


def test_a_second_run_fetches_only_what_is_not_already_present(
    broker, tmp_path, capsys
):
    manifest = _manifest(tmp_path, objects=broker.objects)
    out = tmp_path / "out"
    assert _restore(manifest, out, capsys)[0] == 0
    assert len(_fetches(broker)) == 3
    # The second pass of an interrupted restore: two of the three never landed.
    (out / RUN1).unlink()
    (out / RUN2).unlink()
    broker.requests.clear()

    code, payload = _restore(manifest, out, capsys)

    assert code == 0
    assert payload["entries"] == [
        _row(RUN1, "restored", out),
        _row(SUMMARY, "present", out),
        _row(RUN2, "restored", out),
    ]
    assert _fetches(broker) == [  # the matching file cost no round trip
        _key(REPO, _sha(FILES[RUN1])),
        _key(REPO, _sha(FILES[RUN2])),
    ]


def test_a_mismatching_file_is_replaced_only_with_force(broker, tmp_path, capsys):
    manifest = _manifest(tmp_path, objects=broker.objects)
    out = tmp_path / "out"
    mine = out / SUMMARY
    mine.parent.mkdir(parents=True)
    mine.write_bytes(b"mine, not the stored bytes")

    code, payload = _restore(manifest, out, capsys)

    assert code == 3
    assert _statuses(payload) == ["restored", "output_exists", "restored"]
    assert mine.read_bytes() == b"mine, not the stored bytes"  # untouched
    assert _key(REPO, _sha(FILES[SUMMARY])) not in _fetches(broker)  # not fetched

    code, payload = _restore(manifest, out, capsys, "--force")

    assert code == 0
    assert _statuses(payload) == ["present", "restored", "present"]
    assert mine.read_bytes() == FILES[SUMMARY]


def test_a_missing_object_is_recorded_and_the_run_goes_on(broker, tmp_path, capsys):
    manifest = _manifest(tmp_path, objects=broker.objects)
    del broker.objects[_key(REPO, _sha(FILES[RUN2]))]
    out = tmp_path / "out"

    code, payload = _restore(manifest, out, capsys)

    assert code == 3
    assert payload["entries"] == [
        _row(RUN1, "restored", out),
        _row(SUMMARY, "restored", out),
        _row(RUN2, "missing", out),
    ]
    assert not (out / RUN2).exists()


@pytest.mark.parametrize("fmt", ["text", "json"])
def test_a_short_restore_leaves_stderr_empty(broker, tmp_path, capsys, fmt):
    manifest = _manifest(tmp_path, objects=broker.objects)

    code = main(_argv(manifest, tmp_path / "out", "--all", fmt=fmt))
    out, err = capsys.readouterr()

    assert (code, err) == (0, "")
    assert out


def test_a_long_restore_heartbeats_on_stderr_only(
    broker, tmp_path, capsys, monkeypatch
):
    """As for ``verify`` (#8985): each broker call costs 30 s of fake time, so
    a line follows every entry -- on stderr, stdout and the exit code being
    those of the same restore on the real clock."""
    manifest = _manifest(tmp_path, objects=broker.objects)
    quiet, slow = tmp_path / "quiet", tmp_path / "slow"

    quiet_code = main(_argv(manifest, quiet, "--all"))
    quiet_out, quiet_err = capsys.readouterr()

    clock = [0.0]
    real = FakeBroker.answer

    def slow_answer(self, op, body):
        clock[0] += 30.0
        return real(self, op, body)

    monkeypatch.setattr(av, "_clock", lambda: clock[0])
    monkeypatch.setattr(FakeBroker, "answer", slow_answer)
    code = main(_argv(manifest, slow, "--all"))
    out, err = capsys.readouterr()

    assert (quiet_code, quiet_err) == (0, "")
    assert code == 0
    assert out == quiet_out.replace(str(quiet), str(slow))
    assert err.splitlines() == [
        f"klt artifact get: {done} of 3 entries restored" for done in (1, 2, 3)
    ]


def test_text_output_is_one_line_per_entry_and_a_summary(broker, tmp_path, capsys):
    manifest = _manifest(tmp_path, objects=broker.objects)
    out = tmp_path / "out"

    code, text = _restore(manifest, out, capsys, fmt="text")

    assert code == 0
    assert text.splitlines() == [
        *(f"restored       {_sha(data)}  {name}" for name, data in FILES.items()),
        f"{manifest} -> {out}: ok (0 of 3 failed)",
    ]


# --------------------------------------------------------------------------
# Selection
# --------------------------------------------------------------------------


def test_prefix_restores_only_matching_entries_at_their_full_names(
    broker, tmp_path, capsys
):
    manifest = _manifest(tmp_path, objects=broker.objects)
    out = tmp_path / "out"

    code, payload = _restore(manifest, out, capsys, "--prefix", "sim/run1/")

    assert code == 0
    assert payload["entries"] == [
        _row(RUN1, "restored", out),
        _row(SUMMARY, "restored", out),
    ]
    assert (payload["entry_count"], payload["failed_count"]) == (2, 0)
    assert (out / RUN1).is_file() and not (out / "sim/run2").exists()
    assert _fetches(broker) == [
        _key(REPO, _sha(FILES[RUN1])),
        _key(REPO, _sha(FILES[SUMMARY])),
    ]


def test_a_prefix_selects_by_name_so_an_unnamed_entry_does_not_match(
    broker, tmp_path, capsys
):
    manifest = _manifest(tmp_path, {**FILES, None: ORPHAN}, broker.objects)

    code, payload = _restore(manifest, tmp_path / "out", capsys, "--prefix", "sim/")

    assert code == 0
    assert _statuses(payload) == ["restored"] * 3


def test_an_entry_without_a_name_is_reported_and_counts_as_failed(
    broker, tmp_path, capsys
):
    manifest = _manifest(tmp_path, {**FILES, None: ORPHAN}, broker.objects)
    out = tmp_path / "out"

    code, payload = _restore(manifest, out, capsys)

    assert code == 3
    assert payload["entries"][-1] == _row(None, "no_name", out)
    assert (payload["entry_count"], payload["failed_count"]) == (4, 1)


@pytest.mark.parametrize(
    ("prefix", "files"),
    [
        (None, {}),  # an empty manifest
        ("sim/run9/", FILES),  # a prefix no name starts with
        ("SIM/", FILES),  # the comparison is case-sensitive
        ("report.json", FILES),  # and anchored at the start of the full name
    ],
)
def test_nothing_to_restore_is_an_error(broker, tmp_path, capsys, prefix, files):
    manifest = _manifest(tmp_path, files, broker.objects)
    out = tmp_path / "out"

    code, error = _restore(
        manifest, out, capsys, *(["--prefix", prefix] if prefix else [])
    )

    assert code == 1
    assert error["error"]["code"] == "entry_not_found"
    assert not broker.requests and not out.exists()


# --------------------------------------------------------------------------
# Usage, and the single-object forms left alone
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("ref", "to_stdout", "problem"),
    [
        ("MANIFEST#sim/run1/report.json", False, "#SELECTOR"),
        ("ab" * 32, False, "sha256"),
        ("artifact:evidence/acme__widgets/ab/" + "ab" * 32, False, "URI"),
        ("MANIFEST", True, "stdout"),
    ],
)
def test_all_usage_errors_exit_2(broker, tmp_path, capsys, ref, to_stdout, problem):
    manifest = _manifest(tmp_path, objects=broker.objects)

    code, out, err = _run(
        _argv(
            ref.replace("MANIFEST", str(manifest)),
            "-" if to_stdout else tmp_path,
            "--all",
        ),
        capsys,
    )

    assert (code, out) == (2, "")
    error = json.loads(err)["error"]
    assert error["command"] == "artifact get"
    assert problem in error["message"]
    assert not broker.requests  # refused before the broker was asked anything


@pytest.mark.parametrize("fmt", ["text", "json"])
@pytest.mark.parametrize("prefix", ["sim/", ""])
def test_prefix_without_all_is_a_usage_error(broker, tmp_path, capsys, fmt, prefix):
    manifest = _manifest(tmp_path, objects=broker.objects)

    code, out, err = _run(
        _argv(f"{manifest}#{RUN1}", tmp_path / "o", "--prefix", prefix, fmt=fmt), capsys
    )

    assert (code, out) == (2, "")
    assert "--prefix applies to --all only" in err
    assert err.startswith("klt artifact get:") == (fmt == "text")
    assert not broker.requests and not (tmp_path / "o").exists()


def test_without_all_a_manifest_still_restores_one_object(broker, tmp_path, capsys):
    """``--all`` is explicit: a multi-entry manifest without it is still the
    single-object form, and ``-o`` is never reinterpreted as a directory."""
    manifest = _manifest(tmp_path, objects=broker.objects)

    code, _, err = _run(_argv(manifest, tmp_path / "x"), capsys)

    assert code == 1
    assert json.loads(err)["error"]["code"] == "entry_not_found"
    assert not broker.requests and not (tmp_path / "x").exists()


def test_the_escape_check_is_the_one_verify_local_uses():
    from klayout_tools import artifact_restore
    from klayout_tools import artifact_verify_local as local

    assert artifact_restore.entry_path_under_root is local.entry_path_under_root
