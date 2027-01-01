"""``klt artifact test-store`` (issue #12467): what a consumer's test sees.

A repo whose scripts call ``klt artifact put``, ``get`` and ``verify`` tests
its failure handling against the packaged test store. These tests bite on the
three things that makes safe:

- every condition of the issue's table -- a refusal, a throttle, a missing or
  changed object, a wrong size or key, a failed or short download -- can be
  selected through the store's directory, and the exit code, ``error.code``
  and entry status are the ones the real client gives, because the real
  client is what runs;
- every report made against the test store says so, in JSON and in text, a
  failure to reach it included, and none carries ``mode: "store"``;
- a report from any other broker is unchanged.

The client runs in-process here (``main([...])``); the store is the packaged
server on a loopback port. ``test_artifact_test_store_processes.py`` runs the
same thing as separate processes, and ``test_artifact_test_store_server.py``
pins the server's own rules.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from klayout_tools import artifact_objects as store
from klayout_tools import artifact_test_store as ts
from klayout_tools import artifact_verify as av
from klayout_tools.cli import main
from test_artifact_store import _put as _put_to_fake
from test_artifact_store import broker as fake_broker  # noqa: F401  (a fixture)

REPO = "acme/widgets"
PAYLOAD = b'{"status": "clean"}\n'
#: Other bytes of the same length: a change only the digest can show.
TAMPERED = b'{"status": "dirty"}\n'
NOTICE = "test store: not evidence storage"


@pytest.fixture
def server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    for name in (store.ENV_BROKER, store.ENV_REPO, "LOOM_SWEEP_ID", "LOOM_REPO"):
        monkeypatch.delenv(name, raising=False)
    with ts.StoreServer(str(tmp_path / "store")) as running:
        yield running


@pytest.fixture(autouse=True)
def no_url_leak(caplog: pytest.LogCaptureFixture):
    caplog.set_level(logging.DEBUG)
    yield
    assert ts.SIGNATURE_PARAM not in caplog.text


class Run:
    """``klt artifact ...`` against the test store, in-process. No presigned
    URL may reach stdout or stderr, whatever the run's outcome."""

    def __init__(self, server: ts.StoreServer, capsys: pytest.CaptureFixture[str]):
        self.server = server
        self.capsys = capsys

    def __call__(self, *argv: str, broker: str | None = None) -> tuple[int, str, str]:
        code = main(["artifact", *argv, "--broker", broker or self.server.broker_url])
        out, err = self.capsys.readouterr()
        assert ts.SIGNATURE_PARAM not in out + err
        assert self.server._signature.split("=")[1] not in out + err
        return code, out, err

    def json(self, *argv: str, broker: str | None = None) -> tuple[int, dict[str, Any]]:
        """The run's one JSON document: a report on stdout, or the error
        envelope on stderr with stdout left empty."""
        code, out, err = self(*argv, "--format", "json", broker=broker)
        assert bool(out) != bool(err)
        assert bool(err) == (code == 1)
        return code, json.loads(out or err)


@pytest.fixture
def run(server: ts.StoreServer, capsys: pytest.CaptureFixture[str]) -> Run:
    return Run(server, capsys)


@pytest.fixture
def stored(server: ts.StoreServer, run: Run, tmp_path: Path) -> SimpleNamespace:
    """One object put into the test store, with its manifest."""
    source = tmp_path / "report.json"
    source.write_bytes(PAYLOAD)
    manifest = tmp_path / "artifacts.manifest.json"
    code, report = run.json(
        "put", str(source), "--manifest", str(manifest), "--repo", REPO
    )
    assert code == 0
    key = report["objects"][0]["key"]
    return SimpleNamespace(
        source=source,
        manifest=manifest,
        key=key,
        object=Path(server.directory, "objects", key),
        report=report,
    )


def _faults(server: ts.StoreServer, **faults: Any) -> None:
    Path(server.directory, "faults.json").write_text(json.dumps(faults))


def _wrong_manifest_size(stored: SimpleNamespace) -> None:
    manifest = json.loads(stored.manifest.read_text())
    manifest["entries"][0]["size"] += 1
    stored.manifest.write_text(json.dumps(manifest))


def _marked(document: dict[str, Any]) -> bool:
    """Whether a report, or an error envelope, says it is a test store's."""
    return document.get("error", document).get("test_store") is True


def _outcome(code: int, document: dict[str, Any]) -> tuple[int, str]:
    """The exit code with what names the outcome at that code: the error
    code at 1, the entry's status at 3, the report's status at 0."""
    if code == 1:
        return code, document["error"]["code"]
    if code == 3:
        return code, document["entries"][0]["status"]
    return code, document["status"]


Condition = Callable[[ts.StoreServer, SimpleNamespace], object]
#: The issue's table: how a test selects each condition, then what ``verify``
#: and ``get -o FILE`` must give.
CONDITIONS: dict[str, tuple[Condition, tuple[int, str], tuple[int, str]]] = {
    "healthy": (lambda server, stored: None, (0, "ok"), (0, "verified")),
    "nothing listening": (
        lambda server, stored: server.close(),
        (1, "broker_unreachable"),
        (1, "broker_unreachable"),
    ),
    "broker answers 403": (
        lambda server, stored: _faults(server, refuse={"status": 403}),
        (1, "broker_refused"),
        (1, "broker_refused"),
    ),
    "broker answers 429 every time": (
        lambda server, stored: _faults(server, refuse={"status": 429}),
        (1, "broker_rate_limited"),
        (1, "broker_rate_limited"),
    ),
    "object missing": (
        lambda server, stored: stored.object.unlink(),
        (3, "missing"),
        (1, "broker_refused"),
    ),
    "same-length content change": (
        lambda server, stored: stored.object.write_bytes(TAMPERED),
        (3, "hash_mismatch"),
        (1, "hash_mismatch"),
    ),
    "stat reports another size": (
        lambda server, stored: _faults(server, stat_size=len(PAYLOAD) + 1),
        (3, "size_mismatch"),
        (0, "verified"),
    ),
    "manifest entry has the wrong size": (
        lambda server, stored: _wrong_manifest_size(stored),
        (3, "size_mismatch"),
        (1, "size_mismatch"),
    ),
    "broker returns another key": (
        lambda server, stored: _faults(server, wrong_key=True),
        (3, "key_mismatch"),
        (1, "key_mismatch"),
    ),
    "store answers 500": (
        lambda server, stored: _faults(server, download_status=500),
        (1, "transfer_failed"),
        (1, "transfer_failed"),
    ),
    "store cuts the download short": (
        lambda server, stored: _faults(server, download_short=True),
        (1, "transfer_failed"),
        (1, "transfer_failed"),
    ),
}


@pytest.mark.parametrize("condition", CONDITIONS)
def test_each_condition_gives_the_real_clients_outcome_and_a_marked_report(
    server, run, stored, tmp_path, monkeypatch, condition
):
    select, verify, get = CONDITIONS[condition]
    slept: list[float] = []
    monkeypatch.setattr(av, "_sleep", slept.append)
    assert len(TAMPERED) == len(PAYLOAD)
    select(server, stored)

    code, report = run.json("verify", str(stored.manifest))
    assert _outcome(code, report) == verify
    output = tmp_path / "fetched.json"
    code, fetched = run.json("get", str(stored.manifest), "-o", str(output))
    assert _outcome(code, fetched) == get

    # No failed get wrote its output file, or left a temporary one behind.
    assert output.exists() == (get[0] == 0)
    assert not list(tmp_path.glob(".klt-artifact-*"))
    for document in (report, fetched):
        assert _marked(document)
        assert document["schema_version"] == 1
        assert document.get("mode") != "store"
    # A throttled call is retried at once: no backoff is waited out.
    assert set(slept) <= {0.0}


def test_a_verify_report_names_the_test_store_as_its_mode(run, stored):
    code, report = run.json("verify", str(stored.manifest))

    assert code == 0
    assert report["mode"] == "test_store"
    assert report["test_store"] is True
    # put and get reports have no mode: the flag alone marks them.
    assert stored.report["test_store"] is True
    assert "mode" not in stored.report


def test_verifying_one_selected_entry_is_marked_too(server, run, stored, tmp_path):
    """``verify MANIFEST#SELECTOR`` (issue #12452) is the same real check: its
    report, and its refusal of a selector naming no entry, are marked."""
    second = tmp_path / "second.json"
    second.write_bytes(b"a second object\n")
    code, _ = run.json(
        "put", str(second), "--manifest", str(stored.manifest), "--repo", REPO
    )
    assert code == 0
    stored.object.unlink()

    # The missing object is the other entry: the selected one alone is checked.
    code, report = run.json("verify", f"{stored.manifest}#second.json")
    assert (code, report["entry_count"]) == (0, 1)
    assert report["manifest"] == str(stored.manifest)
    assert (report["test_store"], report["mode"]) == (True, "test_store")

    code, report = run.json("verify", f"{stored.manifest}#report.json")
    assert _outcome(code, report) == (3, "missing")
    assert (report["test_store"], report["mode"]) == (True, "test_store")

    code, document = run.json("verify", f"{stored.manifest}#no-such-entry")
    assert _outcome(code, document) == (1, "entry_not_found")
    assert _marked(document)


def test_a_python_callers_verify_report_is_marked_too(server, stored):
    """The library functions, with no CLI around them to add the marker."""
    client = av.BrokerClient(server.broker_url)
    path = str(stored.manifest)

    for status in ("ok", "failed"):
        for report in (
            av.verify_manifest(client, path),
            store.verify_selected(client, path, "report.json"),
        ):
            assert report["status"] == status
            assert (report["test_store"], report["mode"]) == (True, "test_store")
        stored.object.write_bytes(TAMPERED)


def test_a_get_refused_over_an_existing_file_is_marked(
    server, run, stored, tmp_path, monkeypatch, capsys
):
    """``output_exists`` is met before anything is sent. It names the test store
    all the same, however the broker was given and whether or not it is up."""
    output = tmp_path / "fetched.json"
    output.write_text("already here")
    argv = ["get", str(stored.manifest), "-o", str(output)]
    message = f"{output} exists; pass --force to replace it"
    plain = {
        "command": "artifact get",
        "message": message,
        "code": "output_exists",
    }
    server.close()

    code, document = run.json(*argv)
    assert (code, document["error"]) == (1, {**plain, "test_store": True})
    _, _, err = run(*argv)
    assert err == f"klt artifact get: {message}\n{NOTICE}\n"

    def refused() -> dict[str, Any]:
        assert main(["artifact", *argv, "--format", "json"]) == 1
        return json.loads(capsys.readouterr().err)["error"]

    monkeypatch.setenv(store.ENV_BROKER, server.broker_url)
    assert refused() == {**plain, "test_store": True}
    # Any other broker, none, or a URL that does not parse: as it always was.
    for other in ("http://127.0.0.1:1", "", "http://[not-a-host"):
        monkeypatch.setenv(store.ENV_BROKER, other)
        assert refused() == plain
    assert output.read_text() == "already here"


def test_a_throttled_broker_runs_out_of_retries_without_sleeping(
    server, run, stored, monkeypatch
):
    slept: list[float] = []
    monkeypatch.setattr(av, "_sleep", slept.append)
    _faults(server, refuse={"status": 429})

    code, document = run.json("verify", str(stored.manifest))

    assert code == 1
    error = document["error"]
    assert error["code"] == "broker_rate_limited"
    assert error["broker_status"] == 429
    assert error["attempts"] == av.RATE_LIMIT_ATTEMPTS
    assert error["retry_after_s"] == 0
    assert slept == [0.0] * (av.RATE_LIMIT_ATTEMPTS - 1)


def test_a_refusal_carries_what_faults_json_gave_it(server, run, stored):
    _faults(
        server,
        refuse={"status": 403, "error": "repo_firewalled", "message": "walled off"},
    )
    _, document = run.json("verify", str(stored.manifest))
    error = document["error"]
    assert (error["broker_status"], error["broker_error"]) == (403, "repo_firewalled")
    assert error["broker_message"] == "walled off"

    # Left out, they say where the refusal came from.
    _faults(server, refuse={"status": 503})
    _, document = run.json("verify", str(stored.manifest))
    error = document["error"]
    assert (error["broker_status"], error["broker_error"]) == (503, "test_store_fault")
    assert "faults.json" in error["broker_message"]


def test_a_missing_object_is_a_404_to_get_and_stat_size_shows_in_verify(
    server, run, stored, tmp_path
):
    _faults(server, stat_size=7)
    _, report = run.json("verify", str(stored.manifest))
    assert report["entries"][0]["stored_size"] == 7

    stored.object.unlink()
    code, document = run.json("get", str(stored.manifest), "-o", str(tmp_path / "x"))
    assert code == 1
    assert document["error"]["broker_status"] == 404
    assert document["error"]["broker_error"] == "not_found"


@pytest.mark.parametrize("status", [403, 503])
def test_put_can_be_refused_alone(server, run, stored, tmp_path, status):
    _faults(server, refuse={"status": status, "ops": ["put"]})
    other = tmp_path / "other.json"
    other.write_bytes(b"something else\n")

    code, document = run.json("put", str(other), "--repo", REPO)

    assert code == 1
    assert document["error"]["code"] == "broker_refused"
    assert document["error"]["broker_status"] == status
    assert _marked(document)
    # Only put was refused: what is stored still verifies.
    assert run.json("verify", str(stored.manifest))[0] == 0


def test_a_rejected_upload_is_transfer_failed_and_stores_nothing(server, run, tmp_path):
    _faults(server, upload_status=403)
    source = tmp_path / "report.json"
    source.write_bytes(PAYLOAD)

    code, document = run.json("put", str(source), "--repo", REPO)

    assert code == 1
    error = document["error"]
    assert error["code"] == "transfer_failed"
    assert (error["http_status"], error["store_code"]) == (403, "TestStoreFault")
    assert error["name"] == "report.json"
    assert _marked(document)
    assert not Path(server.directory, "objects", error["key"]).exists()


def test_get_all_and_delete_reports_are_marked(server, run, stored, tmp_path):
    second = tmp_path / "second.json"
    second.write_bytes(b"a second object\n")
    code, put = run.json(
        "put", str(second), "--manifest", str(stored.manifest), "--repo", REPO
    )
    assert code == 0

    code, restored = run.json(
        "get", str(stored.manifest), "--all", "-o", str(tmp_path / "out")
    )
    assert code == 0
    assert [entry["status"] for entry in restored["entries"]] == ["restored"] * 2
    assert _marked(restored)
    assert (tmp_path / "out" / "report.json").read_bytes() == PAYLOAD

    # One object gone from the directory: that entry alone is missing.
    stored.object.unlink()
    code, restored = run.json(
        "get", str(stored.manifest), "--all", "-o", str(tmp_path / "again")
    )
    assert code == 3
    assert [entry["status"] for entry in restored["entries"]] == ["missing", "restored"]
    assert _marked(restored)

    ref = f"{stored.manifest}#second.json"
    code, deleted = run.json("delete", ref, "--yes")
    assert code == 0
    assert deleted["status"] == "deleted"
    assert _marked(deleted)
    assert not Path(server.directory, "objects", put["objects"][0]["key"]).exists()
    code, dry = run.json("delete", ref)
    assert (dry["objects"][0]["status"], dry["objects"][0]["size"]) == ("absent", None)


def test_text_reports_and_errors_end_with_the_notice(server, run, stored, tmp_path):
    runs = [
        ("put", str(stored.source), "--repo", REPO),
        ("verify", str(stored.manifest)),
        ("get", str(stored.manifest), "-o", str(tmp_path / "one.json")),
        ("get", str(stored.manifest), "--all", "-o", str(tmp_path / "all")),
        ("delete", str(stored.manifest)),
    ]
    for argv in runs:
        code, out, err = run(*argv)
        assert (code, err) == (0, ""), argv
        assert out.splitlines()[-1] == NOTICE, argv
        assert out.count(NOTICE) == 1

    stored.object.write_bytes(TAMPERED)
    code, out, err = run("verify", str(stored.manifest))
    assert code == 3
    assert out.splitlines()[-1] == NOTICE

    server.close()
    code, out, err = run("verify", str(stored.manifest))
    assert (code, out) == (1, "")
    first, last = err.splitlines()
    assert first.startswith("klt artifact verify: cannot reach the artifact broker")
    assert last == NOTICE


def test_get_to_stdout_writes_the_bytes_alone_and_names_the_store_on_stderr(
    run, stored
):
    code, out, err = run("get", str(stored.manifest), "-o", "-")

    assert code == 0
    assert out == PAYLOAD.decode()
    assert err == f"klt artifact get: {NOTICE}\n"


@pytest.mark.parametrize("condition", ["healthy", "changed", "unreachable"])
def test_the_standalone_verifier_reports_what_klt_reports(
    server, run, stored, capsys, condition
):
    if condition == "changed":
        stored.object.write_bytes(TAMPERED)
    if condition == "unreachable":
        server.close()
    expected = {"healthy": 0, "changed": 3, "unreachable": 1}[condition]
    argv = [str(stored.manifest), "--broker", server.broker_url]

    klt_code, klt_document = run.json("verify", str(stored.manifest))
    code = av.main([*argv, "--format", "json"])
    out, err = capsys.readouterr()

    assert code == klt_code == expected
    assert json.loads(out or err) == klt_document
    assert _marked(klt_document)
    assert ts.SIGNATURE_PARAM not in out + err

    av.main(argv)
    out, err = capsys.readouterr()
    assert (out or err).splitlines()[-1] == NOTICE


def test_reports_from_any_other_broker_are_unchanged(
    fake_broker,  # noqa: F811
    tmp_path,
    capsys,
    monkeypatch,
):
    """A broker that is not the test store: no marker, no test-store mode, no
    notice, and no test-store header on the wire -- in a report or in an error."""
    source = tmp_path / "report.json"
    source.write_bytes(PAYLOAD)
    manifest = tmp_path / "m.json"
    client = av.BrokerClient(fake_broker.base)
    assert client.test_store is False
    assert av.TEST_STORE_HEADER not in client._run_headers
    assert av.store_marker(client, mode="test_store") == {}
    assert av.store_marker(None) == {}

    code, put = _put_to_fake(source, manifest, capsys)
    assert code == 0
    assert set(put) == {
        "schema_version",
        "status",
        "manifest",
        "entries",
        "objects",
        "merge",
    }
    documents = [put]
    for argv in (
        ["verify", str(manifest)],
        ["get", str(manifest), "-o", str(tmp_path / "out.json"), "--force"],
        ["get", str(manifest), "--all", "-o", str(tmp_path / "all")],
    ):
        assert main(["artifact", *argv, "--format", "json"]) == 0
        documents.append(json.loads(capsys.readouterr().out))
        assert main(["artifact", *argv]) == 0
        assert NOTICE not in capsys.readouterr().out
    fake_broker.refuse["stat"] = (403, "repo_firewalled", "this repo is firewalled")
    assert main(["artifact", "verify", str(manifest), "--format", "json"]) == 1
    documents.append(json.loads(capsys.readouterr().err)["error"])
    assert main(["artifact", "verify", str(manifest)]) == 1
    assert NOTICE not in capsys.readouterr().err

    for document in documents:
        assert "test_store" not in document
        assert document.get("mode") != "test_store"
